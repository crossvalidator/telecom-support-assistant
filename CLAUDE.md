# Telecom support assistant

An AI support assistant for a fictional telecom provider. The short design
note is [DESIGN.md](DESIGN.md) and the full design is
[docs/detailed-design.md](docs/detailed-design.md). Read both before changing
code.

## Rules this code keeps

- **No request depends on memory another request wrote.** Anything shared
  goes through Postgres, Redis or a message.
- **The API does no work that outlives a request and never calls a model.**
  The worker runs every workflow and never serves HTTP.
- **Processes talk only through jobs, events and control signals,** each
  plain data with a version.
- **One path for one thing:** one way to start a turn, publish an event,
  change a payment request's state, make an embedding.
- **Durable facts in Postgres, live events in Redis Streams.** Redis never
  holds the only copy of anything.
- **Every unit of work has an ID, a recorded state and timestamps.** Random
  IDs are made once, by the API; everything under them is a uuid5 from
  `ids.py`.
- **Every wait has a deadline and every retry a limit.** Work that cannot be
  resolved is parked as `needs_attention` for a person.
- **The model never moves money.** It can start a payment request. Charging,
  approving, amounts and "is it paid" are code.
- **The customer comes from the conversation row, never from the model.**
- **Business rules read `clock.scenario_now()`;** operational timestamps use
  real time.
- **Nothing blocks the event loop.** Database calls are async. Embeddings are
  CPU work and run in a thread.

## Working rules

- Explain a design change and agree it before building it.
- A new workflow or tool comes with its failure case as a test.
- Tests and Compose use the scripted fake model. A paid model call needs a
  cost estimate and approval first.
- `data/` holds the supplied corpus unchanged. Never edit those three files.

## Commands

`make up`, `make test`, `make reset`, `make down`, `make chat`,
`make demo j=payment`, `make eval`. All run in Docker. `make eval` resets the
data and, with a real model set in `.env`, makes paid model calls.
