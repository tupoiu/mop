## Speed and price

| Config | $ in / out per M | First token (s) | Reply done, voice (s) | Reply done, fast agent (s) | Reply done, p90 (s) | Thinking tokens | Output tok/s | $ per 1,000 turns |
|---|---|---|---|---|---|---|---|---|
| haiku-5.5 | 0.1 / 0.5 | 2.15 | 2.09 | 3.30 | 4.07 | 197 | 259 | 0.34 |
| haiku-5.5 low | 0.1 / 0.5 | 2.50 | 1.75 | 4.24 | 4.73 | 126 | 175 | 0.30 |
| sonnet-5.5 | 2 / 10 | 1.75 | 1.82 | 4.04 | 5.90 | 54 | 110 | 5.36 |
| sonnet-5.5 low | 2 / 10 | 1.51 | 1.77 | 1.61 | 2.03 | 0 | 113 | 4.82 |
| opus-5.5 | 4 / 20 | 4.87 | 4.86 | 4.94 | 6.82 | 96 | 129 | 11.28 |
| opus-5.5 low | 4 / 20 | 2.15 | 2.33 | 4.52 | 7.36 | 46 | 107 | 10.32 |
| deepseek-v4.1-flash | 0.051 / 0.203 | 1.84 | 2.39 | 1.66 | 3.00 | 134 | 335 | 0.29 |
| deepseek-v4.1-flash fastest | 0.051 / 0.203 | 1.26 | 1.36 | 1.27 | 1.96 | 76 | 395 | 0.28 |
| gpt-6-luna | 0.1 / 0.5 | 3.13 | 3.21 | 3.34 | 6.27 | 111 | 147 | 0.13 |
| gpt-6-luna low | 0.1 / 0.5 | 3.06 | 3.27 | 2.95 | 4.76 | 61 | 174 | 0.10 |
| gemini-4-hydrogen low | 1.5 / 7.5 | 2.19 | 2.45 | 2.23 | 3.68 | 108 | 161 | 3.39 |
| gemini-3.1-flash-lite | 0.25 / 1.5 | 1.52 | 1.77 | 1.71 | 5.36 | 0 | 241 | 0.43 |
| muse-ember | 0.1 / 0.5 | 3.24 | 3.58 | 2.77 | 6.57 | 916 | 1019 | 0.50 |
| haiku-5.5 +prompt fix | 0.1 / 0.5 | 2.32 | 2.25 | 3.53 | 6.53 | 214 | - | 0.35 |
| gemini-4-hydrogen | 1.5 / 7.5 | 4.21 | 4.05 | 4.73 | 6.94 | 422 | - | 5.76 |
| gemini-4-hydrogen minimal | 1.5 / 7.5 | 2.48 | 2.88 | 2.25 | 3.56 | 108 | - | 3.39 |
| gpt-6.1-terra low | 1 / 5 | 2.30 | 2.51 | 3.06 | 4.28 | 14 | - | 0.71 |
| sonnet-5.5 low +prompt fix | 2 / 10 | 1.47 | 1.68 | 1.50 | 2.01 | 0 | - | 4.82 |
| deepseek-v4.1-flash fastest +prompt fix | 0.051 / 0.203 | 1.30 | 1.48 | 1.32 | 1.75 | 84 | - | 0.28 |

## Repeating: passes per case (out of runs)

| Config | V1 | V2 | V3 | V4 | V5 | V6 | F1 | F2 | F3 | Total |
|---|---|---|---|---|---|---|---|---|---|---|
| haiku-5.5 | 2/3 | 3/3 | 3/3 | 1/3 | 0/3 | 0/3 | 0/3 | 0/3 | 1/3 | 10/27 |
| haiku-5.5 low | 1/3 | 3/3 | 3/3 | 1/3 | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 | 8/27 |
| sonnet-5.5 | 0/3 | 0/3 | 3/3 | 3/3 | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 | 6/27 |
| sonnet-5.5 low | 0/3 | 0/3 | 3/3 | 3/3 | 0/3 | 0/3 | 3/3 | 0/3 | 1/3 | 10/27 |
| opus-5.5 | 3/3 | 0/3 | 3/3 | 3/3 | 0/3 | 0/3 | 3/3 | 3/3 | 3/3 | 18/27 |
| opus-5.5 low | 1/3 | 0/3 | 3/3 | 1/3 | 0/3 | 0/3 | 3/3 | 3/3 | 3/3 | 14/27 |
| deepseek-v4.1-flash | 1/3 | 2/3 | 2/3 | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 | 5/27 |
| deepseek-v4.1-flash fastest | 3/3 | 2/3 | 2/3 | 1/3 | 0/3 | 0/3 | 0/3 | 0/3 | 1/3 | 9/27 |
| gpt-6-luna | 3/3 | 2/3 | 0/3 | 0/3 | 1/3 | 2/3 | 2/3 | 0/3 | 0/3 | 10/27 |
| gpt-6-luna low | 2/3 | 1/3 | 0/3 | 0/3 | 1/3 | 1/3 | 1/3 | 0/3 | 1/3 | 7/27 |
| gemini-4-hydrogen low | 6/6 | 6/6 | 6/6 | 6/6 | 5/6 | 6/6 | 6/6 | 6/6 | 6/6 | 53/54 |
| gemini-3.1-flash-lite | 3/3 | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 | 2/3 | 5/27 |
| muse-ember | 3/3 | 3/3 | 2/3 | 2/3 | 0/3 | 2/3 | 0/3 | 0/3 | 0/3 | 12/27 |
| haiku-5.5 +prompt fix | 3/3 | 3/3 | 3/3 | 2/3 | 2/3 | 0/3 | 3/3 | 0/3 | 0/3 | 16/27 |
| gemini-4-hydrogen | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 1/3 | 3/3 | 1/3 | 2/3 | 22/27 |
| gemini-4-hydrogen minimal | 3/3 | 3/3 | 3/3 | 3/3 | 1/3 | 1/3 | 3/3 | 3/3 | 3/3 | 23/27 |
| gpt-6.1-terra low | 3/3 | 2/3 | 3/3 | 3/3 | 0/3 | 1/3 | 3/3 | 1/3 | 0/3 | 16/27 |
| sonnet-5.5 low +prompt fix | 0/3 | 0/3 | 3/3 | 3/3 | 0/3 | 0/3 | 3/3 | 0/3 | 3/3 | 12/27 |
| deepseek-v4.1-flash fastest +prompt fix | 0/3 | 3/3 | 3/3 | 3/3 | 0/3 | 0/3 | 0/3 | 0/3 | 0/3 | 9/27 |

## Providers seen

- haiku-5.5: Amazon Bedrock, Google
- haiku-5.5 low: Amazon Bedrock, Google
- sonnet-5.5: Amazon Bedrock
- sonnet-5.5 low: Amazon Bedrock
- opus-5.5: Amazon Bedrock
- opus-5.5 low: Amazon Bedrock
- deepseek-v4.1-flash: Cohere, DigitalOcean, InferenceNet, Ionstream, Modal, OpenInference, Relace, River, Together, Wafer
- deepseek-v4.1-flash fastest: Together
- gpt-6-luna: OpenAI
- gpt-6-luna low: OpenAI
- gemini-4-hydrogen low: Google, Google AI Studio
- gemini-3.1-flash-lite: Google, Google AI Studio
- muse-ember: Google
- haiku-5.5 +prompt fix: Amazon Bedrock, Google
- gemini-4-hydrogen: Google
- gemini-4-hydrogen minimal: Google
- gpt-6.1-terra low: OpenAI
- sonnet-5.5 low +prompt fix: Amazon Bedrock
- deepseek-v4.1-flash fastest +prompt fix: Together

Spent on these runs: $1.69
