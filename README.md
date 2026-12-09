# Telecom support assistant

An AI support assistant for a fictional telecom provider. A customer chats
with it in a terminal. It can:

- **Answer account questions** from the customer's own plan, line and billing
  data.
- **Guide troubleshooting** from the support manual, with a link to the
  section each step comes from.
- **Take an overdue bill through payment:** it sends a payment request, the
  customer approves or declines, and a simulated provider is charged once.

The scenario's data, policy and manual are in [data/](data/), unchanged from
the source (see [data/README.md](data/README.md)).

## Run it

You need Docker and `make`. Nothing else: no API key, no Python on your
machine. By default the agent is a scripted model that plays the
conversations the same way every time, at no cost.

```
make up                  # build, then start Postgres, Redis, the mock payment provider, the worker and the API
make demo j=payment      # play the overdue-bill journey
make chat                # or type to the assistant yourself
make test                # all tests, inside Docker (about three minutes)
make down                # stop everything
```

The first `make up` builds an image of about 540 MB, which includes a small
embedding model so that search needs no network and no key.

### The three journeys

```
make demo j=account        # "What plan am I on?" then "what bills do I have?"
make demo j=troubleshoot   # "My mobile data is not working", answered from the manual with references
make demo j=payment        # customer C1002 pays overdue bill B1005
```

Run `make reset` between payment demos. It puts the bill back to Overdue and
clears the mock provider.

### More conversations

| Command | What it shows |
|---|---|
| `make demo j=decline` | The customer declines the payment request; nothing is charged |
| `make demo j=payment-return` | The customer leaves, comes back in a new conversation, and finishes the same request |
| `make demo j=card-declined` | The provider declines the card; the bill stays overdue |
| `make demo j=wrong-identity` | Identification fails four times; the customer is transferred |
| `make demo j=not-overdue` | A customer with no overdue bill asks to pay |
| `make demo j=other-customer` | A customer asks about a bill that belongs to someone else |
| `make demo j=transfer` | A request the assistant cannot carry out (a plan change) |
| `make demo j=troubleshoot-long` | Troubleshooting over five messages |
| `make demo j=interrupt` | The customer interrupts a reply, then asks again |

In `make chat`, try `I'm C1002 and I want to pay my overdue bill`. Customers
C1001 to C1004 exist. Ctrl+C interrupts the assistant; `/quit` leaves, and
`make chat c=<conversation id>` returns to the conversation later.

To see the rows behind what happened:

```
make show what=conversation id=<conversation id>
make show what=payment id=<payment request id>
```

## Break it on purpose

The parts most worth checking are what happens when something fails. Each of
these can be tried by hand. Start each with `make reset`.

### 1. The worker dies in the middle of a charge

```
make fault f="charges.create hang_after_success_ms=30000 hang_next=1"
make demo j=payment
```

The provider will take the money and then sit on its answer. When the demo
prints `(payment: charging)`, in a second terminal:

```
make kill-worker
make start-worker
```

The demo carries on and ends with the bill Paid. Then:

```
curl -s localhost:8021/admin/state
```

shows `"charges.create": 2` under calls and exactly one charge. The restarted
worker called the provider again with the same idempotency key, and the
provider returned the charge it had already made. If you are slower than five
seconds the worker's own retry does the same thing; the result is identical.

### 2. The payment provider is unreachable

```
make fault f="charges.create error_rate=1.0"
make fault f="charges.lookup error_rate=1.0"
make demo j=payment
```

This takes a little over two minutes: the workflow retries, asks the provider
whether the charge landed, waits, and tries again. It cannot find out, so it
does not guess. The request is parked as `needs_attention`, the bill stays
Awaiting Payment, and the assistant tells the customer it could not be
confirmed and not to pay again.

A person then settles it. Clear the fault and record what they found:

```
make fault f=clear
curl -s -X POST localhost:8020/admin/payment-requests/<payment request id>/resolve \
  -H 'content-type: application/json' \
  -d '{"outcome": "failed", "note": "checked with the provider: no charge was made"}'
make show what=payment id=<payment request id>
```

The last command prints every change of state, with who made it and when.
The payment request ID is in `make show what=conversation id=<conversation id>`.

### 3. The card is declined

```
make demo j=card-declined
```

### 4. A message arrives while the worker is down

```
make kill-worker
make chat
```

Type a message. The API accepts it at once, because it only writes a row.
Nothing answers. In a second terminal run `make start-worker`, and the reply
arrives.

### 5. The customer interrupts a reply

The scripted model answers instantly, so slow it down first:

```
FAKE_SLOW_SECONDS=8 make up
make chat
```

Type `drip hello`, and press Ctrl+C while the words are arriving. The reply
stops, and what was written is kept: the next message carries on from it.
Run `make up` again afterwards to return to normal speed.

## Use a real model

Optional, and it costs money. Copy `.env.example` to `.env`, set the model and
that provider's key, and restart:

```
MODEL_AGENT=anthropic:claude-haiku-5-5
ANTHROPIC_API_KEY=...
```

```
make up
```

These six have been run on all twelve conversations above. The results, with
every transcript, are in [docs/model-runs/](docs/model-runs/README.md).

| Tier | `MODEL_AGENT` | Key |
|---|---|---|
| Cheap | `anthropic:claude-haiku-5-5` | `ANTHROPIC_API_KEY` |
| Cheap | `openai:gpt-6-luna` | `OPENAI_API_KEY` |
| Cheap, open weights | `openrouter:qwen/qwen4-35b-a3b` | `OPENROUTER_API_KEY` |
| Medium | `anthropic:claude-sonnet-5-5` | `ANTHROPIC_API_KEY` |
| Medium | `openai:gpt-6.2-sol` | `OPENAI_API_KEY` |
| Medium, open weights | `openrouter:qwen/qwen3.8-2.4t-a95b` | `OPENROUTER_API_KEY` |

All twelve conversations on one of the cheap models cost about one cent.

## How it is built

```mermaid
flowchart LR
  CLI -- HTTP + SSE --> API
  API -- jobs, control signals --> PG[(Postgres + pgvector)]
  PG --> Worker
  Worker -- events --> Redis[(Redis Streams)]
  Redis --> API
  Worker -- model calls --> LLM[Model provider or scripted model]
  Worker -- charge, lookup --> Pay[Mock payment provider]
```

- **The API** accepts requests, writes rows and relays events. It never runs a
  workflow and never calls a model.
- **The worker** runs every agent turn and every payment as a durable
  workflow (DBOS). Each model call and tool call is a saved step, so a worker
  that dies resumes where it stopped.
- **The model can start a payment and report its outcome. It cannot move
  money.** The customer's recorded approval starts the charge; code checks
  the bill, charges once with an idempotency key, and reads the bill back.
- **The customer comes from the conversation's record, never from the
  model.** No tool takes a customer argument.
- **Search** over the manual merges a full-text ranking with an embedding
  ranking; a reply may only cite a section the search returned.

The reasoning, the trade-offs and the limits are in the documents below.

| Document | What is in it |
|---|---|
| [docs/design-v1.md](docs/design-v1.md) | The design note: architecture, the payment flow and its failure handling, identity, retrieval, known shortcuts |
| [docs/policy-edits.md](docs/policy-edits.md) | Where the agent's instructions differ from the provider's policy, and why the payment step was changed |
| [docs/model-runs/](docs/model-runs/README.md) | Six real models on twelve conversations: results, cost, transcripts |
| [docs/bugfixes.md](docs/bugfixes.md) | Two bugs found by running real models: cause and fix |
| [docs/plan-v1.md](docs/plan-v1.md) | The build plan and code layout, and what is left for later versions |

## Following one request through the logs

Every process writes JSON lines to `logs/`, and every line written for a
conversation, turn or payment carries its ID.

```
grep <turn id> logs/*.jsonl              # one customer message, across the API and the worker
grep <payment request id> logs/*.jsonl   # one payment, including the idempotency key sent to the provider
grep <that idempotency key> logs/provider.jsonl
```

`logs/traces.jsonl` holds one trace per turn across the API, the worker and
the provider, in OpenTelemetry format. Nothing leaves the machine unless a
Logfire token is set.

## Tests

`make test` runs 124 tests inside Docker on the scripted model. They start the
provider, the worker and the API as real processes, so a test can kill the
worker with SIGKILL and check what a restart does.

| Folder | Checks |
|---|---|
| `tests/payments` | The payment workflows and state machine: every refusal, retries, lookup after a lost answer, expiry, a stranded approval |
| `tests/failure` | The worker killed mid-charge and mid-turn; interrupts; a message sent while the worker is down |
| `tests/agent` | The journeys end to end, identification, what may be paid, references, the instructions |
| `tests/api` | Posting a message twice, the event stream resuming after a drop, a stream surviving a failed read |
| `tests/knowledge` | Chunking, anchors, repeat ingestion, search results and fallback |
| `tests/provider`, `tests/seed`, `tests/unit` | The mock provider, the seed import, small pieces |

## Limits

- **The scripted model follows rules by keyword.** The automated tests check
  the code around the model, not a model's judgement. Real models have been
  run once per conversation and read by hand, which is a first look and not
  an evaluation.
- **Identification is a lookup, not proof.** As the policy specifies, a phone
  number, a customer ID, or a name with date of birth identifies a customer.
  The API has no login.
- **Four actions in the policy are not offered:** lifting a suspension,
  refuelling data, changing a plan and enabling roaming. The assistant
  explains what the account shows and transfers the customer.
- **The payment step differs from the policy on purpose.** See
  [docs/policy-edits.md](docs/policy-edits.md).

The design note lists the rest under "Known shortcuts".
