.PHONY: setup lint format typecheck arch-check test check-all

setup:
	uv sync --extra dev

lint:
	uv run ruff check src tests

format:
	uv run ruff format --check src tests

typecheck:
	uv run mypy src

arch-check:
	uv run lint-imports

test:
	uv run pytest

check-all: lint format typecheck arch-check test
