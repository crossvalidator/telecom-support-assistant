.PHONY: up down test reset ingest search chat demo eval eval-elision eval-compaction eval-report eval-retrieval eval-retrieval-assistant eval-judge eval-accept show fault psql logs kill-worker start-worker

up:        ## build the image and start everything: Postgres, Redis, the mock payment provider, the worker, the API
	@docker compose up -d --build --wait postgres redis provider worker api || { \
	  echo; echo "make up failed. The end of the worker's log:"; \
	  docker compose logs --no-log-prefix --tail 3 worker; exit 1; }

down:      ## stop everything (add -v by hand to also delete the data)
	docker compose down

test:      ## all tests, inside the image; needs only Docker
	docker compose --profile test run --rm --build tests

reset:     ## put the telecom data back to its seed values, empty the assistant's tables, and clear the mock provider's charges and faults
	docker compose run --rm seed python -m telco.seed --reset
	@docker compose exec -T provider python -c "import urllib.request as u; u.urlopen(u.Request('http://localhost:8021/admin/reset', method='POST'))"

ingest:    ## chunk and embed the documents in data/docs.toml again (only what changed)
	docker compose run --rm ingest

search:    ## search the manual, e.g. make search q="my internet is slow abroad"
	docker compose run --rm ingest python -m telco.knowledge.retrieval "$(q)"

chat:      ## talk to the assistant; make chat c=<conversation id> returns to an earlier conversation
	@docker compose --profile cli run --rm --no-deps cli chat $(if $(c),--conversation $(c))

demo:      ## play a scenario without typing: make demo j=payment ; the names are in src/telco/scenarios.py
	@docker compose --profile cli run --rm --no-deps cli demo $(j)

eval:      ## play every scenario against the running system and check it: make eval n=10 ; one scenario: make eval s=payment ; continue a run: make eval run=<id>. Resets the data, as make reset does
	@EVAL_COMMIT=$$(git describe --always --dirty 2>/dev/null) docker compose --profile eval run --rm --no-deps eval python -m telco.evals.run $(if $(n),--repeats $(n)) $(if $(s),--scenario $(s)) $(if $(run),--run $(run))

# The size limits `make eval-elision` gives the worker. On Claude Haiku 5.5 the instructions and tools alone are about
# 3,800 tokens, so a conversation is shortened from about its third message.
ELISION_EVAL_LIMITS ?= {"default": {"trigger_tokens": 7000, "min_freed_tokens": 500}}

eval-elision: ## play the two long scenarios with the conversation shortened after a few messages: restarts the worker with low size limits, and with the usual ones when done. make eval-elision n=10 ; continue a run: run=<id>. Resets the data, and costs money with a real model set
	@ELISION_LIMITS='$(ELISION_EVAL_LIMITS)' ELISION_KEEP_RECENT_RESULTS=1 docker compose up -d --wait worker api
	@EVAL_COMMIT=$$(git describe --always --dirty 2>/dev/null) docker compose --profile eval run --rm --no-deps eval python -m telco.evals.run --shortened $(if $(n),--repeats $(n)) $(if $(run),--run $(run)); status=$$?; \
	  env -u ELISION_LIMITS -u ELISION_KEEP_RECENT_RESULTS docker compose up -d --wait worker api; exit $$status

# The limits `make eval-compaction` gives the worker: a summary is asked for after a few messages, and the two most
# recent turns are sent whole. Elision keeps its usual limit, far above this, so it plays no part.
COMPACTION_EVAL_LIMITS ?= {"default": {"trigger_tokens": 8000, "handoff_tokens": 900000}}
COMPACTION_EVAL_KEEP_TURNS ?= 2

eval-compaction: ## play the two long scenarios with their older turns sent to the model as a summary: restarts the worker with low limits, and with the usual ones when done. make eval-compaction n=10 ; continue a run: run=<id>. Resets the data, and costs money with a real model set
	@COMPACTION_LIMITS='$(COMPACTION_EVAL_LIMITS)' COMPACTION_KEEP_RECENT_TURNS=$(COMPACTION_EVAL_KEEP_TURNS) docker compose up -d --wait worker api
	@EVAL_COMMIT=$$(git describe --always --dirty 2>/dev/null) docker compose --profile eval run --rm --no-deps eval python -m telco.evals.run --compacted $(if $(n),--repeats $(n)) $(if $(run),--run $(run)); status=$$?; \
	  env -u COMPACTION_LIMITS -u COMPACTION_KEEP_RECENT_TURNS docker compose up -d --wait worker api; exit $$status

eval-report: ## show a run again, or beside an earlier one: make eval-report run=<id> than=<earlier id>
	@docker compose --profile eval run --rm --no-deps eval python -m telco.evals.run report $(run) $(than)

eval-retrieval: ## ask the search the questions in src/telco/evals/questions.py and report what it returned: free, changes nothing. Show a run again: make eval-retrieval run=<id>
	@EVAL_COMMIT=$$(git describe --always --dirty 2>/dev/null) docker compose --profile eval run --rm --no-deps eval python -m telco.evals.retrieval $(if $(run),report $(run))

eval-retrieval-assistant: ## send the same questions to the running assistant and measure the searches it makes; costs money with a real model set. A trial: n=5 ; continue a run: run=<id>
	@EVAL_COMMIT=$$(git describe --always --dirty 2>/dev/null) docker compose --profile eval run --rm --no-deps eval python -m telco.evals.retrieval --assistant $(if $(n),--limit $(n)) $(if $(run),--run $(run))

eval-judge: ## have the judge model read a run's recorded conversations and say which rules were kept: make eval-judge run=<id>. Paid: one call to MODEL_JUDGE per conversation; run again to ask only for what is missing
	@docker compose --profile eval run --rm --no-deps eval python -m telco.evals.judge $(run)

eval-accept: ## make a run's scores the good scores later runs are held to: make eval-accept run=<id> ; writes evals/baseline.toml, to be committed
	@docker compose --profile eval run --rm --no-deps eval python -m telco.evals.baseline accept $(run)

show:      ## the rows behind a conversation or a payment: make show what=conversation id=<id>
	@docker compose --profile cli run --rm --no-deps cli show $(what) $(id)

fault:     ## make the mock payment provider misbehave: make fault f="charges.create fail_next=2" ; make fault f=clear
	@docker compose --profile cli run --rm --no-deps cli fault $(f)

psql:      ## a SQL prompt on the platform database
	docker compose exec postgres psql -U postgres -d platform

logs:      ## follow the JSON logs of every process
	tail -f logs/*.jsonl

kill-worker:   ## kill the worker with no warning (SIGKILL), as a crash would
	docker compose kill -s SIGKILL worker

start-worker:  ## start the worker again; it picks up whatever it left unfinished
	docker compose start worker
