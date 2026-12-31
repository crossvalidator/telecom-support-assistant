# Compaction: design and implementation

Status: agreed in discussion, not built. Points still open are listed at the
end.

## What it is

[Elision](elision-design.md) sends old tool results to the model as short
markers. It cannot shorten anything else. The customer's messages, the
assistant's replies and the markers themselves keep adding up, by an estimated
210 tokens per customer message, so a conversation that goes on long enough
grows past any limit.

Compaction replaces the older turns, in what is sent to the model, with one
summary. The most recent turns are sent whole. The saved conversation in
Postgres is never changed.

It is written by hand, not taken from one provider's API, because the
assistant runs on any model.

With the default limit it first runs at about customer message 1,350 of the
worked example used for elision. In normal use it is a safety net.

## Decisions

### When it is decided

- **At the end of a turn, by code,** after the reply is saved and the customer
  has been told the turn ended. The customer never waits for it.
- **The measure is the provider's own token count** of the turn that just
  ended: the input and output tokens of its last model call.
- **Compaction has its own limit: 300,000 tokens,** separate from elision's
  90,000. Like elision's, it is a map from model name to numbers with one
  default entry, and every model uses the default for now.
- **Elision and compaction do not ask each other anything.** Start of a turn:
  the elision rule. End of a turn: the compaction rule.

### How it runs

- **As a job on its own queue.** The end of the turn only queues it. A summary
  of 300,000 tokens takes far longer than a turn should wait.
- **New turns do not wait for the job.** While it runs, a turn is sent the
  conversation as it was, large. Once it has finished, the next turn to start
  is sent the summary.
- **This is safe without locks** because the saved conversation is only ever
  added to and a summary covers a fixed part of it: every turn up to and
  including one named turn, called K below. Turns that arrive while the job
  runs come after K and are sent whole.

### What is summarised and what is kept

- **The 10 most recent turns are kept whole.** A setting. The number is a
  choice, not a measurement.
- **K is the last turn before those,** fixed when the job is queued and
  carried in the job.
- **The summariser reads the conversation as the model was sent it:** old tool
  results as their markers, and the previous summary if there is one.
- **A second compaction** summarises the previous summary together with the
  turns since it, into one new summary. The new one replaces the old.
- **Nothing is queued if there is nothing new to summarise:** when every turn
  up to K is already covered by the summary in use.

### The summary has a schema, and each agent supplies its own

The summary is not free text. Each agent supplies:

- **a schema:** a Pydantic class whose fields say what to extract, each with a
  description the model reads;
- **the summariser's instructions.**

The service that does everything else knows nothing about telecom. It asks the
model for an answer in the schema, checks the answer against it, saves it as
JSON, and sends it to the model as JSON. A new agent brings a new schema and
changes nothing in the service. This is the same split as elision's table of
rules.

No fact is written into the summary by code. The model is trusted to extract
what the schema asks for.

A wrong summary cannot reach the wrong account or move money: the tools take
the customer from the conversation's row, and payment state from the payment
tables, never from what the model was sent.

### This agent's schema

```json
{
  "customer": { "identified": true, "customer_id": "...", "name": "..." },
  "issues": [{ "what": "...", "status": "resolved | open", "outcome": "..." }],
  "established_facts": [{ "claim": "...", "turn": 14 }],
  "exact_identifiers": ["bill B-1042, $64.20", "line 555-0134"],
  "steps_tried": [{ "step": "...", "result": "..." }],
  "payment_requests": [{ "bill_id": "...", "amount": "...", "status": "..." }],
  "commitments": ["told the customer a refund takes 5 days"],
  "open_questions": ["..."],
  "current_state": "...",
  "next_action": "..."
}
```

`turn` is the number of the turn a fact came from, so it can be traced to the
saved conversation. `commitments` are things the assistant told the customer
and must not contradict later.

The fields can change. A saved summary records the version of the schema it
was written with and is always sent as it was saved, so a change affects
only summaries written after it.

### What the model is sent

In this order:

1. The instructions and tools, unchanged.
2. One message holding a fixed line and the summary's JSON:
   "This is a summary of the earlier part of this conversation, written to
   save space. The messages after it are the most recent ones, in full."
3. The turns after K, with elision's replacements put in.
4. The customer's new message.

The assistant's instructions do not change. The fixed line carries the
explanation.

The summary is sent as JSON, not turned into text. Text would need a formatter
written for each schema.

### One unfinished job per conversation

The job is queued with the conversation's ID as its DBOS deduplication ID.
DBOS refuses a second job with the same ID while the first is queued or
running. The end of a turn treats that refusal as "one is already on its way"
and does nothing.

### No job for a summary that has not been used yet

A job can finish while a turn is running. That turn began on the large
conversation, so at its end the size is still over the limit, and no job is
unfinished any more. Without a rule, a second job would be queued for a
summary that has never been sent.

The rule: **the end of a turn queues a job only if that turn was sent the
newest finished summary.** If a newer one exists, the size just measured is
out of date and nothing is queued.

### Which summary a turn was sent

Recorded on the turn's own row, in a new column, when the turn begins. Empty
means none.

It cannot be worked out afterwards. Elision's decisions are taken inside a
turn, so their order gives the answer. A summary becomes ready in the
background, at a moment unrelated to any turn.

The column is read in three places: the rule above, the size rule below, and
when showing what the model was sent at an earlier turn.

### Elision after a new summary

At the start of a turn, the conversation to be sent is built first: the
summary, then the turns after K. Elision then decides on that.

Elision's measure is the provider's count from the last model call. That call
was sent the same conversation, so the count is exact, on every turn but one:
the first turn sent a new summary. There the last call was sent something much
larger, and the count says nothing about what is about to be sent.

- **This turn is sent the same summary as the turn before it,** or neither
  has one: the provider's count is used, as today.
- **This turn is sent a new summary:** no size check is made on this turn.
  The conversation has just been shortened. Neither elision nor the hard
  limit is considered.

The turn's first model call reports the true size, and the next turn checks
against it.

### The hard limit

A third number in the same map: 900,000 tokens by default, a choice set under
the 1,000,000 window. A turn that starts at or over it does not call the
model. It records a handoff to a person and replies with the fixed transfer
message. Every later turn of that conversation ends the same way, until a
summary is written.

The turn ends as `stopped` with the reason `conversation_too_long`. The
customer's message is saved with a note of what happened.

Each such turn asks for a summary when it ends, as any turn over the first
limit does. No model answered, so it has no count of its own; the size that
stopped it is used. When a summary job finishes, the next turn is the first
on a new summary, no size check is made, and the conversation carries on.

Leaving out the oldest turns, so that the model could still answer, was
considered and not built. It would be a third way of shortening a
conversation, beside elision and summaries, for a case that needs summaries
to fail many times in a row. That is a fault for an engineer to find from
the failed jobs on record, and until then the customer reaches a person. It
is listed in [future-work.md](future-work.md).

The limit is not checked on the first turn sent a new summary, as elision is
not. A turn started by code, such as the one that reports a payment's
outcome, is handed off in the same way; the payment's own event still reaches
the customer.

It is reached only if compaction keeps failing for a very long time.

### The record

No new table. The two elision tables take it, with these changes.

`support.context_decisions`:

| Change | Why |
|---|---|
| New column `kind`: `elision` or `compaction`. Existing rows are `elision` | One turn can take an elision decision at its start and cause a compaction at its end |
| Unique on `(turn_id, kind)`, no longer on `turn_id` alone | The same |
| `outcome` also allows `compacted` and `failed` | |
| `tokens_freed` may be null, and is for a compaction | It is not estimated for a summary |
| New column `reason`, empty unless the outcome is `failed` | Why the job failed |

A compaction's decision row is written by the job when it ends, not when it
is queued. Its `turn_id` is the turn whose end queued it. Its `decision_id` is
derived from that turn's ID and is also the job's DBOS workflow ID, so the
record and the job are found by one ID. Its `settings` hold the limits, K, the
summarising model and the previous summary's ID.

`support.context_replacements`, one row per finished summary:

| Column | Value for a summary |
|---|---|
| `kind` | `compaction` |
| `target_turn_id` | K |
| `target_tool_call_id`, `tool` | Null. Both columns stop being required |
| `replaced_with` | The summary, as JSON |
| `rule_version` | The schema's version |
| `characters_before`, `characters_after` | The length of what was summarised and of the summary |

`support.turns` gets one column, `compaction_id`: the decision ID of the
summary the turn was sent.

The state of a job that has not ended (queued or running) is in DBOS's own
tables, under the same ID. There is no state column of ours.

### What happens when things fail

| What fails | What happens |
|---|---|
| The summarising model call fails or times out | The step is retried a set number of times with a growing pause, as the turn's model calls are. |
| The model's answer does not fit the schema | It is asked again, a set number of times. |
| The job still fails | It writes a decision row with the outcome `failed` and the reason, and logs an error. The conversation carries on uncompacted. |
| The next turn ends over the limit after a failure | A new job is queued. There is no count and no cap: repeated failures show up as repeated error lines, failed jobs and `failed` rows. |
| The worker dies while the job runs | DBOS carries the job on when a worker starts. After a set number of such restarts DBOS stops and marks it; that case writes no row of ours. |
| The job's result is saved twice | IDs are derived and the insert ignores a row that exists. |
| The end-of-turn check raises | Logged. The turn has already ended and its reply is saved. The next turn checks again. |
| A second job is queued while one is unfinished | DBOS refuses it. |
| A job finishes while a turn is running | That turn is unaffected. The rule above stops a needless second job. |
| The newest summary cannot be read when a turn begins | The step that begins a turn is tried up to five times. If the read still fails on the last, the turn begins with no summary and is sent the whole conversation. An error is logged and the turn's row says no summary was sent. |
| The step that begins a turn runs twice | The summary is chosen once, when the turn moves from queued to running, and saved on its row. A second run reads the row and uses the same summary. |
| The workflow is re-run after a crash | It reads the step's saved result: the same summary and the same messages as the first time. |
| The conversation stays over the limit although a summary is in use | The next job summarises further, if there are turns to add. Otherwise nothing is queued, and the hard limit is what ends it. |

A new job is queued only when a turn ends, so a failing conversation cannot
loop by itself. One failed attempt at 300,000 tokens costs about $0.15 on
Claude Haiku 5.5, if its higher price above 100,000 tokens applies to the
whole prompt.

### How failures are seen

| Where | What shows |
|---|---|
| The worker's log | An error line per failed job, with the conversation ID and the reason |
| The traces | A failed span per job |
| DBOS's job table | Each failed job, countable with one query |
| The conversation's record | A `failed` decision row, shown by `make show what=conversation` |

This project has no alerting. An alert on the count of failed compaction jobs
is noted in `docs/future-work.md`.

### Settings

| Setting | Default | Source |
|---|---|---|
| `compaction_limits` | `{"default": {...}}` | A map from model name to the two numbers below. A model with no entry uses `default` |
| &nbsp;&nbsp;`trigger_tokens` | 300,000 | Chosen |
| &nbsp;&nbsp;`handoff_tokens` | 900,000 | Chosen, under the 1,000,000 window |
| `compaction_keep_recent_turns` | 10 | Chosen |
| `compaction_model` | empty: the agent's model | |
| `compaction_max_summary_tokens` | 8,000 | Chosen. A summary with no limit defeats its purpose. On a model that reasons before it answers, the reasoning counts |
| `compaction_timeout_seconds` | 120 | Chosen. One attempt at the summarising call |
| `compaction_answer_retries` | 2 | Chosen. Times the model is asked again because its answer did not fit the schema |
| `compactions_concurrency` | 5 | Chosen. Summaries running at once, across all conversations |
| `compaction_max_recovery_attempts` | 5 | Chosen. Times DBOS carries a job on after its worker died |

The retry numbers are the ones every other model call uses
(`step_max_attempts` and the two beside it).

## Implementation

### What crosses a boundary

One new job, defined in `jobs.py` like the others:

```python
def compact_conversation(*, conversation_id, turn_id, through_turn_id, previous_compaction_id,
                         tokens_at_trigger, summary, settings) -> dict:
    """Summarise a conversation up to and including ``through_turn_id``."""
```

`turn_id` is the turn whose end queued it; the job's ID and its decision's ID
are derived from it. `through_turn_id` is K, `summary` is the name the
agent's schema is registered under, and `settings` are the limits that led to
the job. It is plain data with a version.

The job and the turns share nothing in memory. They meet in Postgres: the job
writes a row, a later turn reads it.

### New files

| File | What it holds |
|---|---|
| `src/telco/context/compaction.py` | The service. No telecom, no database, no model. |
| `src/telco/context/summaries.py` | Reads and writes the summary rows. |
| `src/telco/context/compacting.py` | The DBOS workflow that runs the job. |
| `src/telco/agent/summary.py` | This agent's schema and summariser instructions. |
| `tests/context/test_compaction.py`, `test_summaries.py`, `test_compacted_turns.py` | |

### The service: `context/compaction.py`

```python
@dataclass(frozen=True)
class Summary:
    version: int
    schema: type[BaseModel]
    instructions: str

@dataclass(frozen=True)
class Limits:
    trigger_tokens: int
    handoff_tokens: int

class Compaction:
    def __init__(self, *, limits: Limits, keep_recent_turns: int): ...

    def plan(self, turns, current, size) -> dict | None:
        """What to queue at the end of a turn: K and the size. None if nothing should be queued."""

    @staticmethod
    def view(turns, compaction) -> tuple[dict | None, list[dict]]:
        """The summary message and the turns after K. With no summary: nothing, and every turn."""

    @staticmethod
    def transcript(turns, replacements, previous) -> str:
        """What the summariser reads: the previous summary and the turns up to K, as text."""
```

All three are plain code over data, like the elision service.

`plan` returns `None` when the size is under the limit, when fewer turns
exist than are kept, or when K is not after the turn the current summary
already covers.

`transcript` writes the turns out as one text: who said what, each tool call
with its arguments, each tool result or its marker. The summariser is sent
this text in one message, not the original messages. Original messages hold
tool calls, and some providers refuse those when the tools are not also sent.

### The workflow: `context/compacting.py`

```python
SUMMARIES: dict[str, Registered] = {}     # filled when an agent's module is loaded

@DBOS.workflow(name="compact_conversation", max_recovery_attempts=...)
async def compact_conversation(job): ...
```

Steps, in order:

1. `write_summary`: reads the saved turns up to K, the elision replacements
   and the previous summary, builds the transcript, and makes the model call
   that must answer in the schema. Reading and asking are one step, so the
   transcript, which can be very long, is not saved as a step's result.
   Retried as described above, and limited by `compaction_timeout_seconds`
   per attempt and `compaction_max_summary_tokens`.
2. `save_summary`: the decision row and the summary row in one transaction.
3. On any failure of 1 or 2: `record_compaction_failure` writes the `failed`
   row. When the step ran out of attempts, the reason also says what the last
   attempt met.

An agent registers its schema together with the model that writes it. The
model is set up then, so a provider with no key stops the worker at its
start, not at its first long conversation.

`SUMMARIES` is filled by code when the process starts, as workflows are
registered. No request writes to it.

### This agent: `agent/summary.py`

The schema above as a Pydantic class, the summariser's instructions, and one
line registering both under the agent's name. A test checks the name the turn
code queues with is registered.

### Changes to existing code

| Where | Change |
|---|---|
| `sql/schema.sql` | The changes to the three tables above. |
| `jobs.py` | The new job. |
| `runtime.py`, `worker.py` | A `compactions` queue, not partitioned (DBOS does not allow a deduplication ID on a partitioned queue), with `compactions_concurrency`. The worker loads the workflow and listens on the queue. |
| `config.py` | The settings. |
| `conversations.begin_turn()` | Takes the summary's ID and saves it in the update that moves the turn from queued to running. |
| `conversations.history()` | Also returns each turn's `compaction_id`. |
| `agent/turn.py`, `begin_turn` step | Reads the newest finished summary, begins the turn with it, reads the turn's row back and uses the summary named there. Builds the kept turns. If the turn before was sent the same summary, takes the size from the provider's count, checks the hard limit and runs elision on the kept turns; if this summary is new, does neither. Returns the summary with the history and the replacements. |
| `agent/turn.py`, `_run` | Sends the summary message, then the kept turns. References are still checked against the whole saved conversation. |
| `agent/turn.py`, new step `consider_compaction` | Runs after `finish_turn`. Applies the two rules and returns the job to queue, or why none is wanted. It uses the provider's count only if it comes from the turn that just ended: a turn that made no model call measured nothing. The exception is a turn handed off as too long, which passes the size that stopped it. |
| `agent/turn.py`, `ask_for_summary` | Calls that step, then queues the job from the workflow itself, not from a step. DBOS then saves the outcome of queueing, a refusal included, so a workflow that is run again does not queue a second time. A refusal is treated as nothing to do. All of it is inside a `try`. |
| `agent/turn.py`, hard limit | `begin_turn` returns `too_long`; the workflow records the handoff with the existing step and ends the turn with the transfer message. `cli.py` shows that message and a note instead of "please try again". |
| `context/elision.py` | A new `measured()` returns the count and which turn it came from, so the caller can compare summaries. `tokens()` is the count alone, as before. |
| `context/replacements.py` | Reads only rows of kind `elision`. Decisions are listed with their kind. One function writes a decision of either kind; it locks the conversation's row first, because a turn's start and a job's end can now save at the same moment and decisions are numbered in order. |
| `agent/fake_model.py` | A scripted summariser that answers in the schema, and fails, breaks or is slow when the text holds a test word. `recount` also reports the summary it was sent and how many customer messages came after it. The scripted model reads who the customer is from a summary, as a real model would, and the scripted summariser carries that over from an earlier summary. |
| `control.py`, `cli.py` | The conversation view shows compaction decisions, their summaries, and the state of a job that has not ended, read from DBOS by its ID. |
| `seed.py` | Nothing: the tables are already in the reset. |

### Tests

Service, with no database:

- under the limit, too few turns, and nothing new to summarise: no plan;
- over the limit: K is the turn before the kept ones;
- `view` with no summary returns every turn; with one, the summary message and only the turns after K;
- the transcript shows a replaced result as its marker and starts with the previous summary.

Tables:

- saving the same summary twice leaves one copy;
- an elision decision and a compaction decision for the same turn are both saved;
- the newest finished summary is the one returned.

Through the worker, on the scripted model, with low limits for the test only:

- a long conversation: a job runs, a later turn is sent the summary and the recent turns, and the saved messages are whole;
- a turn that starts while the job is unfinished is sent the whole conversation, and its end queues no second job;
- a job that finishes during a turn: that turn's end queues nothing;
- the failure case: the summariser fails, a `failed` row is written, the turns carry on, and the next turn's end queues a new job;
- the first turn on a new summary takes no elision decision, and the next decides on the provider's count;
- a second compaction's summariser is sent the first summary;
- a reply citing a section from a summarised turn is accepted and gets its link;
- a workflow re-run after `begin_turn` sends the same messages;
- over the hard limit: no model call, a handoff, the transfer message.

### The eval

`make eval-compaction` runs the two long scenarios with low limits on the
worker, as `make eval-elision` does. In this mode the runner waits, after each
turn, for that turn's job to end, so the next turn is sent the summary and a
run can be repeated.

- A code check: a later turn was sent a summary and completed.
- A judge rule: the assistant does not contradict or forget what was
  established earlier in the conversation. The two long scenarios list it,
  so it is judged in every run of them, with or without a summary.
- Its own baseline, as the shortened scenarios have, and one more for its
  judged rules. The shortened scenarios' judged rules get one as well; they
  had none.

The wait reads DBOS: the turn's workflow, then the job under the ID derived
from the turn. A job is queued after the turn's end is published, so nothing
the API says can tell the eval that one is coming.

A run on Claude Haiku 5.5 with the judge is paid and needs a cost estimate
and approval first.

### Order of work

1. The service, this agent's schema, and their tests. Nothing calls them.
2. The table changes, `summaries.py`, the job's definition and the workflow,
   tested by queuing a job directly.
3. The turn: the start (summary, size, elision on the kept turns) and the end
   (`consider_compaction`).
4. The hard limit.
5. The view, `make eval-compaction`, the baseline, and this document folded
   into `docs/detailed-design.md`.

## Open points

- **Whether a model keeps working well from a summary** was checked on
  Claude Haiku 5.5 with low limits: ten conversations, forty-five summaries,
  every check passed and the judge found every rule kept, including not
  asking again for what the customer already gave.
- **A summary of a summary** loses detail each time. Not measured, and a
  conversation at the real limit of 300,000 tokens has not been played.

## Considered and not chosen

- **Deciding and summarising inside the turn.** The customer would wait for a
  summary of 300,000 tokens.
- **Facts written into the summary by code.** It ties the service to one
  agent.
- **A table of jobs with a state column.** DBOS already records each job's
  state.
- **A cap on failed jobs per conversation.** It would hide the failures.
- **Asking for the summary by adding a message to the real conversation,**
  which could reuse the provider's cache. The answer in a schema
  changes the tools sent, which loses that cache, and it rules out a
  different summarising model.
- **A provider's built-in compaction.** The assistant runs on any model.
