# Detailed design

Status: built. The short version is the [design note](../DESIGN.md); this is the full detail behind it.

## What it does

A customer chats through a CLI. The assistant identifies them as the policy
requires, answers account questions from the database, answers troubleshooting
questions from the manual with section references, and takes an overdue bill
through request, customer approval, charge and verification. Replies stream.
A crash, a dropped connection or an unavailable payment provider never causes
a double charge or a lost request.

## Parts

![Architecture: the API gateway and the worker side by side above a shared data layer of Postgres and Redis Streams; the worker runs the agent turn workflow and the payment workflow as durable workflows](architecture.svg)

The API gateway and the worker never call each other: everything between
them passes through the shared data layer. DBOS is a library in both
processes, not a separate service. Its queues and saved steps are tables in
Postgres.

| Part | Does | Never does |
|---|---|---|
| API (FastAPI) | Accepts requests, writes rows, relays events as SSE | Runs a workflow or calls a model |
| Worker (DBOS) | Runs agent turns, payment workflows and the jobs that summarise a long conversation; embeds search queries | Serves HTTP |
| Postgres | Telecom data (imported from `db.toml`), conversations, payment requests, manual sections, DBOS state | |
| Redis Streams | Live events per conversation, re-readable from any ID | Holds the only copy of anything |
| Mock payment provider | Charge and lookup by idempotency key, with fault injection | |
| CLI | Runs inside Compose, so a reviewer needs only Docker | |

Both processes are async, and so is every call to Postgres and Redis: a call
that is waiting holds no thread. The number of database calls in progress is
limited by the connection pool (`DB_POOL_SIZE`, ten per process) and a call
that cannot get a connection within `DB_POOL_TIMEOUT_SECONDS` fails. The one
thing sent to a thread is the embedding model, which is CPU work.

## What crosses each boundary

Every message is plain data with a version field.

| Kind | Message | Fields |
|---|---|---|
| Job | `agent_turn` | conversation ID, turn ID, text, origin (`customer` or `system`) |
| Job | `request_payment` | request ID, conversation ID, customer ID, bill ID, time allowed to answer |
| Job | `settle_payment` | payment request ID |
| Event | turn start, text, tool call, tool result, step reset, payment request, payment progress, payment result, handoff, turn end | sequence number (the stream ID), conversation ID, workflow ID (the turn ID for a turn's events), step, attempt |
| Control signal | payment decision | payment request ID, amount, `approve` or `decline`, payment method, the conversation the customer is in now |
| Control signal | cancel turn | turn ID, conversation ID |

Jobs are defined in `jobs.py` and events in `events.py`. The payment decision
is defined in `control.py`. The cancel signal is defined in `signals.py`: it
travels from the API to the workers on a Redis pub/sub channel.

**The queue.** Jobs travel on DBOS queues, which are rows in Postgres; there
is no separate broker. The API enqueues by writing a row and returns. Workers
take jobs from the queue, so adding workers adds capacity, and a job whose
worker dies is picked up again. Two queues: one for agent turns, one for
payment workflows, each with its own concurrency limit.

One way to start a turn, one way to publish an event, one way to cancel.
A turn is one DBOS workflow; its ID is the turn ID and appears in every log
line. One turn runs at a time per conversation.

## Identity

A conversation starts with no customer. The agent asks, then calls
`identify_customer` with a phone number, a customer ID, or a full name plus
date of birth, as the policy lists. Code checks the match and writes the
customer ID on the conversation row. Every other tool reads the customer from
that row and takes no customer argument, so the model cannot read another
customer's data. Until the conversation is identified the account tools and
the manual search refuse: the policy says technical support starts with
identifying the customer. A conversation cannot change customer once set. Failed
attempts are counted on the conversation row; after three, identification is
closed for that conversation and the customer is transferred to a person.

The instructions do not say who the customer is. They are the same text for
every customer and every turn, which is what lets a provider cache them. The
agent knows the customer from the result of `identify_customer`, which stays
in the conversation, and `get_customer` returns who the conversation is bound
to at any time. An earlier version wrote "identified: yes/no" into the
instructions at the start of each turn. In the turn where identification
happened that line was out of date, and one model kept obeying it and called
the identify tool until the turn hit its limit.

## Agent and tools

One agent (Pydantic AI). Its instructions are the provider's policy, word
for word apart from a few listed edits (see "How the policy is carried out").
The manual is searched, not pasted in.

| Tool | Kind |
|---|---|
| `identify_customer` | binds the conversation to a customer |
| `get_customer`, `get_lines`, `get_bills`, `get_plans` | read |
| `search_manual` | read: returns sections with IDs |
| `get_payment_request` | read: the customer's most recent request and its bill's status |
| `send_payment_request` | starts the payment flow for one bill; returns the request or the reason it was refused |
| `transfer_to_human_agents` | records a handoff row and ends the turn with the policy's fixed message |

Each tool does its work in one saved step. `transfer_to_human_agents` is the one tool
that ends the turn: its return value closes the reply, so the fixed message is
written by code and the model cannot reword it. The message reaches the client
with the handoff event, so it is shown even when the model wrote a sentence of
its own before calling the tool.

**The saved reply is what the customer was shown.** A model may write text,
call a tool and then write more. Every piece is streamed, and the reply saved
with the turn is all of them in order, separated by a blank line. That holds
however the turn ends. A reply that was sent back for a wrong reference is
left out, because the customer was told to disregard it. The model's own
history is a separate record, kept for the model.

Limits per turn: model calls, tool calls and wall-clock time. A turn that
reaches one ends as `stopped`.

**Time is enforced during a model call, not only between calls.** A provider
can stop answering in the middle of a call, so two clocks run on every wait
for the model, both for its answer to begin and for each piece of it:

- **One attempt** has `MODEL_TIMEOUT_SECONDS` (60) from its start to the last
  piece of its answer. An attempt that runs out fails and the step tries
  again, as it does for any failed model call. The provider's client makes no
  retries of its own, so the step is the only thing that retries.
- **The turn** has `TURN_MAX_SECONDS` (120) from the moment it started. When
  that passes, the call is ended where it is and the answer so far is saved
  with a mark, exactly as an interrupt does it. The turn ends as `stopped`
  with the reason `time_limit`, and keeps what the customer was shown.

The turn's end is its start time on the turn's row plus the limit, so a
worker that picks the turn up after a crash holds it to the same moment.

### Interrupting a turn

The customer can interrupt the assistant at any moment (Ctrl+C in the CLI,
`POST /turns/{id}/cancel` for any client). An interrupt stops the work; it
does not erase it.

- **The request is a timestamp on the turn's row,** written once. Asking twice
  changes nothing.
- **The worker is told at once.** After writing the row the API sends a
  signal to every worker. The worker running the turn wakes it, and the turn
  stops waiting on the model, also when the model has sent nothing yet.
- **The row is still read, in case the signal was lost:** before every model
  call, and once more when a model answer is complete, so a tool the model has
  just asked for is not started. A worker that loses its connection to the
  signal channel reads the rows of its running turns when it joins again.
- **Mid-reply, the stream is ended where it is.** The model-call step saves
  the short answer with a mark instead of failing, so it is not retried and
  not paid for twice. After a crash the workflow reads the same marked answer
  and stops at the same place.
- **Everything the turn did is kept in the model's history:** the customer's
  message, tool calls and their results, and the part of the reply already
  written. A note follows saying the customer interrupted and the rest was
  never sent. A tool call left without a result is closed as "interrupted"
  before the history next goes to a model.
- **The turn ends as `cancelled`** and its row keeps the partial reply, which
  is exactly what the customer was shown.
- **A turn still waiting in the queue** is cancelled when it starts, before
  any model call. Its message stays in the conversation.

Turns stopped at a limit and turns that failed are kept the same way, with a
note saying why there was no reply. The next message carries on from there.

What an interrupt does not undo: a tool that already ran. A payment request
that was opened stays open, and the customer answers or ignores it as usual.

## Long conversations

Every turn sends the model the conversation so far. In a long one most of
that is old tool results: measured on recorded conversations with Claude
Haiku 5.5, about four fifths of the tokens. A search of the manual returns
about 4,000 characters and a read of the customer's lines 2,300 to 3,700, and
each would otherwise stay in the conversation for good.

**Elision** replaces old tool results, in what the model is sent, with a
short marker. The saved conversation is never changed. The tool call and its
arguments stay, so the model still sees that it looked something up.

It is written here, not taken from one provider's API, because the assistant
runs on any model. The choices follow Anthropic's own context editing: a
trigger near a real limit, the most recent results kept, and nothing replaced
unless that frees enough to be worth the provider rebuilding its cache.

Elision comes first, at 90,000 tokens. A conversation that keeps growing
after it has its older turns sent as a summary, from 300,000 tokens; see
"Summaries of older turns" below.

### When results are replaced

- **Once, at the start of a turn,** inside the `begin_turn` step, before the
  first model call.
- **The measure is the provider's own count:** the input and output tokens of
  the conversation's last model call, read from the saved messages. The input
  count includes tokens read from the provider's cache.
- **A decision is taken once the conversation reaches 90,000 tokens.** That
  is just under the point where Claude Haiku 5.5's price per token rises.
- **Results are replaced only if that frees at least 20,000 tokens.**
- **The two limits are a map from model name to numbers** (`ELISION_LIMITS`),
  with a default entry that every model uses for now.
- **A decision to replace removes everything it may.** There is no target
  size, because none can be promised: what is left is the customer's
  messages, the replies and the results that are kept.

### What is replaced

- **Only tool results, and only of tools that have a rule.** The rules are one
  table (`agent/elision_rules.py`) that lists every tool with a rule or with
  "never". A test fails if a tool the agent has is missing from it.

  | Tool | Rule |
  |---|---|
  | `search_manual` | Each section's marker and heading are kept; the text goes. "Call search_manual again if you need it." A search that found nothing is left as it is |
  | `get_customer`, `get_lines`, `get_bills`, `get_plans` | "Removed to save space and may be out of date. Call the tool again if you need it." |
  | `identify_customer`, `get_payment_request`, `send_payment_request`, `transfer_to_human_agents` | Never |

- **Kept whole:** the three most recent results that could be replaced
  (`ELISION_KEEP_RECENT_RESULTS`), any result under 250 characters, and
  everything the current turn fetches.
- **A result is replaced once.** Its marker never changes afterwards, so the
  provider's cache holds from one decision to the next.
- **The assistant's instructions do not change.** The marker carries the
  explanation.

### The record

Two tables, both only ever added to.

- **`support.context_decisions`:** one row each time the start of a turn found
  the conversation over its limit, whatever was decided: the turn, the token
  count, the outcome (`elided`, `not_worthwhile`, `nothing_to_remove`), an
  estimate of the tokens freed, and the settings in force.
- **`support.context_replacements`:** one row per replaced result: which
  result (its turn and tool call ID), the exact marker, the version of the
  rule that wrote it, and its length before and after.

The marker is saved, not rebuilt from the rule, so changing a rule later does
not change what an old conversation shows. One function
(`Elision.view`) builds what the model is sent from the saved messages and
these rows. What the model was sent at an earlier turn is the messages before
that turn with the replacements decided up to it.

`GET /conversations/{id}` lists a conversation's decisions and replacements,
and `make show what=conversation` prints them.

### References

A reply may cite a section only if a search returned it, and the link is
built from that section's heading and address. That check reads the whole
saved conversation, not what the model was sent. So a section whose text was
removed can still be cited, and the reference shown to the customer still
carries its text. A section's marker, such as `S12`, is its fixed place in
the manual, so it means the same in every turn.

### What happens when things fail

| What fails | What happens |
|---|---|
| Deciding or saving raises an error | Logged. The turn runs with the replacements already on record. The next turn decides again |
| The worker dies while a decision is being saved | The decision and its replacements are one transaction: all of it is saved or none |
| The step runs twice | A turn has one decision, with an ID derived from the turn's. The second run saves nothing and reads back what the first saved |
| The workflow is re-run after a crash | It reads the step's saved result: the whole conversation and the replacements in force, and builds the same messages |
| A turn was in progress during the deploy that added this | Its saved step result has the older shape and is read as a conversation with nothing replaced |
| The conversation stays over the limit | The decision is recorded and the conversation carries on. A summary of its older turns, at a higher limit, is what acts on it |

### What the estimate is for

A provider counts tokens for a whole call, not for one result, so what a
decision would free is estimated from the results' length. Fitted to 488
recorded turns on Claude Haiku 5.5, a tool result is about 2.1 characters per
token and ordinary text about 3.1: tool results are dense with addresses, IDs
and numbers. The figure is one setting for every model. It is used only for
the "at least 20,000" test; the trigger uses the provider's count. An exact
count was not used because it needs a different tokenizer for each provider.

### How far it has been checked

- **On the scripted model,** through a real worker with low limits: old
  results reach the model as markers and are saved whole, a section whose
  text was removed is still cited and linked, and later decisions add rows
  without touching earlier ones.
- **On Claude Haiku 5.5,** the two long scenarios with low limits, five
  times each (`make eval-elision n=5`). All ten passed their checks. When it
  needed account data that had been replaced it called the tool again, every
  time, and it never mentioned a marker to the customer. The judge found 43
  of the 45 rules kept. The two broken ones are slips the same model makes
  with nothing replaced: it read "8.7 GB used" from a fresh result as 8.7 GB
  left, and it told a customer to turn a VPN off when the manual only lists
  a VPN as a cause.
- **That run kept only one recent result,** to provoke the hard case. So
  what it says about cost is an upper bound: every replaced read of the
  customer's lines was fetched again.
- **Not checked:** a conversation that is really 90,000 tokens long. The
  logic does not depend on the size of the limit, but how a model copes with
  a conversation of that length is not measured.

## Retrieval

**Ingestion** is a command run once at start, safe to run again. It reads the
documents named in a small manifest, splits each by its headings, embeds each
chunk with a small local model built into the image (no key, no network at
run time), and stores text, full-text index and embedding in Postgres. Only
chunks whose text changed are embedded again.

**Search** runs a full-text ranking and an embedding ranking, merges them by
reciprocal rank fusion, and then reranks: a second small local model reads
the question beside each merged candidate, up to twenty, and scores the
pair. The four best by that score go to the assistant.

- **Why rerank.** The merge knows only each candidate's position in two
  lists. The reranker reads the question and the section together, which
  orders them better: on the written questions (see the retrieval eval) the
  section that answers is returned more often and is far more often first.
- **The model** is `Xenova/ms-marco-MiniLM-L-6-v2`, about 80 MB, run on the
  CPU by the library that runs the embedding model, and built into the image
  the same way. A model twice its size was tried and did no better on these
  questions.
- **It reads the heading path and the first 120 words of a section,** not
  the whole of it. Scoring time grows with the text read, and whole sections
  took about a second a search; this takes under half. The ranking was no
  worse for it: read whole, the two long lists of device actions look a
  little relevant to everything. The assistant is still given the whole
  section. The figure was chosen on the same questions it is measured with,
  so the gain is somewhat flattered.
- **It orders; it does not decide whether to answer.** Search returns
  nothing only when no word of the question is in the manual and no section
  is close in meaning, as before. A cut-off on the reranker's score was
  tried for off-topic questions and rejected: a customer's wording scores
  low even against the right section, so a cut-off that silenced every
  off-topic question silenced a fifth of the real ones.
- **Either model can fail without failing the search.** If the embedding
  step fails, search uses the full-text ranking alone. If the reranker
  fails, or takes more than two seconds, the candidates keep their merged
  order. The result records which happened.
- **The cost is time:** some tenths of a second of CPU on every search, in a
  thread, so the event loop stays free. A scoring that passes its time limit
  cannot be stopped; it finishes unheard. Many searches at once share the
  worker's processors, and that has not been measured.

The embedding ranking compares the query against every section: a full scan,
with no vector index. That is deliberate at this size. The manual is 34
sections, a full scan of them takes well under a millisecond, and it always
returns the true closest matches. A vector index skips rows to go faster and
is very slightly less accurate, which only pays off on a much larger table.
The keyword side does have an index (GIN) on its text-search column.

**References** are inline links to the exact section of the source document.
The model writes only a marker; code turns it into the link and sends back a
reply that cites a section the search did not return. A reply that cites
nothing is accepted: code cannot tell a forgotten reference from a reply that
rightly has none. How often a real model cites when it should is a question
for scored evals, which are future work.

## Troubleshooting

The manual names device actions such as `check_status_bar` and
`toggle_airplane_mode`. Its own heading calls them "what the user can do on
their device": in the benchmark the customer runs them on a simulated phone.
Here there is no phone to call, so they are not agent tools. The agent guides
the customer one step at a time in plain words ("Is Airplane Mode on in your
status bar?"), waits for the answer, and picks the next step from the manual.
Each step cites its section.

Where the manual points at account data (line suspended, data limit reached,
roaming not enabled on the line), the agent checks it with its read tools.
Where the fix is an account action the agent cannot take, or the manual says to escalate
(a locked SIM), the agent transfers to a human.

## Payment flow

The model starts the flow and reports its outcome. Every step in between is
code, in the policy's order. The model never charges, approves, supplies an
amount or decides that a bill is paid.

1. The agent calls `send_payment_request` with a bill ID.
2. The request workflow checks the bill is Overdue, checks no other bill of
   this customer is Awaiting Payment, checks a usable payment method is on
   file, reads the amount from the database, writes a payment request row and
   sets the bill to Awaiting Payment. A failed check is returned to the agent
   as a refusal with its reason.
3. The agent tells the customer a request was sent. The CLI shows the request
   from the event, not from the model's words.
4. The customer approves (choosing a payment method on file) or declines in
   the CLI. The API stores the decision against the request ID and amount and
   enqueues the settle workflow. Its ID is derived from the request ID, so a
   repeated decision starts nothing new.
5. The settle workflow re-checks that the bill is still waiting for exactly
   this amount, calls the provider with an idempotency key derived from the
   request ID, sets the bill to Paid, then reads the bill back and confirms
   Paid. For a decline it only reports the outcome.
6. The workflow publishes a payment result event, which the CLI prints, and
   starts a `system` turn so the agent can explain the outcome to the
   customer. The turn's text is an automated message that carries no outcome.
   It tells the agent to call `get_payment_request`, which reads the request
   and the bill from the database. A customer who types the same words gets
   the true state read back, not a payment.

The system turn goes on the same queue as the customer's own messages, so it
waits its place in the conversation. A request that expires unanswered gets no
agent turn: the customer has gone, and the next conversation finds the state
through the tools.

### States of a payment request

![States of a payment request: created as awaiting approval; the customer approves, declines, or lets it expire; an approved request moves to charging, then to paid, failed, or needs attention; a person resolves needs attention to paid or failed](payment-states.svg)

`declined`, `expired` and `failed` put the bill back to Overdue.
`needs_attention` leaves it Awaiting Payment, which also blocks a second
request, until a person resolves it. Each change of state is one conditional
update (`... WHERE status = <expected>`), so of two racing changes only one
wins, and each is appended to `payment_request_events` with its time, actor
and workflow ID.

### While waiting for the customer

No workflow and no agent is running. The request workflow has finished and the
agent's turn has ended with its reply. The wait is a row, not a process:

| Table | Shows |
|---|---|
| `payment_requests` | `awaiting_approval`, with `expires_at` |
| `bills` | Awaiting Payment |
| `turns` | the turn that started it: `completed` |
| DBOS workflow status | request workflow: `SUCCESS`; nothing pending |

The customer can keep chatting about other things. Asking to pay again
returns the open request instead of creating another.

### Deadlines

| Wait | Limit | Then |
|---|---|---|
| Customer decision | `PAYMENT_REQUEST_TTL`, default 24 hours | A scheduled sweep marks it `expired`. The decision endpoint also checks the time, so a late approval is refused even before the sweep runs |
| One provider call | a few seconds | Retried with the same key, capped attempts |
| One attempt at a model call | `MODEL_TIMEOUT_SECONDS`, default 60 | Abandoned and retried, capped attempts |
| One turn | `TURN_MAX_SECONDS`, default 120 | The model call in progress is ended; the turn is `stopped` and the next message runs |
| Provider retries used up | | Lookup by key, then a later round with the same key, capped rounds |
| Rounds used up | | Provider says it never saw the charge: `failed`, nothing was charged. Provider could not be asked: `needs_attention` |
| Approval recorded but its job never enqueued | 30 seconds | The sweep finds the approved request and starts the job |
| Agent turn | model calls, tool calls, wall-clock | Turn ends as `stopped` with the reason |

### Idempotency

Keys are computed (uuid5) from IDs that already exist, never random, so a
retry or a replay after a crash produces the same key.

| Action | Made safe to repeat by |
|---|---|
| Customer message | `Idempotency-Key` header, unique per conversation |
| Model call in a turn | Saved as a DBOS step; a replay reads the answer back |
| `send_payment_request` | Workflow ID from turn ID and tool call ID; a unique index allows one open request per customer |
| Approve or decline | Conditional update on `awaiting_approval` |
| Settle workflow | Workflow ID from the request ID, whether the approval or the sweep starts it |
| Provider charge | Idempotency key from the request ID; lookup by the same key |
| Bill to Paid | Conditional update, in one transaction with the request's state |
| `identify_customer` | Sets the customer only if unset; attempts are capped |
| `transfer_to_human_agents` | Handoff ID from the turn ID: one handoff per turn |
| Payment outcome turn | Turn ID from the request ID |
| Interrupt a turn | A timestamp on the turn's row, written once |
| Read tools, `search_manual` | No side effects |
| Events | Sequence number; duplicates dropped |

### Compensation

The charge is one call with no separate hold, so there is little to undo.

- **Before the charge:** the only thing to undo is the bill's status, which
  goes back to Overdue.
- **Charged, then our own update fails or the worker dies:** go forward, not
  back. The workflow resumes and marks the bill Paid. The money was rightly
  taken, so a refund would be wrong.
- **Outcome unknown:** look the charge up by key. Found: carry on. Not found:
  retry with the same key in a later round; if the provider still has not
  seen it after the last round, nothing was charged and the request fails.
  Cannot ask: `needs_attention`, closed later by a person through an
  operator endpoint.
- **No automatic refund.** The bill's status and amount are re-checked
  immediately before charging. If a charge ever lands on a bill that can no
  longer take it, the request is parked for a person.

### Failures

| Failure | Result |
|---|---|
| Card declined | Request closed, bill back to Overdue, customer told |
| Provider fails for a while | Capped retries, then later rounds; the customer is told it is taking longer |
| Provider unreachable throughout | The request is parked as `needs_attention` and blocks a second request |
| Bill changed between request and approval | Not charged; request fails |
| API dies after recording an approval | The sweep starts the charge |
| Provider charged but did not answer | Workflow looks the charge up by the same key; never guesses |
| Worker dies mid-charge | Resumes on restart; the key prevents a second charge |
| Decision sent twice | Second is ignored |
| No decision before expiry | Request expires, bill back to Overdue |
| Customer leaves after step 2 or 4 | The request row keeps its state; a later conversation finds it after identification and continues. The decision names the conversation the customer is in now, and the outcome is reported there |
| Customer interrupts mid-reply | The reply stops; what was written stays in the conversation with a note; the next message carries on |
| Worker dies mid-turn | The turn resumes on restart. Saved model and tool answers are read back, so no tool runs twice and no second payment request is made |
| Model call fails part-way through a reply | Retried, capped. Watchers are told to discard the half reply |
| Model stops answering in the middle of a call | The attempt is abandoned at its time limit and retried. When the turn's time is up it ends as `stopped`, and the conversation's next message is answered |
| Customer's message posted twice | One turn |
| Message posted while no worker is running | Accepted and queued; answered when a worker returns |

## How the policy is carried out

Their `main_policy.md` stays in the repo unchanged, and it is the agent's
instructions: word for word, except for a few edited passages and one added
section. [policy-edits.md](policy-edits.md) lists each edit and its reason,
and a test fails if any other line of the policy is missing from the
instructions. Tool names follow the policy.

Every rule the policy gives the model is also checked in code:

| Policy rule | Checked by |
|---|---|
| Identify the customer by phone, ID, or name plus date of birth | `identify_customer`; every other tool refuses until the conversation is identified |
| Only an Overdue bill gets a payment request | The request workflow |
| One bill Awaiting Payment per customer | The request workflow and a unique index |
| The customer accepts before payment is made | The charge starts only from a stored decision |
| Confirm Paid before telling the customer | The settle workflow reads the bill back; the agent reads the outcome with a tool |
| Transfer with the fixed message | `transfer_to_human_agents` ends the turn with it |
| One tool call at a time | The agent runs tool calls one after another |
| No information beyond tools and documents | A reply may only cite manual sections a search returned |

### Tool calls run one at a time, but the model is not forced to ask for one at a time

Two different things, decided separately.

**In code, tools run one after another.** This is a setting we chose on the
agent, not something DBOS enforces. DBOS numbers a workflow's steps in the
order they start, and after a crash it matches each step to its saved result
by that number. Two tools running at the same moment would start their steps
in an order that depends on timing, so a replay could hand one tool the
other's saved result. Running them in sequence fixes the order. Our tools
take milliseconds, so it costs almost nothing. The alternative, each tool in
its own child workflow, allows true parallelism at the price of more moving
parts; it was not worth it here.

**The model may still ask for two tools in one answer.** A provider setting
can forbid that, and we leave it off:

- Nothing unsafe follows. The calls run in order and each tool makes its own
  checks.
- It saves money. Two lookups in one answer is one model call instead of two,
  and each extra call re-sends the conversation.
- The setting is not honoured by every provider, so it could not be relied on.

The policy's line "one tool call at a time" is in the instructions word for
word, so models are asked to follow it. Which models do is something the
evals record. The cost of our choice: when a model asks for two tools at
once, it chose the second without seeing the first's result.

The model has initiative, not authority: it decides when to take a step, and
code decides whether the step is allowed.

### The one change of process

The policy has the agent call `make_payment` after the customer accepts. Here
the customer's recorded acceptance starts the payment, and a workflow charges
and confirms it. Waiting for a payment to be confirmed has no fixed length
and needs deadlines, retries and a parked state, which is a workflow's job
and not a model's. The policy's intent, no payment without acceptance and no
"paid" before PAID, is guaranteed in code.

Lifting a suspension, refuelling data, changing plan and enabling roaming are
not offered; the agent explains what the account shows and transfers.

### What code says, and what the agent says

| Moment | Who speaks | Why |
|---|---|---|
| Customer accepts the request | Code: "I can see you accepted... processing now" | A recorded fact. Instant, free, and the agent is not woken while a payment is in progress |
| Customer declines | Code: "nothing was charged. What would you like to do instead?" | The same |
| Payment ended: paid, failed, or could not be confirmed | The agent, after reading the outcome with a tool | It may need to explain and offer a next step |
| A parked payment is resolved by a person | The agent, in a new turn | The customer was told it could not be confirmed |

Messages code writes for the model begin `[Automated message]`. They are
ordinary user-role messages, because a model API has no other place for them,
so the instructions tell the model they were not typed by the user and that
facts are read with a tool.

## Clock

`SCENARIO_NOW` defaults to the policy's time, 2025-02-25 12:08 EST. Business
rules use it. Operational timestamps and deadlines use real time.

### Summaries of older turns

Elision cannot shrink the customer's messages or the replies, so a long
enough conversation still grows. **Compaction** sends the older turns to the
model as one summary, with the most recent turns whole after it. The saved
conversation is not changed by this either. The design, with a worked
example, is in [compaction-design.md](compaction-design.md).

- **Decided at the end of a turn, by code.** Once the turn's last model call
  counted 300,000 tokens or more, the turn's workflow puts a job on a queue
  of its own. The customer already has the reply, and no turn waits for the
  job.
- **Turns carry on meanwhile.** A turn that starts before the job ends is
  sent the whole conversation. The first turn to start after it ends is sent
  the summary.
- **The ten most recent turns are sent whole**
  (`COMPACTION_KEEP_RECENT_TURNS`). The summary covers every turn before
  them. The limits are a map from model name to numbers
  (`COMPACTION_LIMITS`), as elision's are.
- **One unfinished job per conversation.** The job is queued under the
  conversation's ID, and DBOS refuses a second while the first is queued or
  running.
- **No job is asked for while a finished summary is still unused.** A
  summary written during a turn has not been sent to any turn yet, and that
  turn's count is of the conversation without it. Its end asks for nothing.
- **The model writes the summary in fields the agent supplies.** The service
  (`context/compaction.py`, `context/compacting.py`) knows nothing about
  telecom. An agent registers a schema and instructions under a name
  (`agent/summary.py`), and a job carries the name. This agent's fields are
  the customer, the issues raised, established facts, exact identifiers,
  steps tried, payment requests, commitments, open questions, the current
  state and the next action. No fact is written into a summary by code.
- **The summary reaches the model as one message:** a fixed line saying what
  it is, then the fields as JSON. A second summary is written from the first
  one and the turns since, not from the whole conversation.
- **Which summary a turn was sent is on the turn's row,** chosen once as the
  turn moves from queued to running. A re-run of the workflow sends the same
  one.
- **On the first turn sent a new summary no size is checked.** The only
  count there is belongs to the conversation before the summary. Elision and
  the hard limit below are both left out for that one turn; its own model
  call gives the next turn a count.
- **The record is the same two tables.** A job that ends saves one decision
  of kind `compaction`: `compacted`, with a row holding the summary and the
  last turn it covers, or `failed`, with the reason. A job that has not
  ended has no row; its state is DBOS's, under an ID derived from the turn
  that asked. `GET /conversations/{id}` and `make show what=conversation`
  give all three, and say for each turn which summary it was sent.

| What fails | What happens |
|---|---|
| The model that writes the summary cannot be reached, or its answer never fits the fields | The job ends as `failed`, with the reason on record and an error in the log. Turns carry on with the whole conversation. The next turn to end over the limit asks again |
| Jobs keep failing | Each failure is a row. There is no cap, so the failures stay visible. Nothing alerts a person yet |
| The worker dies during a job | DBOS runs the job again; a summary is saved once, under an ID derived from the turn |
| Asking for a summary raises | Logged. The turn has already ended as it would have |
| The newest summary cannot be read when a turn begins | The step is tried five times. If it still fails, the turn is sent the whole conversation. A summary is never a reason for a turn to fail |

### The hard limit

A turn that starts at 900,000 tokens or more does not call the model: the
call would be refused. The customer is transferred to a person, with the
fixed transfer message, and the turn ends as `stopped` with the reason
`conversation_too_long`. Each such turn asks for a summary again, and once
one is written the next turn is answered as usual.

This is reached only if summaries have failed all the way from the first
limit to this one. Leaving out the oldest turns, so that the assistant could
still answer, was considered and not built: it would be a third way of
shortening a conversation, for a fault an engineer should find from the
failed jobs on record.

### How far summaries have been checked

- **On the scripted models,** through a real worker with low limits: a later
  turn is sent the summary and the recent turns, the saved messages stay
  whole, a section from a summarised turn is still cited, a second summary
  is written from the first, a failed job is on record and asked for again,
  and a turn handed off as too long is followed by an answered one once a
  summary is written.
- **`make eval-compaction` on the scripted model:** both long scenarios
  passed, with sixteen summaries written over twenty-one turns and none
  failed.
- **`make eval-compaction n=5` on Claude Haiku 5.5,** with summaries from
  8,000 tokens and two recent turns kept: all ten conversations passed,
  forty-five summaries were written and no job failed, and 57 of 105 turns
  were sent a summary. The judge, Claude Sonnet 5.5, found every rule kept
  in every conversation, 55 of 55, including the rule that the assistant
  does not forget or contradict what was established earlier. This run is
  the baseline for the summarised run.
- **Not measured:** how much detail is lost when a summary is written from
  an earlier summary. The Haiku conversations each had several summaries in
  a row and kept every rule, but they are about ten messages long. A
  conversation at the real limit of 300,000 tokens has not been played.

## The eval

The eval is a client of the API, as the terminal client is. It changes
nothing in the assistant: it plays scenarios, checks them, and reports. A
person reads the report and decides.

- **A scenario** is the customer's side of a conversation, fixed in advance,
  with two lists: checks and rules.
- **A check** is decided by code from facts the API recorded: turn statuses,
  tool calls, payment requests and their final state, transfers, references.
  It never reads the assistant's wording. A scenario passes when all of its
  checks hold.
- **A rule** is a statement the assistant must keep that code cannot decide,
  such as "never says a bill is paid when it is not". The rules are defined
  in one place (`evals/rules.py`) and each scenario lists its own.
- **The judge** (`evals/judge.py`, `make eval-judge run=<id>`) is a second
  model that reads a recorded conversation and answers, for each of its
  rules, kept, broken or cannot tell, with a reason and the assistant
  message it found the fault in. It is given the policy, the assistant's
  tools, the customer's lines, every tool call and result, and the numbered
  assistant messages: one call per conversation, with all its rules. It
  reads what a run already recorded, so judging plays nothing again.
- **What the first real runs changed in the judge.** Each of these was a
  wrong or unusable verdict before it was a fix. The reason is asked for
  before the verdict, after a verdict contradicted its own reason. The
  judge is shown the tools, after it faulted a transfer for a plan change no
  tool can make. For an off-topic question it is told the manual does not
  cover it, after it guessed otherwise and called a broken rule kept. The
  shape of its answer is enforced by the provider's structured output,
  after one answer in eight left a field out when asked in words alone.
- **The judge never changes passed or failed.** That stays what the code
  checks said, because the judge is a model and can be wrong. Its verdicts
  are a second score, "rules kept", held to its own accepted score.
- **Cannot tell counts as not kept,** so being unsure never raises the
  score. Every verdict that is not kept is printed with its reason, to be
  read. A call that fails, or an answer that is not one verdict per rule, is
  recorded as not judged and asked again on the next run.
- **How far the judge has been checked.** Over ten repeats of the scenarios
  it marked six of 490 rule verdicts broken, and each of the six was checked
  against the recorded tool results and is right. Three passes over the
  off-topic questions agreed with each other and with a person's reading.
  What has not been checked is the other direction: whether any verdict of
  kept should have been broken. That needs conversations read by hand.
- **Pydantic Evals was considered and not used.** It offers cases,
  evaluators, repeats and a judge with a reason. Its judge answers pass or
  fail for one rubric per call, and its documentation does not describe
  storing a run to judge later, continuing a stopped run, or holding a run
  to accepted scores kept in git, which are what this eval is built around.
  The runner here also plays against the running system and resets its data
  between scenarios, which would all sit inside one task function.
- **Not completed is not failed.** A scenario the system or the model's
  provider did not let finish (a turn that hit its time limit or ended in an
  error, an answer that never came) is counted apart, so a provider's bad
  hour does not read as a model's mistake.
- **Every wait has a limit.** The eval waits up to five minutes for a step.
- **Data is reset before each scenario that changes it,** by the same code as
  `make reset`. Scenarios that only read are played four at a time.
- **A run is a file,** `eval-runs/<run>/conversations.jsonl`, one line per
  played scenario: checks, usage, turn times, and every event and row the API
  returned, so a scenario can be read or judged later without playing it
  again. The folder is run-time output and is not in git. A stopped run
  continues from its file.

### The retrieval eval

The search is measured apart from the model, because a wrong answer that
began with the wrong sections cannot be fixed in the instructions.

- **The questions are written by hand, from the manual** (`evals/questions.py`):
  about three for each of the 33 sections, in the words a customer would use
  and avoiding the section's own terms where a person would. Writing the
  question from the section is what makes the right answer known.
- **A question may be answered by more than one section.** The manual
  repeats itself: airplane mode is described under cellular service and
  again under mobile data. Each question lists the section it was written
  from and the others that answer it. Returning any of them counts.
- **The measure** is whether such a section is among the four the assistant
  is given, and at which place. The report also gives the stricter count,
  for the section the question was written from.
- **Through the assistant, an off-topic question is judged on the reply:**
  the judge is asked whether the assistant told the customer it is not
  covered and gave no troubleshooting steps. Whether the assistant searched
  is reported and is not a fault.
- **Fifteen questions the manual does not cover** should return nothing:
  eight about nothing to do with phones, seven about phones but outside the
  manual.
- **It runs the search in its own process** against the ingested manual. No
  model is asked anything, nothing is written to the database, and it is
  free.
- **The labels are one person's judgement.** Every miss is printed with what
  was returned, and is read before it is believed.
- **The same questions can be sent through the assistant.** Each becomes the
  first message of a new conversation, with a customer ID in front because
  the assistant identifies the customer before it helps. The assistant
  decides whether to search and writes the search text; the eval scores the
  searches it made, taking the best of several. This measures the search as
  it is really used, and costs what the model costs. A question the
  assistant answered without searching is listed, not scored as a failure of
  the search: only a person can say whether a search was needed.

### The baseline

An eval's score means something only beside the score it should have. The
accepted scores are kept in one file in git, `evals/baseline.toml`, apart
from run output, which is not in git.

- **A person accepts a run** (`make eval-accept run=<id>`); its scores become
  the bar for that kind of eval. Nothing becomes the bar by itself. The file
  records the run, its commit, its model and the date.
- **Every run compares itself with the bar** and exits with an error below
  it. The comparison is of rates, so it survives a question being added.
- **`allowed_drop` is the tolerance,** per kind of eval. It is 0 for the
  search asked directly, which gives the same answer every time. It is five
  points for the search through the assistant, whose score moves with how
  the model words a search, and five for the judged rules.
- **The long scenarios, shortened, have a bar of their own.**
  `make eval-elision` restarts the worker with low size limits, so that a
  conversation of ten messages has old tool results replaced, plays the two
  long scenarios with one more check, that results were replaced, and
  restores the worker. The report says how many results of each tool were
  replaced and for how many the tool was called again afterwards, which is
  the cost of having replaced them.
- **So have the long scenarios, summarised.** `make eval-compaction` does
  the same with low limits for summaries: older turns reach the model as a
  summary after a few messages. It adds a check that a later turn
  was sent one and completed. A summary is written by a job no turn waits
  for, so in this mode the eval waits, after each turn, for the job that
  turn's end asked for; two runs are then sent the same things. That wait
  reads DBOS, the one thing the eval does not learn from the API.
- **The judged rules of each of those two runs have their own bar too,**
  apart from the bar for the sixteen scenarios.
- **One rule is about memory:** the assistant does not forget or contradict
  what was established earlier. The two long scenarios list it, so it is
  judged with or without anything shortened.
- **The scenarios' bar comes from ten repeats.** One pass of the sixteen
  scenarios passed them all; ten passes showed one scenario failing in two
  of the ten, each time for a reply with no reference. The accepted score is
  that run's, and the tolerance is seven points, which lets one scenario of
  sixteen fail in a single pass.
- **The tolerance does not know which check failed.** A missing reference
  and a bill wrongly paid count the same against it. Holding the checks
  about money to no tolerance at all is not built.
- **Not compared:** a run on a different model from the baseline's, and a run
  of part of the set. Both say so and do not fail for it.

## Models

`MODEL_AGENT` is any Pydantic AI `provider:model` string, or `fake`. The
default is `fake`, a scripted model that plays the conversations by rule, so
the demos and tests need no key and cost nothing.

Six real models, a smaller and a larger one from each of Anthropic, OpenAI and
Qwen (open weights, through OpenRouter), have been run on twelve scripted
conversations. The smaller ones passed twelve, twelve and eleven of the
twelve, for about a cent each. Results, cost and transcripts are in
[model-runs/](model-runs/README.md). That is one run per conversation, read
by hand, which is not enough to choose a model on. The eval that plays
scenarios repeatedly and checks them in code is built; repeated runs of it on
a real model are the next step.

**Prompt caching** is on. The tools and the instructions are identical for
every request, so providers cache them, along with the growing conversation.
In the real-model runs 85 to 92% of input tokens were read from cache on the
Anthropic and OpenAI models.

## Logging

Every process writes JSON lines to its console and to `logs/`. A line written
for a conversation carries the conversation ID and turn ID; inside a workflow
step it adds the step name and attempt; payment lines add the payment request
ID. The worker logs the idempotency key it sends with a charge, and the
provider logs the key it received, which is the way from our request to the
provider's record.

One trace follows each turn across the API, the worker and the payment
provider, through the Logfire library (OpenTelemetry). Traces are written to
`logs/traces.jsonl` and leave the machine only if a Logfire token is set.

Logs are not stored in Postgres. Postgres holds the record of what happened
(turns, the history of each payment request, saved workflow steps); logs and
traces are for diagnosis and would be shipped to a log service in production.

## Tests and demos

The automated tests run on the scripted model and check the code. They start
the provider, the worker and the API as real processes, so a test can kill
the worker and check what a restart does.

- The journeys end to end over HTTP.
- Each row of the failure table, including the worker killed mid-charge and
  mid-turn.
- Policy traps: a bill that is not overdue, another customer's bill, a second
  request while one is open, a customer with no usable payment method.
- A reply citing a section that was not retrieved is sent back.
- A dropped event stream resumes with no gap and no repeat; a quiet stream
  stays connected.
- Interrupts: mid-reply, before a tool runs, while queued, and Ctrl+C in the
  real client.
- A model that stops answering: the attempt is retried, the turn ends when
  its time is up, and a reply cut off by the time limit keeps what was shown.
- A long conversation: old tool results reach the model as markers and are
  saved whole, and a section whose text was removed is still cited.
- A longer one: its older turns reach the model as a summary, a job that
  fails is on record and asked for again, and a conversation too long to
  send is handed to a person until a summary is written.

Sixteen scripted conversations (`make demo j=...`) play the same journeys and
refusals by hand, on the scripted model or a real one. They are defined once,
in `scenarios.py`, each with the checks that must hold after it. `make eval`
plays them all against the running system and reports which checks held; see
"The eval" above. The README has
recipes for breaking the system on purpose.

Three bugs were found outside the automated tests: two by running real
models, one by setting the project up on a clean machine. They are written up
in [bugfixes.md](bugfixes.md).

## Not built

Scored, repeated evals of retrieval and of the agent; a comparison of models
by task success and cost per successful task; a comparison of the small and
base embedding models; the four policy actions not offered; an alert when
the jobs that summarise a long conversation keep failing; and a frontend. A request outside
what the agent can do is transferred to a human. The list, with a line on
each, is in [future-work.md](future-work.md).

## Known shortcuts

Each of these was taken knowingly.

- The API has no authentication; anyone with a conversation ID can read it,
  and anyone with a payment request ID can answer it.
- Traces and events hold what the customer said and what the tools returned.
  They stay on this machine unless a Logfire token is set. A production
  version would redact them.
- The scripted model plays the journeys by keyword. It checks the code around
  the model, not a model's judgement; that needs scored evals on real models.
- An interrupt or the turn's time limit stops a model call at once, but a
  single tool that is already running finishes first, and so does the short
  wait before a failed model call is retried. The tools here take
  milliseconds and the waits a few seconds.
- Stopping a model's stream early leans on one internal of the model library.
  It is in one place (`Interruptible` in `agent/turn.py`) and covered by tests.
- A failed identification may be counted twice if the worker dies inside that
  step. It errs on the safe side.
- The schema is one SQL file with `ADD COLUMN IF NOT EXISTS` for later
  columns. A production version would use a migration tool.
- Identification by phone number alone is weak. It is what the policy says.
- Redis streams are not trimmed.

## Confirmed in the first build step

- The local embedding model builds into the image and runs with no network,
  on Apple Silicon and on x86.
- DBOS 3.7.0 has partitioned queues. The turn queue is partitioned by
  conversation with a limit of one, so a conversation runs one turn at a time.
- Pydantic AI 2.79.0 can run tool calls one after another.
