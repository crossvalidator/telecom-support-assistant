# Future work

What is not built. The limitations these come from are listed in
[DESIGN.md](../DESIGN.md).

## Evaluation

- **Repeated runs of a real model.** The eval plays sixteen scenarios and
  checks each in code. One pass says little about how often a scenario
  fails; ten of each would.
- **Checking the judge's "kept".** Every verdict of broken so far has been
  checked and is right. Whether a verdict of kept ever should have been
  broken is not known: that needs conversations read by hand.
- **No tolerance for the checks about money.** The allowed drop is one
  figure for all of a scenario's checks.
- **Cost per successful conversation** as the measure for choosing a model,
  not price per token.
- **The searches the assistant really makes.** The retrieval eval asks
  questions written by hand in a customer's words. The assistant writes its
  own search text, which is shorter and nearer the manual's terms. The
  searches recorded in eval runs, labelled, would measure that.

## Long conversations

- **An alert on failed summary jobs.** Each failure is a row on record and
  a line in the log, and the next turn to end asks again. Nothing tells a
  person that they are failing.
- **Leaving out the oldest turns when no summary can be written.** A
  conversation that reaches the hard limit is handed to a person, and each
  such turn asks for a summary again. Sending only the newest turns would
  let the assistant keep answering. It was left out because it is a third
  way of shortening a conversation, for a case that needs summaries to fail
  many times in a row. It would have to cut once and keep that cut, so that
  the provider's cache is lost once and not on every turn. An agent with no
  person to hand to would need it.
- **The number of recent results kept, measured.** It is three, borrowed
  from Anthropic's default. `make eval-elision` counts how often a replaced
  result's tool is called again; running it with other values would say
  what the number should be.
- **Size limits for other models.** Every model uses 90,000 tokens, which is
  right for Claude Haiku 5.5. The OpenAI models' price is reported to rise
  above 272,000; an entry in the limits map can say so once that is
  confirmed on OpenAI's own pricing page.
- **A conversation that is really that long.** Elision has been run on a
  real model only with low limits. How a model copes with 90,000 tokens of
  conversation is not measured.
- **The current time as a message, not in the instructions.** It is a fixed
  setting today. With a real clock it would change the instructions on every
  request and defeat prompt caching.

## Retrieval

- **A way to return nothing for an off-topic question.** A query that
  shares any word with the manual gets four sections back, however weak the
  match. The reranker's score does not separate these from real questions
  (see the detailed design), so this needs something else: a model trained
  to say "not answered here", or leaving it to the assistant, which today
  mostly does not search for such questions. `make eval-retrieval` counts it.
- **The two lists of device actions** are returned less often since the
  reranker, but still for some questions they do not answer. Splitting them
  into one entry per action is the thing to try, with a rule that a question
  about the whole list still gets the whole list.
- **The reranker under load.** Its time was measured one search at a time.
  With many turns searching at once it shares the worker's processors; a
  limit on reranks running together, or a separate process, may be needed.
- **The parent section's introduction** returned alongside a matching
  sub-section.
- **The larger embedding model** compared against the small one.
- **A vector index (HNSW)** once the corpus outgrows a full scan. Today the
  embedding search compares the query against all 34 sections, which is
  instant. With many more documents that would become slow.

## Engineering

- **A migration tool** for the schema, and typed models (SQLAlchemy) in place
  of one SQL file and plain queries.
- **Redaction** of customer text in traces and events.
- **Trimming** of the Redis streams.
- **Load testing.** The design allows more API and worker processes; that
  has not been measured. Nor has the size of the connection pool: ten per
  process is a starting point, not a measured figure.
- **One connection per piece of work.** Opening a payment request holds a
  connection for its transaction and, inside it, reads the customer's payment
  methods on a second one. If every connection in the pool were held by such
  a call at once, each would wait for the others until the pool's time limit.
  It needs many requests opened in the same moment, but the read should use
  the connection the transaction already holds.
- **Fewer reads of Postgres per model call.** A running turn reads its row
  twice per model call: before the call, for the time limit and a request to
  stop, and when the answer is complete, so that a tool is not started after
  a stop whose signal was lost. Each is one lookup by primary key. That is
  nothing at this size, but with very many turns at once every operation per
  model call counts. The second read could go if the stop signal were sent on
  a channel that keeps its messages, such as a Redis Stream each worker reads
  from where it left off.
- **Interrupting a running tool.** An interrupt, or the turn's time limit,
  stops a model call at once, but a tool that has started finishes first.
- **Time limits measured, not chosen.** One attempt at a model call has 60
  seconds and a turn 120. With a provider that is down, a customer waits the
  full two minutes. The right figures need the real call times an eval would
  record.

## Capabilities

- **The four policy actions not offered:** lifting a suspension, refuelling
  data, changing a plan, enabling roaming. Each is a tool plus a workflow
  with its own checks, following the payment pattern.
- **A handoff a person can pick up.** A transfer is recorded today; nothing
  receives it.

## Identity

- **A login in place of the in-chat lookup.** The login fills the customer
  field on the conversation that the identify tool fills today. The tools do
  not change.
- **Authentication on the API.** Today anyone with a conversation ID can read
  it, and anyone with a payment request ID can answer it.

## Interface

- **A web frontend.** The API already streams events over SSE and resumes
  after a drop, which is what a browser client needs.
- **Markdown rendering in the terminal client.** Real models reply with
  tables and bold text, which it prints raw.
