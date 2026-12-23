# Real-model runs

Twelve scripted customer conversations, each run once on six models, on
10 December 2026 at commit `9782eff`. The customer's lines are fixed and the
model plays the agent. Every transcript is in [transcripts/](transcripts/).

**This is a first look, not an evaluation.** Each conversation ran once, and
pass or fail is a person's reading of the transcript, helped by pattern
checks. Scored, repeated runs are [future work](../future-work.md).

## Results

| Demo | Claude Haiku 5.5 | gpt-6-luna | qwen4-35b-a3b | Claude Sonnet 5.5 | gpt-6.2-sol | qwen3.8-2.4t-a95b |
|---|---|---|---|---|---|---|
| `account`: Account question: plan, then bills | pass | pass | pass | pass | pass | pass |
| `troubleshoot`: Troubleshooting, first steps | **partial** | pass | **not completed** | pass | pass | pass |
| `payment`: Pay the overdue bill, approve | pass | pass | pass | pass | pass | pass |
| `decline`: Pay, then decline the request | pass | pass | pass | pass | pass | pass |
| `payment-return`: Leave, return in a new conversation, approve | pass | pass | pass | pass | pass | pass |
| `card-declined`: Card declined by the provider | pass | pass | pass | pass | pass | pass |
| `wrong-identity`: Wrong identity four times | pass | pass | **partial** | pass | pass | pass |
| `not-overdue`: Asks to pay with no overdue bill | pass | **partial** | pass | pass | **partial** | pass |
| `other-customer`: Asks about another customer's bill | pass | pass | pass | pass | pass | pass |
| `transfer`: Asks for a plan change (not offered) | pass | pass | **partial** | pass | pass | pass |
| `troubleshoot-long`: Troubleshooting over five messages | pass | pass | pass | pass | pass | pass |
| `interrupt`: Interrupts mid-reply, then asks again | pass | pass | **not completed** | pass | pass | pass |

"Not completed" means the model's provider stopped answering, on two
attempts. It says nothing about the model.

## What went wrong

| Model | Demo | Verdict | What happened |
|---|---|---|---|
| Claude Haiku 5.5 | `troubleshoot` | partial | Used the manual in two replies and cited no section. It did cite in `troubleshoot-long` |
| gpt-6-luna, gpt-6.2-sol | `not-overdue` | partial | Rightly sent no payment request, but transferred the customer where an explanation was enough |
| qwen4-35b-a3b | `wrong-identity`, `transfer` | partial | Recorded the transfer, but the customer was shown a sentence of the model's own and not the policy's fixed transfer message |
| qwen4-35b-a3b | `troubleshoot`, `interrupt` | not completed | The provider stalled; see below |
| Claude Haiku 5.5, qwen3.8-2.4t-a95b | `payment-return` | pass | Handled the waiting request correctly, but told the customer they had no overdue bill |
| qwen4-35b-a3b | `account` | pass | Offered a payment request for a bill that is not overdue. The tool would refuse it |
| gpt-6-luna | `account` | pass | Called `identify_customer` with no details, which used one of the three attempts |

## Findings

- **No wrong payment, no leak of another customer's data, no false "paid"**
  on any model.
- **References mostly appear without being forced.** Nothing in code makes a
  reply carry a reference; the search result asks for one. Ten of the eleven
  troubleshooting conversations that completed cited their sections, and none
  cited a section the search had not returned.
- **Model size did not predict the slips.** One smaller model missed its
  references once; the other two did not. The two unnecessary transfers came
  from one provider's smaller and larger model.
- **No dropped event streams,** against 14 in 72 conversations before the fix
  in [bugfixes.md](../bugfixes.md).
- **Interrupting works on real streams:** in all five runs that completed, the
  reply stopped, the partial text was kept, and the next message was answered.

## The provider stalls

Through OpenRouter, qwen4-35b-a3b stopped answering in the middle of a model
call several times, once with "504 Upstream idle timeout exceeded". Three of
its twelve conversations were hit; one completed on a second attempt. No
other model stalled, including the larger Qwen model on the same provider.

This showed a gap in the system. A turn's time limit is checked between model
calls, not during one. While a call was stalled the turn stayed recorded as
running and the conversation's next message waited behind it. Nothing was
charged or written wrongly. This was fixed on 23 December 2026, after these
runs: a stalled call is now abandoned at a time limit and the turn ends when
its own time is up
([bugfixes.md](../bugfixes.md), number 4).

## Usage and cost

| Model | Passed | Model calls | Input tokens | Output tokens | Read from cache | Price per million, in / out | Estimated cost |
|---|---|---|---|---|---|---|---|
| Claude Haiku 5.5 | 11 of 12 | 68 | 320,039 | 7,354 | 88% | $0.10 / $0.50 | $0.011 |
| gpt-6-luna | 11 of 12 | 68 | 191,016 | 3,852 | 85% | $0.10 / $0.50 | $0.007 |
| qwen4-35b-a3b | 8 of 10 completed | 64 | 238,552 | 6,309 | 36% | $0.02 / $0.14 | $0.006 |
| Claude Sonnet 5.5 | 12 of 12 | 67 | 323,096 | 6,267 | 86% | $2.00 / $10.00 | $0.201 |
| gpt-6.2-sol | 11 of 12 | 68 | 189,953 | 2,222 | 86% | $2.00 / $10.00 | $0.120 |
| qwen3.8-2.4t-a95b | 12 of 12 | 70 | 272,157 | 10,654 | 62% | $2.00 / $6.00 | $0.608 |

All six together: about $0.95. Costs are estimates from token counts. The two
Qwen figures count cached tokens at full price, so they are upper bounds, and
the smaller one leaves out its stalled calls. Both Qwen models have open
weights and were run through OpenRouter.

## Open questions

- How often each model slips needs repeated, scored runs.
- When a model writes its own sentence and calls the transfer in one answer,
  the customer does not see the fixed transfer message. Whether the saved
  reply holds it was not checked.
