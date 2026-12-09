.PHONY: up down test reset ingest search chat demo show fault judge psql logs kill-worker start-worker

up:        ## build the image and start everything: Postgres, Redis, the mock payment provider, the worker, the API
	docker compose up -d --build --wait postgres redis provider worker api

down:      ## stop everything (add -v by hand to also delete the data)
	docker compose down

test:      ## all tests, inside the image; needs only Docker
	docker compose --profile test run --rm --build tests

reset:     ## put the telecom data back to its seed values and empty the assistant's tables
	docker compose run --rm seed python -m telco.seed --reset

ingest:    ## chunk and embed the documents in data/docs.toml again (only what changed)
	docker compose run --rm ingest

search:    ## search the manual, e.g. make search q="my internet is slow abroad"
	docker compose run --rm ingest python -m telco.knowledge.retrieval "$(q)"

chat:      ## talk to the assistant; make chat c=<conversation id> returns to an earlier conversation
	docker compose --profile cli run --rm cli chat $(if $(c),--conversation $(c))

demo:      ## play a journey without typing: make demo j=account | troubleshoot | payment | decline | payment-return
	docker compose --profile cli run --rm cli demo $(j)

show:      ## the rows behind a conversation or a payment: make show what=conversation id=<id>
	docker compose --profile cli run --rm cli show $(what) $(id)

fault:     ## make the mock payment provider misbehave: make fault f="charges.create fail_next=2" ; make fault f=clear
	docker compose --profile cli run --rm cli fault $(f)

judge:     ## compare the instructions with the policy using a judge model: make judge args="--dry-run" (free) or args="--model openai:gpt-5" (paid)
	docker compose --profile cli run --rm --no-deps -e OPENAI_API_KEY -e ANTHROPIC_API_KEY -v "$(CURDIR)/docs:/app/docs" --entrypoint python cli scripts/judge_policy.py $(args)

psql:      ## a SQL prompt on the platform database
	docker compose exec postgres psql -U postgres -d platform

logs:      ## follow the JSON logs of every process
	tail -f logs/*.jsonl

kill-worker:   ## kill the worker with no warning (SIGKILL), as a crash would
	docker compose kill -s SIGKILL worker

start-worker:  ## start the worker again; it picks up whatever it left unfinished
	docker compose start worker
