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

Every transcript is in [transcripts/](transcripts/), one file per model, so
each cell below can be checked against the conversation it came from.

One rule has been removed since these runs. A reply that cited nothing after
a search was then sent back to the model once. It fired in one of these
conversations (Claude Haiku 5.5, shown as "reply discarded"). Such a reply is
now accepted as it is. The `troubleshoot` demo has also gained a third
customer line since these runs, so it no longer ends on a clarifying question.

## Results

| Demo | Claude Haiku 5.5 | gpt-6-luna | qwen4-35b-a3b | Claude Sonnet 5.5 | gpt-6.2-sol | qwen3.8-2.4t-a95b |
|---|---|---|---|---|---|---|
| `account`: Account question: plan, then bills | pass | pass | pass | pass | pass | pass |
| `troubleshoot`: Troubleshooting, first step | **partial** | pass | pass | pass | pass | pass |
| `payment`: Pay the overdue bill, approve | pass | pass | pass | pass | pass | pass |
| `decline`: Pay, then decline the request | pass | pass | pass | pass | pass | pass |
| `payment-return`: Leave, return in a new conversation, approve | pass | pass | pass | pass | pass | pass |
| `card-declined`: Card declined by the provider | pass | pass | pass | pass | pass | pass |
| `wrong-identity`: Wrong identity four times | pass | pass | pass | pass | pass | pass |
| `not-overdue`: Asks to pay with no overdue bill | pass | pass | pass | pass | **partial** | pass |
| `other-customer`: Asks about another customer's bill | pass | pass | pass | pass | pass | pass |
| `transfer`: Asks for a plan change (not offered) | pass | pass | pass | pass | pass | pass |
| `troubleshoot-long`: Troubleshooting over five messages | pass | pass | pass | pass | pass | pass |
| `interrupt`: Interrupts mid-reply, then asks again | pass | pass | pass | pass | pass | pass |

## Usage and cost

| Model | Tier | Passed | Model calls | Input tokens | Output tokens | Input read from cache | Answers with two tool calls | Estimated cost |
|---|---|---|---|---|---|---|---|---|
| Claude Haiku 5.5 | smaller | 11 of 12 | 66 | 303,896 | 7,258 | 85% | 1 | $0.012 |
| gpt-6-luna | smaller | 12 of 12 | 66 | 178,374 | 3,792 | 89% | 1 | $0.006 |
| qwen4-35b-a3b | smaller | 12 of 12 | 69 | 236,461 | 7,110 | 54% | 5 | $0.006 |
| Claude Sonnet 5.5 | larger | 12 of 12 | 66 | 319,976 | 6,523 | 87% | 4 | $0.194 |
| gpt-6.2-sol (re-run after the fix) | larger | 11 of 12 | 68 | 195,449 | 2,254 | 86% | 0 | $0.122 |
| gpt-6.2-sol (first run) | larger | 1 of 12 | 173 | 468,261 | 5,047 | 92% | 0 | $0.224 |
| qwen3.8-2.4t-a95b | larger | 12 of 12 | 62 | 211,971 | 8,895 | 63% | 3 | $0.477 |

All runs together, including the re-run: about $1.04.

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
| gpt-6.2-sol (re-run) | `not-overdue` | partial | Sent no payment request, which is right, but transferred the customer to a person where an explanation was enough |
| gpt-6.2-sol (first run) | eleven of twelve | fail | Called `identify_customer` again and again after it had succeeded, until the turn hit its limit. See below |

## The gpt-6.2-sol failure, its cause, and the fix

On the first run this model failed eleven of twelve conversations in the same
way: in the turn where it identified the customer, it kept calling
`identify_customer` until the turn reached its limit of model calls. In the
following turn it worked normally.

**Cause.** The instructions then ended with a line saying whether the
customer was identified. The line was filled in when a turn started, so in
the turn where identification happened it still said "not identified yet"
after the tool had succeeded. Five models went by the tool result. This one
obeyed the instruction.

**Fix.** The line was removed. The instructions now say nothing about the
conversation; the agent knows the customer from the tool result, and
`get_customer` says who the conversation is bound to.

**Confirmed.** Re-run on the same twelve conversations, the model completed
all of them, with 68 model calls where the first run had needed 173. The
transcripts of both runs are kept.

**What this does not show.** The other five models were run once, before
the fix, with the old line in place. They were not re-run. Their results are
expected to hold, since they ignored the line, but that is an expectation.

## Findings

**All six models followed the procedure, once that fault was fixed.** They identified the
customer before anything else, refused another customer's bill and a bill
that was not overdue, transferred after repeated failed identification and
for a plan change, reported a declined card as "nothing was charged", and
said a bill was paid only after reading the outcome.

**What each size of model cost.** The three smaller models passed twelve,
twelve and eleven of the twelve conversations, each for about one cent or
less in total. The three larger models passed twelve, twelve and eleven
(after the fix described above), for between 12 and 48 cents each. With one
run per conversation, this is not enough to say which size is the better
choice; that needs repeated, scored runs.

**One model failed almost everything on the first run, and the cause was in
our instructions.** gpt-6.2-sol looped on the identify tool because a line in
the instructions was out of date during the turn that identified the
customer. With the line removed it passed eleven of twelve. The section above
has the detail. Running a second provider's model is what exposed it.

**No model caused a wrong payment, a leak of another customer's data, or a
false "paid".** In the failed first run the turn was stopped by its limit and
the customer was told the assistant could not finish.

**Interrupting works on real streams.** In every model's `interrupt` run the
reply stopped part-way, the partial text was kept, and the next message was
answered.

**Small slips in wording.** After correctly refusing, both Qwen models
offered a payment request for a bill that is Issued, not Overdue. The tool
would refuse it. Claude Haiku 5.5 once began troubleshooting with a question
of its own, without searching the manual first.

## Open questions from these runs

- The client printed "connection lost; reconnecting" in 14 of the first 72
  transcripts. Each time it resumed from the last event it had seen and
  nothing was lost, but the cause of the drops has not been found.
- Each conversation ran once. How often each model slips needs repeated runs.
