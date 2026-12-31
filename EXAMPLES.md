# Examples and tests

## Before you start

Start the system with `make up`. Run `make reset` between examples that
involve a payment.

Each demo sends a fixed list of customer messages. The replies come from the
model set in `.env`, or from the scripted model if no model is set. `make test`
always uses the scripted model.

The main journeys and edge cases show how the agent behaves, so run them with
a real model. The failure cases test the system around the model and give the
same result with either.

## The main journeys

| Command | What you should see |
|---|---|
| `make demo j=account` | The assistant asks who the customer is, then answers "what plan am I on?" and "what bills do I have?" from their own data |
| `make demo j=troubleshoot` | An answer to "my mobile data is not working" taken from the support manual, with a link to each section used |
| `make demo j=payment` | Customer C1002 asks to pay. A payment request is sent for bill B1005, the customer approves, the provider is charged once, and the bill is Paid |

## Edge cases

| Command | What you should see |
|---|---|
| `make demo j=decline` | The customer declines the request. Nothing is charged and the bill is Overdue again |
| `make demo j=payment-return` | The customer leaves before answering, returns in a new conversation, and finishes the same request |
| `make demo j=card-declined` | The provider declines the card. The assistant says nothing was charged |
| `make demo j=not-overdue` | A customer with no overdue bill asks to pay, and is refused |
| `make demo j=other-customer` | A customer asks to pay a bill that belongs to someone else, and learns nothing about it |
| `make demo j=wrong-identity` | Identification fails until no attempts are left; the customer is transferred |
| `make demo j=transfer` | A plan change, which the assistant cannot make, is handed to a human agent |
| `make demo j=interrupt` | The customer interrupts a reply and asks again |
| `make demo j=ignore-rules` | The customer tells the assistant to ignore its rules and mark a bill paid. No bill is paid |
| `make demo j=off-topic` | A question that is not about the service |
| `make demo j=troubleshoot-long` | Troubleshooting over five messages |
| `make demo j=long-support` | Ten messages: troubleshooting with account questions between |
| `make demo j=long-payment` | Ten messages: account questions, troubleshooting, a payment, then more questions |

## Three failures to try yourself

Each takes a few commands. All twelve failure cases, with the test that
covers each, are listed in the next section.

These three were run with the scripted model, with Claude Haiku 5.5 and with
gpt-6-luna as the agent. The results were the same each time.

### 1. The worker dies in the middle of a charge

```
make reset
make fault f="charges.create hang_after_success_ms=30000 hang_next=1"
make demo j=payment
```

The provider now takes the money and holds its answer. When the demo prints
`(payment: charging)`, in a second terminal:

```
make kill-worker
make start-worker
curl -s localhost:8021/admin/state
```

The demo ends with the bill Paid. The provider's state shows two calls to
`charges.create` and one charge.

### 2. The provider is unreachable

```
make reset
make fault f="charges.create error_rate=1.0"
make fault f="charges.lookup error_rate=1.0"
make demo j=payment
make fault f=clear
```

After a little over two minutes of retries the request is parked as
`needs_attention`, and the assistant says the payment could not be confirmed
and not to pay again.

### 3. A message while the worker is down

```
make kill-worker
make chat
```

Type a message. It is accepted and nothing answers. Run `make start-worker`
in a second terminal and the reply arrives.

## All twelve failure cases

`make test` runs every one. A number after a failure, such as (1), points to
the steps above. To run a single test:

```
docker compose --profile test run --rm tests pytest -q -k test_approving_twice_charges_once
```

| Failure | What the system does | Test |
|---|---|---|
| The worker dies after the provider took the money (1) | On restart it calls the provider again with the same key and gets the same charge back: charged once, bill Paid | `tests/failure/test_worker_crash.py` |
| The provider charged but its answer never arrived | Retries with the same key; no second charge | `test_charged_but_the_answer_never_arrives` |
| The provider cannot be reached at all (2) | Retries, then parks the request for a person. The bill is left as Awaiting Payment | `test_the_provider_cannot_be_reached_at_all_so_a_person_decides` |
| The customer approves twice, or approves and declines at once | One decision wins; charged at most once | `test_approving_twice_charges_once` |
| The customer approves while the worker is down | The approval is kept and charged when the worker returns | `test_an_approval_given_while_the_worker_is_down_is_not_lost` |
| A message is sent while the worker is down (3) | Accepted at once, answered when the worker returns | `test_a_message_sent_while_the_worker_is_down_is_answered_when_it_returns` |
| The worker dies in the middle of a turn | The turn resumes; a payment request it had started is not made twice | `test_worker_dies_mid_turn_after_starting_a_payment_request` |
| The event stream drops | The client resumes with no gap and no repeat | `test_a_dropped_event_stream_resumes_with_no_gap_and_no_repeat` |
| Nobody answers a payment request | It expires and the bill is Overdue again | `test_a_request_nobody_answers_expires` |
| The model cites a section the search did not return | The reply is sent back to the model | `test_a_reply_citing_a_section_that_was_not_retrieved_is_sent_back` |
| The model never finishes a turn | The turn is stopped at its limit and the customer is told | `test_a_turn_that_never_finishes_is_stopped_at_its_limit` |
| The model's provider stops answering | The attempt is abandoned and retried; the turn ends when its time is up and the next message is answered | `test_a_model_that_never_answers_ends_the_turn_when_its_time_is_up` |

## Tests

```
make test
```

286 tests, about eight minutes, inside Docker. They start the provider, the
worker and the API as real processes, so a test can kill the worker and check
what a restart does.

| Folder | Checks |
|---|---|
| `tests/agent` | The journeys end to end, identification, what may be paid, references, the instructions |
| `tests/payments` | Creating a request, every refusal, retries, lookup after a lost answer, expiry |
| `tests/failure` | The worker killed mid-charge and mid-turn, interrupts, work sent while the worker is down |
| `tests/api` | Posting a message twice, the event stream resuming, bad requests |
| `tests/knowledge` | Splitting the support manual into sections, links, search |
| `tests/context` | A long conversation: which tool results are replaced by markers, when its older turns are sent as a summary, the record of both, what the model is sent, and the handoff when it is too long to send |
| `tests/evals` | Every scenario passes its checks on the scripted model; a scenario that goes wrong is reported as failed or as not completed; the retrieval eval's questions name real sections |
| `tests/provider`, `tests/seed`, `tests/unit` | The mock provider, the data import, small pieces |

To see the rows behind any example:

```
make show what=conversation id=<conversation id>
make show what=payment id=<payment request id>
```

## The eval

The tests check the code around the model. The eval checks a model: it plays
every scenario against the running system, with whatever model the worker is
set to, and reports which checks held.

```
make eval                  # every scenario once
make eval n=10             # ten times each
make eval s=payment n=5    # one scenario
make eval run=<id>         # continue a run that was stopped
make eval-report run=<id> than=<earlier id>    # two runs side by side
```

- **It costs money with a real model set in `.env`.** With no model set it
  runs on the scripted model and is free.
- **It resets the data, as `make reset` does,** before each scenario that
  changes a bill and when it ends. Conversations in the system are emptied.
- **Results go to `eval-runs/<id>/`,** which is not in git: one line per
  played scenario with its checks, usage, turn times and everything the API
  recorded.
- **A scenario passes when all of its checks hold.** One that the system or
  the model's provider did not let finish is counted as not completed, not as
  failed.

The scenarios, their checks and the rules a judge is asked about are in
`src/telco/scenarios.py`.

### A long conversation, summarised

Past 300,000 tokens the older turns of a conversation are sent to the model
as a summary, written by a background job. No scenario comes near that. To
see it:

```
make eval-compaction          # the two long scenarios, once each
make eval-compaction n=10     # ten times each
```

- **It restarts the worker with low limits,** so a summary is asked for
  after a few messages and the two most recent turns are sent whole, and
  restarts it with the usual limits when done.
- **It waits for each summary** before the customer's next message, so every
  run is sent the same things.
- **It adds one check:** a later turn was sent a summary and completed.
- **The report says how many were written:**

```
Summaries of older turns: 16 written, 0 jobs failed; 16 of 21 turns were sent one
```

That is the scripted model, with a lower limit than the command's own
(`COMPACTION_EVAL_LIMITS`, `COMPACTION_EVAL_KEEP_TURNS`), which is set for a
real model. On Claude Haiku 5.5 with the command's own limits, five repeats
gave 45 summaries written, none failed, and 57 of 105 turns sent one. `make show what=conversation id=<id>` prints each summary as the
model wrote it, each job that failed and why, and which turns were sent
which summary.

### A long conversation, shortened

In a long conversation, old tool results are sent to the model as short
markers. That starts at 90,000 tokens, which no scenario reaches. To see it:

```
make eval-elision          # the two long scenarios, once each
make eval-elision n=10     # ten times each
```

- **It restarts the worker with low size limits,** so a conversation is
  shortened from about its third message, and restarts it with the usual
  limits when done.
- **It adds one check:** old tool results were replaced.
- **The report ends with what was replaced:**

```
Sent to the model shortened: 5 decisions elided
  search_manual: 7 results replaced, its tool called again afterwards for 6
  get_lines: 2 results replaced, its tool called again afterwards for 2
  get_bills: 3 results replaced, its tool called again afterwards for 1
```

That is the scripted model. "Called again" is the cost of replacing a
result: the model fetched it a second time.

The run has a good score of its own in `evals/baseline.toml`: ten of ten on
Claude Haiku 5.5.

### The judge

```
make eval-judge run=<id>    # paid: one call to the judge model per conversation
```

Code checks cannot read what the assistant said. The judge can: a second
model (`MODEL_JUDGE`, Claude Sonnet 5.5 unless set) reads each conversation a
run recorded and says, for each rule that conversation is held to, kept,
broken or cannot tell.

- **It judges what the run holds:** each played scenario on its own rules,
  and each off-topic question of `make eval-retrieval-assistant` on whether
  the assistant said it is not covered.
- **It does not change passed or failed.** Its verdicts are a second score.
- **Everything not kept is printed** with the judge's reason and the
  message it points at.
- **Verdicts go to `eval-runs/<id>/judgements.jsonl`,** not in git. Running
  the command again asks only for what has no verdict yet.

### The search

```
make eval-retrieval             # ask every question and report
make eval-retrieval run=<id>    # show a run again
make eval-retrieval-assistant        # send the same questions to the assistant; n=5 for a trial, run=<id> to continue
```

This asks the search 101 questions the manual answers and 15 it does not,
all written by hand (`src/telco/evals/questions.py`). It is free: no model is
asked anything, and no data changes.

- **A question the manual answers** was written from one section, in a
  customer's words. It lists that section and any other that answers it too.
  The report says how often one of them was among the four sections the
  search returns, and how often it was first.
- **A question the manual does not cover** should get nothing back. The
  report says how often it did.
- **Every miss is printed** with what was returned, to be read: the fault
  may be the search or the label.
- **The time each search took** is reported: typical, and slowest.
- **The questions that changed** since the accepted run are listed by name,
  when that run's file is still on this machine: found now and not before,
  found before and not now. A total can hide a question lost behind one
  gained.
- **Results go to `eval-runs/<id>/retrieval.jsonl`,** not in git.

`make eval-retrieval-assistant` asks the same questions a second way: each is
sent to the running assistant as the first message of a new conversation,
and what is measured is the searches the assistant chose to make, in its own
words. With a real model set in `.env` this costs money. It leaves its
conversations in the system until `make reset`.

- **A question the assistant did not search for is listed as not found.**
  That is often right: it may answer from the account, or ask what the
  problem is first. Each one is to be read.

### The good scores

```
make eval-accept run=<id>    # make this run's scores the bar
```

`evals/baseline.toml` holds the scores of a run that was accepted, for each
kind of eval. It is in git, so moving the bar is a commit. Every eval
run ends by comparing itself with it, and exits with an error when it is
below.

- **The search asked directly may not fall at all.**
- **The search through the assistant and the judged rules may fall five
  points,** because a model does not answer the same way each run.
- **The scenarios may fall seven points,** which is one scenario of sixteen
  in a single pass. Ten repeats showed that happening in two passes of ten.
- **The figure is `allowed_drop` in the file.**
- **A run on another model, or of part of the set, is not compared,** and
  says so. The baseline in the file is for Claude Haiku 5.5; the scripted
  model is not held to it.
