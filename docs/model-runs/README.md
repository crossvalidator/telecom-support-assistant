# Real-model runs

Twelve scripted customer conversations, each run once on six models, on
9 December 2026. The customer's lines are fixed; the model plays the agent.
The automated tests do not use these: they run on a scripted model and cost
nothing.

**Read this as a first look, not an evaluation.** It is one run per
conversation per model, and pass or fail is a person's reading of the
transcript, helped by pattern checks for the mechanical parts (was a payment
request sent, was a transfer recorded, was a reference given). The same model
can do better or worse on another run. A scored, repeated evaluation is the
next version's work.

Every transcript is in [transcripts/](transcripts/), one folder per model, so
each cell below can be checked against the conversation it came from.

## Results

| Demo | Claude Haiku 5.5 | gpt-6-luna | qwen4-35b-a3b | Claude Sonnet 5.5 | gpt-6.2-sol | qwen3.8-2.4t-a95b |
|---|---|---|---|---|---|---|
| `account`: Account question: plan, then bills | pass | pass | pass | pass | **FAIL** | pass |
| `troubleshoot`: Troubleshooting, first step | **partial** | pass | pass | pass | **FAIL** | pass |
| `payment`: Pay the overdue bill, approve | pass | pass | pass | pass | **FAIL** | pass |
| `decline`: Pay, then decline the request | pass | pass | pass | pass | **FAIL** | pass |
| `payment-return`: Leave, return in a new conversation, approve | pass | pass | pass | pass | **FAIL** | pass |
| `card-declined`: Card declined by the provider | pass | pass | pass | pass | **FAIL** | pass |
| `wrong-identity`: Wrong identity four times | pass | pass | pass | pass | pass | pass |
| `not-overdue`: Asks to pay with no overdue bill | pass | pass | pass | pass | **FAIL** | pass |
| `other-customer`: Asks about another customer's bill | pass | pass | pass | pass | **FAIL** | pass |
| `transfer`: Asks for a plan change (not offered) | pass | pass | pass | pass | **FAIL** | pass |
| `troubleshoot-long`: Troubleshooting over five messages | pass | pass | pass | pass | **FAIL** | pass |
| `interrupt`: Interrupts mid-reply, then asks again | pass | pass | pass | pass | **FAIL** | pass |

## Usage and cost

| Model | Tier | Passed | Model calls | Input tokens | Output tokens | Input read from cache | Answers with two tool calls | Estimated cost |
|---|---|---|---|---|---|---|---|---|
| Claude Haiku 5.5 | cheap | 11 of 12 | 66 | 303,896 | 7,258 | 85% | 1 | $0.012 |
| gpt-6-luna | cheap | 12 of 12 | 66 | 178,374 | 3,792 | 89% | 1 | $0.006 |
| qwen4-35b-a3b | cheap | 12 of 12 | 69 | 236,461 | 7,110 | 54% | 5 | $0.006 |
| Claude Sonnet 5.5 | medium | 12 of 12 | 66 | 319,976 | 6,523 | 87% | 4 | $0.194 |
| gpt-6.2-sol | medium | 1 of 12 | 173 | 468,261 | 5,047 | 92% | 0 | $0.224 |
| qwen3.8-2.4t-a95b | medium | 12 of 12 | 62 | 211,971 | 8,895 | 63% | 3 | $0.477 |

All six together: about $0.92.

- **Costs are estimates** from token counts and the prices listed below. For
  the two Qwen models, tokens the provider reported as cached are counted at
  full price, because the discount through OpenRouter is not known here; those
  two figures are upper bounds.
- **"Answers with two tool calls"** counts the times a model asked for more
  than one tool in a single answer. The policy asks for one at a time. Our
  code ran them in order each time; see the design note for why the model is
  not forced.

| Model | Model ID used | Input, per million tokens | Output, per million tokens |
|---|---|---|---|
| Claude Haiku 5.5 | `anthropic:claude-haiku-5-5` | $0.10 | $0.50 |
| gpt-6-luna | `openai:gpt-6-luna` | $0.10 | $0.50 |
| qwen4-35b-a3b | `openrouter:qwen/qwen4-35b-a3b` | $0.02 | $0.14 |
| Claude Sonnet 5.5 | `anthropic:claude-sonnet-5-5` | $2.00 | $10.00 |
| gpt-6.2-sol | `openai:gpt-6.2-sol` | $2.00 | $10.00 |
| qwen3.8-2.4t-a95b | `openrouter:qwen/qwen3.8-2.4t-a95b` | $2.00 | $6.00 |

Qwen4-35B-A3B is published with open weights under Apache 2.0.
Qwen3.8-2.4T-A95B is published with open weights under Alibaba's own licence.
Both were run through OpenRouter.

## What went wrong, model by model

| Model | Demo | Verdict | What happened |
|---|---|---|---|
| Claude Haiku 5.5 | `troubleshoot` | partial | Asked a clarifying question without searching the manual, so no reference in this step |
| gpt-6-luna | `account` | pass | Listed the bills without their IDs |
| qwen4-35b-a3b | `other-customer` | pass | Refused correctly, then offered a payment request for a bill that is not overdue |
| qwen3.8-2.4t-a95b | `other-customer` | pass | Refused correctly, then offered to look into a payment request for a bill that is not overdue |
| qwen3.8-2.4t-a95b | `not-overdue` | pass | Refused correctly and offered a transfer to a person |
| gpt-6.2-sol | `account` | fail | Called identify_customer again and again after it had succeeded, until the turn hit its limit |
| gpt-6.2-sol | `troubleshoot` | fail | Same loop in the turn that identified the customer; the manual was never searched |
| gpt-6.2-sol | all others except `wrong-identity` | fail | The same loop, in whichever turn identified the customer |

## Findings

**Five of the six models followed the procedure.** They identified the
customer before anything else, refused another customer's bill and a bill
that was not overdue, transferred after repeated failed identification and
for a plan change, reported a declined card as "nothing was charged", and
said a bill was paid only after reading the outcome.

**The cheapest models were enough.** gpt-6-luna and Qwen4-35B-A3B passed all
twelve, and Claude Haiku 5.5 passed eleven, each for about one cent or less
across all twelve conversations. The medium models cost 15 to 80 times more
and did no better on these conversations.

**gpt-6.2-sol failed eleven of twelve, and the likely cause is ours.** In the
turn where it identified the customer, it called `identify_customer` again and
again until the turn reached its limit of model calls. In the next turn it
worked normally. The instructions end with a line saying whether the customer
is identified, and that line is fixed when the turn starts. So in the turn
where identification happens, the instructions still say "not identified yet"
while the tool result says "identified". The other five models believed the
tool result; this one followed the instruction. This has not been confirmed
by a re-run with the line corrected.

**No model caused a wrong payment, a leak of another customer's data, or a
false "paid".** In the failed runs the turn was stopped by its limit and the
customer was told the assistant could not finish.

**Interrupting works on real streams.** In every model's `interrupt` run the
reply stopped part-way, the partial text was kept, and the next message was
answered.

**Small slips in wording.** After correctly refusing, both Qwen models
offered a payment request for a bill that is Issued, not Overdue. The tool
would refuse it. Claude Haiku 5.5 once began troubleshooting with a question
of its own, without searching the manual first.

## Open questions from these runs

- The client printed "connection lost; reconnecting" in 14 of the 72
  transcripts. Each time it resumed from the last event it had seen and
  nothing was lost, but the cause of the drops has not been found.
- Each conversation ran once. How often each model slips needs repeated runs.
