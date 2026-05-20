.PHONY: help install dev test lint typecheck run init-db backtest config up down logs build clean

help:  ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install:  ## Install runtime dependencies
	pip install -r requirements.txt

dev:  ## Install dev + runtime dependencies
	pip install -r requirements-dev.txt

test:  ## Run the test suite
	pytest

lint:  ## Lint with ruff
	ruff check .

typecheck:  ## Type-check with mypy
	mypy app

run:  ## Start the supervisor
	python -m app.main run

init-db:  ## Create extension, tables, and hypertables
	python -m app.main init-db

backtest:  ## Replay the last 30 days from the DB
	python -m app.main backtest

config:  ## Print the effective config (secrets redacted)
	python -m app.main config

up:  ## Start datastores + bot via docker compose
	docker compose up -d

down:  ## Stop the docker compose stack
	docker compose down

logs:  ## Tail the bot container logs
	docker compose logs -f bot

build:  ## Build the docker image
	docker compose build

clean:  ## Remove caches and build artifacts
	rm -rf .pytest_cache .mypy_cache .ruff_cache **/__pycache__ .coverage htmlcov
