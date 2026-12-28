# Elision: design and implementation

Status: built. This is the note the design was agreed on, before it was
built. What was built, with the names and numbers as they are in the code, is
in [detailed-design.md](detailed-design.md) under "Long conversations".

## What it is

Every turn sends the model the whole conversation so far. In a long
conversation most of that is old tool results: measured on two long recorded
conversations, tool results were 75% and 78% of the characters. A search of
the manual returns 3,300 to 4,000 characters, a read of the customer's lines
2,300 to 3,700, and each stays in the conversation for good.

Elision replaces old tool results, in what is sent to the model, with a short
marker. The saved conversation in Postgres is never changed. The tool call and
its arguments stay, so the model still sees that it looked something up.

This is written by hand, not taken from one provider's API, because the
assistant runs on any model. The choices follow what Anthropic's own context
editing does: a trigger near a real limit, the most recent results kept, and
nothing replaced unless that frees enough to be worth breaking the prompt cache.

## Decisions

### When results are replaced

- **Checked once, at the start of each turn,** before the first model call. A
  turn makes at most 12 model calls, so one check per turn is enough.
- **The measure is the provider's own token count:** the input and output
  tokens of the conversation's last model call, read from the saved messages.
  Nothing is estimated to decide whether to start.
- **A decision is taken once the conversation reaches 90,000 tokens.** That is just under the point where
  Claude Haiku 5.5's price per token rises (100,000).
- **The two limits are a map from model name to numbers,** with one default
  entry. For now every model uses the default: 90,000 and 20,000. That is
  under every limit and price step of the six models this project has run,
  so it is never wrong, only earlier than needed on some. The OpenAI models'
  price rises above 272,000, and an entry for them can say so once that
  figure is confirmed on OpenAI's own pricing page.
- **Results are replaced only if that frees at least 20,000 tokens.** Replacing
  changes the start of the prompt, so the provider's cache is rebuilt once.
  That is not worth doing for a small gain.
- **A decision to replace removes everything it may remove.** There is no target size,
  because none can be promised: what is left is the customer's messages, the
  replies and the results that are kept.

### What is removed

- **Only tool results.**
- **Only results of tools that have a rule.** The rules are one table per
  agent, in one file. Each tool is listed with a rule or with "never". A test
  fails if a tool the agent has is not in the table. While running, a tool
  missing from the table is treated as "never".
- **A setting can switch a tool off** without a code change.
- **The three most recent results that could be removed are kept.**
- **Results under 250 characters are left alone.** The marker for an account
  read is about 125 characters, so a replacement always at least halves the
  result.
- **A result is replaced once.** Its marker never changes afterwards, so the
  prompt cache holds from one decision to the next.

### This agent's table

| Tool | Rule |
|---|---|
| `search_manual` | Keep each section's marker and heading; drop the text. "Search again if you need the text." |
| `get_customer`, `get_lines`, `get_bills`, `get_plans` | "Removed to save space and may be out of date. Call the tool again if you need it." |
| `identify_customer` | Never. It is 76 characters and says who the customer is. |
| `get_payment_request`, `send_payment_request` | Never. Small, and about money. |
| `transfer_to_human_agents` | Never. It ends the conversation. |

The assistant's instructions do not change. The marker carries the explanation.

### References

A reply may cite a section, such as `[S12]`, only if a search returned it, and
the link is built from that section's heading and address. `S12` is the
section's fixed place in the manual, so it means the same in every turn.

Today this check reads the messages sent to the model. With elision it reads
the saved, whole conversation. The model can cite a section whose text was
removed, and the link and the reference shown to the customer are still built
from the real result.

### The record

Two tables, both only ever added to.

`support.context_decisions`, one row per decision, including those that decided to
do nothing:

| Column | Meaning |
|---|---|
| `decision_id` | Derived from the turn's ID, so a retry writes the same row |
| `conversation_id`, `number` | Which decision of this conversation; unique together |
| `turn_id` | The turn whose start caused it |
| `tokens_at_trigger` | The provider's count that crossed the line |
| `outcome` | `elided`, `not_worthwhile` or `nothing_to_remove` |
| `tokens_freed` | Estimate |
| `settings` | The limits and settings in force, as JSON |
| `created_at` | |

`support.context_replacements`, one row per replaced result:

| Column | Meaning |
|---|---|
| `replacement_id` | Derived from the decision and the target |
| `decision_id` | The decision that made it |
| `kind` | `elision`. Compaction will add its own kind later |
| `target_turn_id`, `target_tool_call_id` | The result that is replaced |
| `tool` | Its tool's name |
| `replaced_with` | The exact marker the model is given, as JSON |
| `rule_version` | The version of the tool's rule that wrote it |
| `characters_before`, `characters_after` | |

The marker is saved, not rebuilt from the rule, so changing a rule later does
not change what an old conversation shows.

One function builds what the model sees: the saved messages with the saved
replacements put in. It is used:

- **before each turn's model calls;**
- **to show what the model saw at an earlier turn:** the messages before that
  turn, with the replacements of decisions up to and including that turn's;
- **by later decisions,** which add rows and never change old ones.

### Cost per turn

A turn already loads the whole conversation from Postgres. Elision adds one
query by conversation ID, which returns nothing for most conversations, and a
lookup in memory for each tool result. Not measured.

### Settings

| Setting | Default | Source |
|---|---|---|
| `elision_limits` | `{"default": {...}}` | A map from model name to the two numbers below. A model with no entry uses `default` |
| &nbsp;&nbsp;`trigger_tokens` | 90,000 | Under Haiku's price step |
| &nbsp;&nbsp;`min_freed_tokens` | 20,000 | Chosen |
| `elision_characters_per_token` | 2.1 | Measured, see below. One figure for every model |
| `elision_keep_recent_results` | 3 | Anthropic's default |
| `elision_min_result_characters` | 250 | Twice the account marker |
| `elision_tools` | every tool with a rule | |

The provider counts tokens for a whole model call, not for one result. So what
replacing would free is estimated from the results' length. Fitted to 488
recorded turns on Claude Haiku 5.5, a tool result is about 2.1 characters per
token and ordinary text about 3.1. Tool results are dense with addresses, IDs
and numbers. The figure is used only for the "at least 20,000" test and for
`tokens_freed`. The trigger never uses it, and the next model call reports
the conversation's real size.

It is one figure for every model, though models split text into tokens
differently. The estimate does not need to be closer than that: see the next
paragraph.

An exact count was considered and not used. It needs a different tokenizer
for each provider, and for Claude a network call. Replacing at 90,000 frees
around 60,000, far from the 20,000 line, so an estimate decides the same way.

### What happens when things fail

| What fails | What happens |
|---|---|
| The elision code raises an error | Logged. The turn runs with the replacements already saved and no new decision. The next turn tries again. |
| The worker dies while a decision is being saved | The decision and its replacements are written in one transaction. Either all of it is saved or none. |
| The step runs twice | IDs are derived and the insert ignores a row that exists. The step then reads the rows back, so both runs return the same replacements. |
| The workflow is re-run after a crash | It reads the step's saved result: the same messages and the same replacements as the first time. |
| Nothing is worth removing and the conversation is still above the trigger | Recorded as `not_worthwhile` or `nothing_to_remove`. The conversation carries on above the trigger. Compaction, when built, acts on this outcome. |
| The model needs a removed result | The marker says how to get it again. Account data is read fresh, which is also more correct than an old copy. |

A conversation runs one turn at a time, so two decisions are never taken at once.

## Implementation

### New files

| File | What it holds |
|---|---|
| `src/telco/context/elision.py` | The service. No telecom in it, no database in it. |
| `src/telco/context/replacements.py` | Reads and writes the two tables. |
| `src/telco/agent/elision_rules.py` | This agent's table. |
| `tests/context/test_elision.py`, `tests/context/test_replacements.py` | |

### The service: `context/elision.py`

```python
@dataclass(frozen=True)
class Rule:
    version: int
    marker: Callable[[str, Any], Any]   # (tool name, the result) -> what replaces it

NEVER = None

class Elision:
    def __init__(self, rules: dict[str, Rule | None], *, limits: Limits, characters_per_token,
                 keep_recent_results, min_result_characters, tools): ...

    def plan(self, turns, replacements, size) -> dict | None:
        """The decision this turn should record, or None if the conversation is under the trigger."""

    @staticmethod
    def view(turns, replacements) -> list[message]:
        """The messages the model is given: the saved ones with the replacements put in."""
```

Both functions are plain code over data: no database, no clock, no model. Given
the same input they return the same output, which is what makes the unit tests
simple and a re-run safe.

`Limits` holds the two numbers for the model in use. The turn code picks
them from the `elision_limits` map by the model's name, or takes `default`.

`turns` is the saved conversation as `[{turn_id, messages}]`. A result is
named by its turn and its tool call ID together, because a tool call ID is
only known to be unique within one turn.

`plan` does this in order:

1. Under the trigger: return `None`. Nothing is written.
2. List the results that may be removed: a tool with a rule, switched on, not
   already replaced, at least the smallest size.
3. Drop the most recent three from the list.
4. Nothing left: outcome `nothing_to_remove`.
5. Estimated saving under the minimum: outcome `not_worthwhile`, no replacements.
6. Otherwise outcome `elided`, with one replacement per result.

One ready-made marker lives in the service for any agent to use: "the result
was removed, call the tool again" (`call_again`). The search marker
is specific to this agent's search result and lives in the agent's table.

### The table: `agent/elision_rules.py`

```python
RULES: dict[str, Rule | None] = {
    "search_manual": Rule(version=1, marker=headings_only),
    "get_customer": Rule(version=1, marker=call_again),
    "get_lines": Rule(version=1, marker=call_again),
    "get_bills": Rule(version=1, marker=call_again),
    "get_plans": Rule(version=1, marker=call_again),
    "identify_customer": NEVER,
    "get_payment_request": NEVER,
    "send_payment_request": NEVER,
    "transfer_to_human_agents": NEVER,
}
```

`headings_only` returns the section markers and headings under the key
`sections`, not `results`, so no code mistakes a marker for a real search
result.

A test compares this table's keys with the tools the assistant is built with.

### Changes to existing code

| Where | Change |
|---|---|
| `sql/schema.sql` | The two tables, with an index on `context_decisions (conversation_id, number)`. |
| `config.py` | The five settings. |
| `conversations.history()` | Returns `[{turn_id, messages}]`, not one flat list. Its one caller is `begin_turn`. |
| `agent/turn.py`, `begin_turn` step | After loading the history: load the saved replacements, ask the service for a plan, save the decision if there is one, read the replacements back. The step returns `history` and `replacements`. The service call is inside a `try`; on an error the step returns the replacements already saved. |
| `agent/turn.py`, `_run` | Builds the view with `Elision.view` and passes it to the model as the history. Builds the sections of the whole saved history and keeps them on the turn's `Running` object. |
| `agent/turn.py`, `check_references`, `stream_events`, `_shown` | Take their sections from the whole saved history plus this turn's own messages, not from the messages sent to the model. |
| `agent/fake_model.py` | Reports an input-token count worked out from the length of what it was sent. Today it reports none, so no decision could ever be taken in a test. |
| `worker.py` | Nothing. The service is built once from the settings when `turn.py` is loaded. |

What is saved at the end of a turn does not change: only the turn's own new
messages, which are never elided in the turn that made them.

The log line for a decision carries the conversation and turn IDs, the outcome,
the token count and the number of results replaced.

### Tests

Service, with no database:

- under the trigger: no decision;
- over it with enough to remove: every listed result replaced except the last three;
- a tool marked "never", a tool missing from the table, a tool switched off,
  and a small result are all left alone;
- saving under the minimum: `not_worthwhile` and no replacements;
- a second decision leaves the first one's markers as they are;
- `view` with no replacements returns the messages unchanged;
- `view` with the replacements up to the first decision only, when two exist.

Tables:

- saving the same decision twice leaves one copy;
- rows cannot be changed or deleted by the code's own functions: there are none.

Through the worker, on the scripted model, with the trigger set low for the
test only:

- a long conversation: the model's next request has markers in place of the
  old results, and the saved messages are whole;
- a reply that cites a section whose text was removed is accepted and gets its link;
- the failure case: the service raises, the turn still completes, and no decision is saved;
- a workflow re-run after `begin_turn` sends the model the same messages.

The eval gets one long scenario run with a low trigger, with the rule that
what the assistant says agrees with what the tools returned.

### Order of work

1. The service and this agent's table, with their tests. Nothing calls it yet.
2. The two tables and `replacements.py`.
3. `begin_turn`, `_run` and the three places that read references.
4. The long-conversation tests, the eval scenario, and this document folded
   into `docs/detailed-design.md`.

### Confirmed before the build

- The saved input-token count of a model call includes tokens read from and
  written to the provider's cache. Checked on 160 recorded conversations.
- Characters per token, as above.

## Not part of this

- **Compaction:** replacing old turns with a summary. It will use the same
  two tables and the same `view` function, and it is what handles a
  conversation that stays above the trigger after elision.
- **A hard limit** that ends a conversation in a handoff.
- **Removing anything but tool results.**
