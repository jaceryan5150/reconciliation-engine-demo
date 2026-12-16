.PHONY: install demo sweep fast test clean

VENV := .venv
PY   := $(VENV)/bin/python
BIN  := $(VENV)/bin/moneyscalar
UV   := $(shell command -v uv 2>/dev/null || echo $$HOME/.local/bin/uv)

install: ## create .venv and install the package (uses uv if present, else pip)
	@if [ ! -d "$(VENV)" ]; then python3 -m venv $(VENV); fi
	@if [ -x "$(UV)" ]; then \
	  VIRTUAL_ENV=$(VENV) $(UV) pip install -q -e . ; \
	else \
	  $(PY) -m pip install -q --upgrade pip && $(PY) -m pip install -q -e . ; \
	fi
	@echo "installed -> $(BIN)"

demo: install ## volume ladder, short horizon (~70s). Non-zero exit on any false promote.
	$(BIN) demo

sweep: install ## full horizon (6 weeks) — the real epsilon curve
	$(BIN) sweep

fast: install ## one volume, two weeks (~1s) — smoke test
	$(BIN) demo --volumes 500 --weeks 2 --no-write

test: install ## pytest, if tests are present
	$(PY) -m pytest -q tests

clean:
	rm -f artifacts/*.csv artifacts/*.json artifacts/*.txt
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
