# Telecom support assistant

An AI support assistant for a fictional telecom provider. A customer chats
with it in a terminal. It answers account questions, guides troubleshooting
from the support manual with source references, and takes an overdue bill
through a simulated payment.

| Read | For |
|---|---|
| This file | Setup and how to run it |
| [DESIGN.md](DESIGN.md) | The design note: architecture, single-agent choice, assumptions, tradeoffs, limitations |
| [EXAMPLES.md](EXAMPLES.md) | Repeatable examples of the main journeys and failure cases, and the tests |

## Built with

- [FastAPI](https://fastapi.tiangolo.com/): the API and the event stream.
- [Pydantic AI](https://ai.pydantic.dev/): the agent and its tools, on any model provider.
- [DBOS](https://docs.dbos.dev/): durable workflows and queues, stored in Postgres.
- [Postgres](https://www.postgresql.org/) with [pgvector](https://github.com/pgvector/pgvector): all data and the document embeddings.
- [Redis Streams](https://redis.io/docs/latest/develop/data-types/streams/): live events to the client.
- [Docker Compose](https://docs.docker.com/compose/): everything runs with one command.

## Setup

You need Docker, `make`, and an API key from Anthropic, OpenAI or OpenRouter.
Built and tested on macOS; it should run the same on Linux.

Each `make` command is a shortcut for a `docker compose` command; the
[Makefile](Makefile) lists them.

**1. Create your settings file.**

```
cp .env.example .env
```

**2. Choose a model.** Add one of these blocks to `.env` with your key. The
same blocks are in the file, commented out.

```
MODEL_AGENT=anthropic:claude-haiku-5-5
ANTHROPIC_API_KEY=
```

```
MODEL_AGENT=openai:gpt-6-luna
OPENAI_API_KEY=
```

```
MODEL_AGENT=openrouter:qwen/qwen4-35b-a3b
OPENROUTER_API_KEY=
```

Each of these is the smaller model from its provider. Running the twelve demos
that existed on 10 December cost about one cent in total on any one of them.

The larger models `anthropic:claude-sonnet-5-5`, `openai:gpt-6.2-sol` and
`openrouter:qwen/qwen3.8-2.4t-a95b` have also been run on every demo, at
roughly 10 to 60 cents for all twelve. The results are in
[docs/model-runs/](docs/model-runs/README.md).

**3. Start everything.**

```
make up
```

The first build takes a few minutes and makes an image of about 630 MB. It
includes two small models, so search needs no key: an embedding model,
[bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5)
(33 million parameters), and a reranker,
[ms-marco-MiniLM-L-6-v2](https://huggingface.co/Xenova/ms-marco-MiniLM-L-6-v2)
(80 MB).

## Run it

The three journeys:

```
make demo j=account        # "What plan am I on?" then "what bills do I have?"
make demo j=troubleshoot   # "My mobile data is not working", with references to the support manual
make demo j=payment        # customer C1002 pays overdue bill B1005
```

Or chat with the assistant yourself:

```
make chat
```

Try `I'm C1002 and I want to pay my overdue bill`. Customers C1001 to C1004
exist. Ctrl+C interrupts a reply and `/quit` leaves.

Everything else:

```
make test     # all 286 tests, about eight minutes
make eval     # play every scenario and check it; with a real model set, this costs money (see EXAMPLES.md)
make eval-retrieval    # ask the search 116 written questions and report what it found; free
make eval-elision      # play the two long scenarios with the conversation shortened after a few messages; costs money with a real model
make eval-compaction   # play them with their older turns sent to the model as a summary; costs money with a real model
make eval-judge run=<id>     # have a judge model read a run's conversations against the rules; costs money
make eval-accept run=<id>    # make a run's scores the bar later runs must meet (evals/baseline.toml)
make reset    # put the data back to its starting state (run between payment demos)
make down     # stop everything
```

The tests always use a scripted model, so they cost nothing and give the
same result every time. More demos, including the failure cases, are in
[EXAMPLES.md](EXAMPLES.md).

## Without a key

Skip steps 1 and 2. With no model set, the agent is the same scripted model
the tests use. It plays each demo by rule, at no cost, and every command
above works. It shows the system around the model, not a model's judgement.

## Further reading

Not needed to review the submission: the
[detailed design](docs/detailed-design.md), the
[edits to the supplied policy](docs/policy-edits.md), the
[real-model results](docs/model-runs/README.md), the
[bugs found and fixed](docs/bugfixes.md), and
[future work](docs/future-work.md). The supplied data, policy and manual are in
[data/](data/), unchanged.
