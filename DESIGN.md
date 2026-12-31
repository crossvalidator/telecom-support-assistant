# Design note

## Architecture

![Architecture: the API gateway and the worker side by side above a shared data layer of Postgres and Redis Streams; the worker runs the agent turn workflow and the payment workflow as durable workflows](docs/architecture.svg)

The API gateway and the worker never call each other: everything between
them passes through the shared data layer. DBOS is a library in both
processes, not a separate service. Its queues and saved steps are tables in
Postgres.

| Part | Does | Never does |
|---|---|---|
| API gateway (FastAPI) | Accepts requests, writes rows, relays events to the client | Runs a workflow or calls a model |
| Worker (DBOS) | Runs every agent turn and every payment as a durable workflow | Serves HTTP |
| Postgres | Three schemas: the provider's data (`telecom`), conversations and payment requests (`support`), job queues and saved workflow steps (`dbos`) | |
| Redis Streams | Live events per conversation, re-readable from any point | Holds the only copy of anything |
| Mock payment provider | Charges and looks up charges by idempotency key; faults can be switched on | |

**The rule the design is built on: the model handles the conversation, and
code handles anything that must be right.** The model can start a payment
request and report its outcome. It cannot charge, approve, set an amount, or
decide that a bill is paid.

## Why a single agent

One agent (Pydantic AI) with eight tools, and code workflows beneath it.

- **Robustness.** The risky part of this problem is payment, and more agents
  would not make it safer. What makes it safe is that the charge is a
  workflow in code: checked, charged once with an idempotency key, verified,
  and resumed after a crash. Each handoff between agents is another place
  for context to be lost or an instruction to be misread.
- **Maintainability.** There is one set of instructions, which is the
  supplied policy almost word for word, and one list of tools. A behaviour
  change is made in one place and tested in one place.
- **Long-term scalability.** Load is handled by adding workers, which needs
  no change to the agent. New capabilities are new tools and new workflows.
  The point to split would be when the tools or policy no longer fit one
  prompt, or when an area needs a different model. The boundary is already
  there: each journey's tools and workflow are separate modules, so an area
  could move behind its own agent without changing the others.

## Assumptions

The supplied policy and data leave some things open. This is how each was
settled. "Departure" means we do something the policy says differently, "our
reading" means the policy can be read more than one way, and "silent" means
the policy does not cover it.

| # | What we assumed | Why | Policy |
|---|---|---|---|
| 1 | **The customer's approval starts the payment.** A workflow charges the card and confirms the result. The agent is told only when the payment has ended. | If the agent made the payment, an approved payment could be lost when a model forgets a step or a turn dies. | **Departure.** It tells the agent to call `make_payment`. See [policy-edits.md](docs/policy-edits.md). |
| 2 | **A bill is overdue when its status says "Overdue".** We never work it out from dates. A bill with a payment request waiting shows as "Awaiting Payment", not overdue. | By the dates alone, the assignment's own example bill would not be overdue. | **Our reading.** It says "check the bill status". Checking a status is not the same as calculating one, so we only read what is in the database. |
| 3 | **Business rules use the policy's fixed time, 25 February 2025.** Changing `SCENARIO_NOW` in `.env` and running `make up` changes it. | The data was written for that moment. With today's date, cards and contracts in the data would count as expired. | **Our reading.** It says "The current time is 2025-02-25". We use that time to decide whether a card or a contract has expired. Everything else uses the real clock. |
| 4 | **If we cannot find out whether a charge went through, a person decides.** We do not retry for ever or refund automatically. The customer is told not to pay again. | A guess in either direction risks a double charge or a false "paid". | **Silent.** |
| 5 | **If a request is declined, expires or fails, the bill goes back to "Overdue".** | The bill must be payable again. | **Silent.** |
| 6 | **A payment request waits 24 hours and then expires.** | A request cannot stay open for ever and block the customer's other bills. | **Silent.** |
| 7 | **A request is for the bill's full amount, paid with a card that has not expired.** If the bill changes before the charge, nothing is charged. | The customer approves an exact amount. | **Silent.** |
| 8 | **After three failed attempts to identify a customer, the conversation is transferred to a person.** | This limits guessing at other customers' details. | **Silent.** |

## Tradeoffs

| Decision | Gained | Given up |
|---|---|---|
| **The payment step departs from the policy.** The policy has the agent call `make_payment` and check the bill. Here the customer's recorded approval starts a workflow that charges and checks. | An approved payment cannot be lost because a model forgot a step or a turn died | Matching the policy to the letter. See [policy-edits.md](docs/policy-edits.md) |
| **Durable workflows** for turns and payments | A crashed worker resumes where it stopped without repeating a charge or a tool call | More moving parts than a single script |
| **DBOS for those workflows**, not Temporal | It needs only Postgres, which is already here. Temporal needs its own server | A younger tool with a smaller community |
| **Pydantic AI for the agent** | One interface to every model provider, which is how six models from three providers were run with no code change; typed tools; a scripted model for tests | A dependency on one library's way of running tools |
| **API and worker as separate processes** | A message is accepted even when the worker is down; either side restarts alone | Events need a transport between them |
| **The customer is stored on the conversation**, and no tool takes a customer argument | The model cannot be talked into reading another customer's data | A customer cannot switch accounts within one conversation |
| **Tools run one at a time** | A replay after a crash sees the same order of steps | Some speed when a model asks for two lookups at once |
| **Old tool results are replaced by markers** in what the model is sent, once a conversation reaches a size limit; the saved conversation stays whole | A long conversation costs less and stays under the point where a model's price rises; what the model saw at any turn can be rebuilt | The model must call a tool again for data it had; the provider rebuilds its cache each time results are replaced |
| **Older turns are sent as a summary** once a conversation is much longer still. A background job writes it at the end of a turn, in fields the agent supplies; no turn waits for it | A conversation can go on past what a model can read, and the customer never waits for a summary | The assistant works from a summary of the early part, not its words; a model call per summary |
| **Tests use a scripted model** | Free, repeatable tests of the code around the model | They say nothing about a real model's judgement or timing |
| **Search merges full-text and embeddings**, with a small local embedding model ([bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5), 33 million parameters) | Finds exact terms and paraphrases; no key or network needed | A larger embedding model may rank better; not yet compared |
| **A small local reranker orders the merged candidates** ([ms-marco-MiniLM-L-6-v2](https://huggingface.co/Xenova/ms-marco-MiniLM-L-6-v2), 80 MB) | The section that answers is returned more often, and much more often first | About 0.4 seconds of CPU on every search; search falls back to the merged order if it fails |

## How failures and unfinished requests are handled

- **The payment provider fails or times out:** the charge is retried with the
  same idempotency key, then looked up by that key. If the outcome still
  cannot be known, the request is parked for a person and the customer is
  told not to pay again. Nothing guesses.
- **The worker dies:** on restart each workflow carries on from its last
  saved step.
- **The customer leaves mid-payment:** the request belongs to the customer,
  not the conversation. In a new conversation the assistant finds it and
  carries on. A request nobody answers expires and the bill returns to
  Overdue.
- **The connection drops:** the client resumes the event stream from the
  last event it saw.
- **A request the assistant cannot carry out:** it is transferred to a human
  agent and the handoff is recorded.

## Limitations

- **Identification is a lookup, not proof.** As the policy specifies, a
  phone number, a customer ID, or a name with date of birth identifies a
  customer. The API has no login.
- **No scored evaluation of real models yet.** Six models were run once on
  twelve conversations and read by hand
  ([results](docs/model-runs/README.md)).
- **Four actions in the policy are not offered:** lifting a suspension,
  refuelling data, changing a plan and enabling roaming. The assistant
  explains what the account shows and transfers the customer.
- **A returning customer may be told their bill is "not overdue yet".** A
  bill with a payment request waiting has the status Awaiting Payment, and
  some models then judge it by its due date. The request itself is handled
  correctly.
- **A troubleshooting reply may omit its source.** The agent is asked to cite
  the manual sections it uses, and a reference to a section the search did
  not return is refused. Nothing forces a reference to be given.
- **Summaries of older turns have run only on the scripted model.** How well
  a real model carries on from one is not measured.
- **A conversation whose summaries keep failing is handed to a person** once
  it is too long to send. Nothing alerts anyone that the jobs are failing.
- **Not load tested.**
- **Traces and events hold what the customer said.** A production version
  would redact them.

## How it would grow

- **More usage.** Add API and worker processes; nothing is kept in a
  process's memory, and the queue still runs one turn per conversation at a
  time. The first limits would be Postgres connections and the model
  provider's rate limits.
- **Real identity.** A login fills the same field on the conversation that
  the identify tool fills today. The tools do not change.
- **More capabilities.** Each missing action is a tool plus a workflow with
  its own checks, following the payment pattern.
- **Model choice and quality.** Repeated, scored evals, and a comparison of
  models by cost per successful conversation.
- **Long conversations.** An alert on failed summary jobs, and a run of a
  conversation at the real size limit: the summaries were checked on a real
  model with low limits only.

The full design, including the payment state machine and each failure case,
is in [detailed-design.md](docs/detailed-design.md). What is not built is
listed in [future-work.md](docs/future-work.md).
