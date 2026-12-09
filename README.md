# Telecom support assistant

An AI support assistant for a fictional telecom provider. It answers account
questions, guides troubleshooting from the support manual with references,
and takes an overdue bill through a simulated payment.

**Status: in progress.** The design is in [docs/design-v1.md](docs/design-v1.md)
and the build plan, with milestones, in [docs/plan-v1.md](docs/plan-v1.md).

## Run it

Needs only Docker.

```bash
make up      # build the image, start Postgres and Redis, import the seed data
make test    # all tests, inside the image
make down
```
