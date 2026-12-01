PORT ?= 8000
UVICORN = uv run uvicorn --factory servicing.web.app:create_app --host 127.0.0.1 --port $(PORT)

.PHONY: setup run dev test smoke lint fmt

setup:  ## install Python 3.12 + dependencies (needs uv: https://docs.astral.sh/uv/)
	uv sync

run:  ## start the app at http://127.0.0.1:$(PORT)
	SERVICING_PORT=$(PORT) $(UVICORN)

dev:  ## start with auto-reload, for live changes
	SERVICING_PORT=$(PORT) $(UVICORN) --reload --reload-dir src

test:  ## all tests, key-free
	uv run pytest -q

smoke:  ## end-to-end smoke test only
	uv run pytest -q tests/smoke

lint:
	uv run ruff check src tests && uv run ruff format --check src tests

fmt:
	uv run ruff check --fix src tests && uv run ruff format src tests
