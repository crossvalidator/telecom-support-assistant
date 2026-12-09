.PHONY: up down test reset psql

up:        ## build the image, start Postgres, Redis and the mock payment provider, import the seed data
	docker compose up -d --build --wait postgres redis provider
	docker compose run --rm seed

down:      ## stop everything (add -v by hand to also delete the data)
	docker compose down

test:      ## all tests, inside the image; needs only Docker
	docker compose --profile test run --rm --build tests

reset:     ## put the telecom data back to its seed values and empty the assistant's tables
	docker compose run --rm seed python -m telco.seed --reset

psql:      ## a SQL prompt on the platform database
	docker compose exec postgres psql -U postgres -d platform
