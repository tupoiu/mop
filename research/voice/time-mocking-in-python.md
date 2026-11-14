# Time mocking in Python for the voice engine

Context: `roadmap/INTENT-interactive-voice-call.md` wants a mocked voice engine whose scheduling loop can be tested fast. It asks whether that needs Rust and tokio's paused time.

## Answer

Python can do this. A virtual-clock asyncio loop gives the same behaviour as tokio's `time::pause`: time stands still while tasks run, and jumps to the next timer when every task is waiting.

A 15-line loop subclass ran a cut-down copy of the intent doc's timeline. 45 simulated seconds took 1 ms of wall time, and the timestamps were exact:

```
0.1  U       utterance done
0.5  TA1(F)  received
0.8  TA1(F)  ls voice
1.0  VA(F)   says: voice/ exists
45.0 TA2(S)  full report
45.2 VA(F)   says: report
```

The same loop now drives the prototype in `roylance_mockup/` (see `roylance_mockup/vclock.py`).

## How it works

The loop overrides `time()`. When no task is ready, it adds the wait to the virtual clock instead of blocking in `select`. Every `asyncio.sleep`, `wait_for` and timeout then runs on virtual time. The code under test does not change.

```python
class VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        super().__init__()
        self._now = 0.0
        real_select = self._selector.select

        def select(timeout=None):
            events = real_select(0)
            if not events and timeout:
                self._now += timeout
            return events

        self._selector.select = select

    def time(self) -> float:
        return self._now
```

## Options

| Option | Fit |
|---|---|
| Hand-rolled loop subclass | No dependency. Works with the existing `pytest-asyncio` setup. We own the edge cases. |
| `looptime` or `async-solipsism` | Packaged versions of the same idea for asyncio. Not installed or tested here. |
| trio's `MockClock(autojump_threshold=0)` | The most mature version. It means writing the engine on trio or anyio, not asyncio. |
| `freezegun` / `time-machine` | Wrong tool. They patch wall-clock calls, not the event loop's scheduling. |

Recommendation: start with the hand-rolled loop. Move to a library only if edge cases bite.

## How the intent doc maps onto it

- Fake input streams: async functions that sleep, then hand words to the engine.
- Responders: a protocol with scripted fakes. Each fake is a list of latencies and actions. Real model-backed responders implement the same protocol.
- Timeline examples: the engine emits `(loop.time(), actor, event)` records. A test asserts the trace. The `00.5 TA1(F) receives message` lines in the intent doc are close to a fixture format already.
- Debounce and hot-swap: both are timer logic, so they are deterministic here.

## Limits

- Virtual time only covers awaits on the loop. Threads, `run_in_executor`, subprocesses and real sockets either stall or make the clock jump wrongly. The engine must take all I/O through injected interfaces.
- CPU work takes zero virtual time. The mock does not show Python overhead. That needs a separate real-time profile.
- The mock does not match reality by itself. Record real latencies (time to first token, tool-call durations) and replay those distributions in the fake responders.
- Events at the same timestamp run in scheduling order. That is deterministic. Tests should not assert an order among them unless the engine defines one.

## Rust or Python

Time mocking is not a reason to choose Rust for the first version. The scheduling layer mostly waits on network I/O. Build it in Python, and revisit only if a real-time profile shows the loop itself adding latency.
