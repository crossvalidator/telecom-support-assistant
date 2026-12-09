# v1 build plan and code design

Status: agreed. Milestones 0 to 5 are built. The design it builds is
[design-v1.md](design-v1.md).

## Approach

- Pinned stack: Python 3.12, FastAPI, DBOS 3.7.0, Pydantic AI 2.79.0, Redis
  Streams, Postgres with pgvector, a local embedding model, Logfire
  (OpenTelemetry), uv, pytest.
- Six milestones. Each ends with passing tests, a short report of what was
  built and which rows or log lines show it, and a stop for review.
- Target size: about 2,500 lines of source.

## Layout

```
Dockerfile               also downloads the embedding model into the image
docker-compose.yml  Makefile  pyproject.toml  README.md  CLAUDE.md
data/                    db.toml, main_policy.md, tech_support_manual.md, unchanged
                         docs.toml: which documents to ingest, with title and source URL
docs/                    design-v1.md, plan-v1.md, policy-edits.md
sql/schema.sql           every table; safe to run again
src/telco/
  config.py              settings from the environment
  ids.py                 uuid5 helpers
  runtime.py             DBOS config, readable serializer
  events.py              publish and read a conversation's stream
  jobs.py                the jobs that cross between processes, each defined once
  conversations.py       conversation, turn, message and handoff rows
  clock.py               scenario_now() for business rules
  db.py                  one connection pool; small query helpers
  seed.py                import db.toml into the telecom tables
  telecom.py             read customers, lines, plans, bills; the few bill status writes
  observability/
    logs.py              JSON log lines with conversation, turn and step IDs bound
    tracing.py           one trace per turn, through Logfire
  knowledge/
    chunking.py          split a markdown document by its headings
    embedding.py         the only code that makes embeddings: embed_texts(), embed_query()
    ingest.py            manifest -> chunks -> embeddings -> Postgres
    retrieval.py         full-text + dense search, merge, fallback
  payments/
    states.py            the state machine: allowed moves, one function to move
    provider.py          HTTP client for the payment provider
    workflows.py         request_payment, settle_payment, sweep_payment_requests
  agent/
    instructions.md      the policy word for word, with the edits in docs/policy-edits.md
    instructions.py      load them, fill in time and identity
    statements.py        messages code writes itself, and the automated-message marker
    tools.py             the nine tools, each one saved step
    citations.py         check cited sections against retrieved ones
    turn.py              agent_turn workflow: load history, run, save
    fake_model.py        scripted model for the three journeys
  control.py             the API's only way to enqueue a job or record a decision
  api/app.py, schemas.py HTTP and SSE
  worker.py              the only process that runs workflows
  provider_mock/         the fake payment provider: app.py, faults.py, db.py
  cli.py                 chat, demo, show, fault
logs/                    written at run time, not committed
tests/                   unit, provider, payments, knowledge, agent, api, failure
```

## Tables

One Postgres server, two databases: `platform` (DBOS's tables and ours) and
`provider` (the mock's own, so it stays a separate service).

| Table | Holds |
|---|---|
| `telecom.customers`, `payment_methods`, `lines`, `plans`, `devices`, `bills`, `bill_items` | The seed data, one table per kind |
| `support.conversations` | ID, customer ID (null until identified), failed identification count |
| `support.turns` | ID (also the workflow ID), conversation, origin, client idempotency key, status, timestamps |
| `support.messages` | The model's message history per turn, as JSON |
| `support.payment_requests` | ID, customer, bill, amount, status, method, expiry, provider reference |
| `support.payment_request_events` | Append-only history of each request's state changes |
| `support.handoffs` | Transfers to a human |
| `support.documents` | Document ID, title, source URL, content hash |
| `support.doc_chunks` | Chunk ID, document, heading path, anchor, line range, text, text hash, full-text index, embedding, embedding model name |

Unique indexes carry two rules: one open payment request per customer, and
one turn per (conversation, idempotency key).

## Design choices in the code

**A turn is one workflow.** Each customer message is its own short workflow:
load the conversation's saved messages (a step), run the agent, save the new
messages (a step). A conversation can then last days without anything
running.

**One turn at a time per conversation.** The queue for turns is partitioned
by conversation ID with a limit of one per partition. DBOS then starts a
conversation's next turn only when its current one has finished.

**Tools run one at a time, as plain steps.** DBOS replays a workflow by step
number, so tools that run in parallel inside one workflow could be matched to
the wrong saved result after a crash. The agent runs one tool call at a time,
which removes the problem and is also the policy's own rule. Each tool is one
step in the turn's workflow, and `send_payment_request` starts the request
workflow as a direct child.

**Streaming.** The model-call step publishes text deltas to the Redis stream.
A retried step first publishes `step_reset`, so the CLI discards the failed
attempt's text.

**Chunking follows the document's structure.** A chunk is one heading and
the text under it, up to the next heading of any level. The manual gives 34
chunks, most under 150 words.

- Each chunk keeps its heading path, for example *Mobile Data ›
  Troubleshooting Mobile Data Problems › Airplane Mode*. The path is put in
  front of the text for both indexes, because the manual has two sections
  called "Airplane Mode" and the path is what tells them apart.
- A heading with no text of its own makes no chunk.
- A chunk over 350 words is split at list item or paragraph boundaries, each
  part keeping the heading path. Only the list of diagnostic actions is that
  long.
- No overlap between chunks: sections are self-contained, and the heading
  path carries the context that overlap would.

**Ingestion is a command, not a service.** `python -m telco.knowledge.ingest`
runs as a one-shot Compose service before the worker starts.

1. Read `data/docs.toml`. Each entry names a file, a title and the URL the
   document can be read at. v1 lists the manual only; the policy is the
   agent's instructions, not customer-facing knowledge.
2. Chunk each document.
3. Give each chunk a stable ID from the document and its anchor, and a hash
   of its text.
4. Embed only chunks that are new or whose hash or embedding model changed.
   Delete chunks that no longer exist.
5. Write all of a document's changes in one transaction.

Running it again changes nothing, so a restart is safe. Adding a document is
one manifest entry and a re-run. A production version would run the same
steps as a queued job when a document is uploaded.

**Embeddings.** `BAAI/bge-small-en-v1.5` (384 numbers per text), run on the
CPU through the `fastembed` library. The model file is downloaded while the
image is built, so nothing is fetched at run time and no key is needed. The
worker loads it once and embeds each search query in a thread pool, so the
event loop is never blocked. The model's name is stored with every chunk.

**Search merges two rankings.**

1. Full-text: Postgres full-text search over heading path (weighted higher)
   and text. The query's words are joined with OR, because a customer's
   sentence rarely has every word in one section. Top 10.
2. Dense: cosine distance between the query's embedding and each chunk's, in
   pgvector. Top 10. With 34 chunks this is an exact scan; an index is a
   later, one-line change.
3. Merge by reciprocal rank fusion: a chunk's score is the sum, over the
   rankings it appears in, of 1 / (60 + its rank). It uses positions, not
   scores, so the two kinds of score never need to be put on one scale and
   there is nothing to tune.
4. Return the top 4 to the model: chunk ID, heading path, text.

If embedding the query fails, step 2 is skipped and the result says so. If no
section shares a word with the query and none is close in meaning, the result
is empty and the agent says the manual does not cover it. That floor is
coarse: a question that is off the subject but shares a common word still gets
results, and judging whether they answer the question is left to the agent.
A reranker would go between steps 3 and 4; it is not in v1.

**References are inline links to the section.** A reference points at one
section of the manual, at the URL recorded for that document in the manifest
plus the section's anchor, for example
`.../tech_support_manual.md#data-saver-mode`. Anchors follow GitHub's rule
for headings, including the `-1` suffix for a repeated heading. A test checks
all 36 against the anchors GitHub's own page shows for the file. The manifest
points at the public source file at a fixed commit, so the links work for
anyone and cannot change.

- The model never writes a URL. It writes a marker such as `[S12]` straight
  after the statement the section supports.
- Code replaces the marker with a link whose text is the section's heading,
  as the reply streams.
- An output check compares the markers with the chunks `search_manual`
  returned in this turn. A marker for a chunk not returned, or a reply with
  none after a search, sends the model back to try again (capped), using
  `step_reset` to clear the streamed text.
- The turn's final event also carries the references as data: chunk ID,
  document, heading path, line range, URL and text.
- The CLI renders the link as clickable text where the terminal supports it,
  and as heading plus URL where it does not.

**Logs and traces.** Every process writes JSON lines to its console and to a
file in `logs/`. Conversation, turn, step and payment request IDs are bound
once and added to every line automatically. Traces go through the Logfire
library, which is OpenTelemetry underneath: one trace per turn, across the
API, the worker and the payment provider, with a span per model call, tool
call and workflow step. Spans are written to `logs/traces.jsonl`, and are sent
to the Logfire cloud only if `LOGFIRE_TOKEN` is set. Logs are not stored in
Postgres: Postgres holds the record of what happened (turns, payment request
history, saved workflow steps); logs and traces are for diagnosis and would
be shipped to a log service in production.

**State changes go through one function.** `payments/states.py` holds the
table of allowed moves. `move(request_id, from, to, actor)` does the
conditional update, the bill status change that goes with it, and the history
row in one transaction. Nothing else writes a request's status.

**The telecom data is read directly from Postgres.** In production the
customer and billing systems would be services behind clients, like the
payment provider is here. `telecom.py` is the one module that would change.

**Schema** is one SQL file applied at start. No migration tool in v1.

**The fake model** answers by rule from what the conversation holds: the
customer's latest request and the tool results since. It plays the journeys
the same way every time, so the demos and tests are exact and free. A few
words make it misbehave on purpose (a model call that dies mid-sentence, a
tool called for ever, a reference to a section never retrieved) for the
failure tests.

## The CLI

Runs inside Compose and talks to the API over HTTP only.

- `make chat` (`make chat c=<conversation id>` to return to one): interactive.
  Streams the reply, shows tool calls dimmed, and shows a payment request as a
  prompt: pick a method, approve, decline or leave it for later. Reconnects
  with the last event ID.
- `make demo j=account | troubleshoot | payment | decline | payment-return`:
  plays a journey without typing, for repeatable examples. `make reset` first
  puts the bill back to Overdue.
- `make show what=conversation id=<id>` or `what=payment`: prints the rows
  that tell its story.
- `make fault f="charges.create fail_next=2"`: sets a fault on the mock
  provider; `make fault f=clear` removes it.

## Milestones

Payments come before the agent because they are the hardest part and need no
model to build or test.

| # | Builds | Proven by |
|---|---|---|
| 0 | Repo skeleton, Compose (Postgres with pgvector, Redis), image with the embedding model, schema, seed import, project `CLAUDE.md` | `make up` and `make test` from a clean clone; seed rows match `db.toml`; the image builds on this Mac and for x86 |
| 1 | Mock payment provider: charge and lookup by idempotency key, fault injection | Tests: same key twice gives one charge; each fault behaves as named |
| 2 | Payment workflows, state machine, expiry sweep, decision endpoint | Every row of the design note's failure and idempotency tables as a test, including killing the worker mid-charge. No model involved |
| 3 | Knowledge: chunking, ingestion, embeddings, full-text, dense, merge, fallback | Tests: the manual gives the expected chunks and anchors; a second ingestion embeds nothing; known questions return the expected section; dense switched off still answers |
| 4 | Conversations API, turn workflow, tools, identification, SSE, limits, citation check, fake model, CLI | The three journeys end to end on the fake model; SSE resume; a worker kill mid-turn |
| 5 | Instructions: the policy word for word with listed edits; tool names from the policy; messages written by code | A test fails if a policy line outside the listed edits is missing |
| 6 | Demo commands, logging pass, README with setup and a failure walkthrough, design note brought up to date | A clean clone on a second machine or fresh directory runs every README command |

## Tests

| Folder | Checks |
|---|---|
| `unit` | IDs, clock, state table, citation parsing, section splitting |
| `provider` | Idempotency and faults of the mock |
| `payments` | Workflows and state machine against the real Postgres |
| `knowledge` | Chunking, anchors, repeat ingestion, search results and fallback |
| `agent` | Tools, identification, scoping to the customer, citation check |
| `api` | Endpoints, idempotent posts, SSE resume |
| `failure` | Worker killed mid-charge and mid-turn |

## Working rules

- These documents describe this project only and are written to be read by a
  reviewer.
- Explain, agree, then build. Stop after each milestone.
- The fake model everywhere by default. A paid model call needs an estimate
  and approval first.
- Commit each finished milestone, then stop and ask before the next.

## For the closing document

A document written at the end lists the improvements still open. Noted so far:

- A migration tool, and SQLAlchemy for typed models, in place of the single
  schema file and plain SQL.
- Retrieval quality: a reranker over the merged top results, the parent
  section's introduction alongside a matching sub-section, and the base
  embedding model against the small one. Each is tried against the retrieval
  eval, not by feel.
- Prompt caching: the system prompt should be identical for every request.
  Today the line saying who the customer is sits at the very end of it, so
  everything before it can be cached, but it still precedes the conversation.
  The better place is a message appended after the latest turn (a system-role
  message where the model supports one). The time line is filled from a fixed
  setting and never changes; with a real clock it would move the same way.
