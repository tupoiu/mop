## Voice calling intent

I think the fundamental part of a good voice experience with an agent is a server which spins off multiple tiers of agents, and has them report ONLY relevant info back into the speaking agent (which needs to remain fast and informed). That doesn't mean that that's what we should build first though. Interested to hear your thoughts. I think we can build a nice mocked out version of this which will let us test stuff quickly and iterate on that scheduling loop. I wonder if we should use something with time mocking for this like tokio (or something else, idk the SOTA on that for different langs). Actually screw it, let's do the prod version in Rust because Rust is fast and I don't want to wait on random python BS during a voice call. That also lets the scheduling layer be tested efficiently and in isolation. Then we have to make sure that the mock matches reality.

I think the first version can be in Rust or not, as long as we have the time mocking we're fine. For the testing, we should have "fake input streams" which stream words into our voice service/backend. Then we should have a protocol for "Responders" to those words, which can also call tools and forward tool calls responses into context which the fast voice model responds to. When a large piece of new context is gathered (e.g. from a big slow model which was researching), we should warm a new copy of the voice model with the current conversation and the new context inserted, and hot swap them out, blue-green rollover style. Well I guess we should profile before optimising whether that's actually necessary.

I think that any fast text agent should probably have read-only access so it can't blow up anything.
`U:` = User
`VA(F)` = Voice Agent (Fast) 
`TA(S)` = Text Agent (Slow)

Timestamps on the left are in seconds, not necessarily monotonic because stuff is happening in parallel!

Metrics wise, I think it's good if it satisfies the following:

### Example: Does this repo have a voice pipeline?

#### Info that starts hidden to the agent

Tree:
```
repo/pyproject.toml
repo/text/chat.py
repo/text/tools.py
repo/voice/whisper.py
repo/voice/pipeline.py
```


`pyproject.toml` contains a dependency `openai-whisper` which models are assumed to recognise as a STT/TTS python package.

Case: Voice pipeline being in the repo is in context.
In chat context: `ls repo` result shown with a folder `repo/voice` in the context.

00.0 U: Does this repo have a voice pipeline
00.1 VA(F) receives message
00.5 TA1(F) receives message
00.5 TA2(S) receives message and starts exploring
00.8 TA1(F) has run `ls voice` and seen `voice/whisper.py` and `voice/pipeline.py`
00.9 TA1(F) reports that there's a file `voice/pipeline.py` and a file called whisper.
01.0 TA1(F) reads the top of the `voice/pipeline.py` file and sees nothing interesting.
01.0 VA(F) plans to say snippet 1 (S1): Yep, there's a `voice` folder. Checking what's in it.
01.0 VA(F) starts saying S1.
01.0 The engine decides that it will debounce the info from the next responses for up to 2 seconds whilst VA(F) says that there's a voice folder.
01.1 VA(F) tells TA3(F) to check what's in the voice folder. It probably just tells "an agent" or "a text agent" rather than addressing TA3 specifically, the engine will choose to spin up the new agent.
01.1 TA3(F) is created by the engine, branched off TA1(F).
01.7 TA1(F) reads the top of `voice/whisper.py` and sees `import openai-whisper`.
02.0 TA1(F) reports that the repo uses "openai-whisper".
02.0 TA2(S) is still exploring.
03.0 VA(F) plans to say S2: Looks like it uses "openai-whisper". 
03.5 VA(F)'s S1 finishes.
03.5 VA(F) starts saying S2.
03.5 The engine decides that it will debounce for 1.5 seconds.
04.9 TA2(S) finishes first round of exploring and says <partial summary>, labelled "Completeness: Low".
05.0 VA(F) is idle whilst TA2's exploration comes back
10.0 TA2(S) finishes second round of exploring and reports <complete information>
10.1 Engine spins up a fork of VA(F) called VA2(F) with the <complete information> in the context, as well as the verbal conversation history.
10.1 Engine spins up a fork of TA2(S) called TA4(S) which knows about <complete information> and asks it for a summary given <last 3 messages from verbal conversation so far>.
13.0 TA4(S) reports <complete information summary> to the engine
13.1 VA2 plans to say S3: "<complete information summary, verbatim>"
13.2 VA2 starts saying S3
13.5 U: How many files is it?
13.5 The number of files is present in <complete information summary>
13.5 VA2 cancels what it was saying
13.6 VA2 plans on saying S4: Two: whisper.py, and pipeline.py.
13.6 TA3(F) is shown this and starts finding information on the line counts of the files.
...

#### Examples exploration

I think that we don't necessarily need to match the timestamps and the exact spawning patterns of these agents exactly. The intent is what matters - agents eagerly spawned as forks with new information, debouncing, cancellation, that the fast agents are restricted to specifics or top level information and slow agents find full information. The general intent of the above example. I'd love to see this demo'd with a text to speech thing that does the responses and a diagram showing each of the agents and when they go idle, and the contents of the VA's context, and each of the other agents' chats. I want it to contain actual audio, and to be able to step through it (like a debugger, almost).

Once that's done, maybe we can make a second version with the conversation extended to see if these patterns actually work for a longer interaction (and how many agents would we spawn, what kind, etc).

I think the voice agent should be called Roylance (after my friend Jed) because it'd be funny.

### Follow up after seeing the mockup

I'm thinking there should be a "ReportStore" object which can encapsulate complexity around the data structure aspect of "Report only relevant info" and a reporter agent (or set of agents which get forked) that are in charge.

I think that the store should CONTAIN all the reports which have every been made, but it should have methods on it which do the things like hide superseded reports (or contradicted ones). That could be another layer but I think we keep them together for now. Message passing style.

In the long term, I want this voice mode to be able to be used to rapidly iterate on prototypes of software (relevant to the "contraption" idea). This means that some of the things I say might be quite complex or detailed, and those things SHOULD be passed on directly to a long lasting agent. It's possible that the right way of doing this is switching between a "conversational" mode, and a "prototyping" or "interview" mode. The interview should mostly be about listening to the feedback from the user, and showing them the updated prototype, as well as forwarding explanations from the agent which updated the prototype.

### Expanding on the ReportStore

The ReportStore should have access to all the information that is relevant to a conversation, including knowing what the user said on the call, and what Roylance responded with.

### Testing with weak models

I think in general, a lot of the problems that we have will be abated when we have smarter models, or hidden. So testing with bad models can show problems that still exist with fast models but would be papered over.

**Claude's reading of the above:** keep cheap, weak models in the test runs on purpose. They expose design faults (repeated speech, false contradictions, lost facts) that a smarter model would hide but not remove.

### Citations

I feel like the true thing we actually want is that "The voice model should know what it's cited (with a paper trail in can easily look up)".

I feel like the paper trail is good in certain circumstances, but it could be bad if we have like a piece of text where not everything is like directly reasoned from facts. So as in, if it's like something where people say it's generally agreed upon in the literature that tax rises decrease economic activity or something like this, then we don't really want to just cite that unless they go on further to like justify that statement kind of thing. So I don't really know if the paper trail is actually a good thing. I mean, the easiest way of doing it is just having the whole context there, right? Which is maybe what we should do. I guess it's just a matter of latency.

### Latency in practice

We should know how fast the fast agent, the slow agent, and the reporter are in a practical setting, based on sensible model choices.

### Interaction with contraptions

Voice mode should work with contraptions, so that we have the capability of instant mock-ups from voice.

### Interaction with check-ins

A check-in is there to stop me from passively using LLMs instead of doing the things that align with my goals (e.g. eating lunch, talking to friends, going on walks). A check-in should end a call after a bit if I don't respond to it.

### Working practices

Use Opus for anything that writes code or makes decisions. For the mop app itself, use cheap models to test the app. I have a Claude subscription, so the Claude Code backend is also cheap.

Logging and observability are cheap for this app, which doesn't have very many users. We can comfortably use up to 2 gigabytes of space for logging for something like this. The 2 gigabyte figure doesn't need to be enforced.

For testing, we should put the test at the level where the behaviour is. In general they have a phrase at Google: don't mock what you can test. This doesn't mean don't mock anything. For example, an external network boundary is sensible to mock for some tests, for integration tests for example. But if, from a test execution speed point of view, it's cheap to use the real thing, and it will give a test that matches the intent of what we want, then do that.
