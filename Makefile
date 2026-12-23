.PHONY: help install test lint check-docs run-control build-console wheel smoke-console

help:
	@echo "install         install the control plane (editable, with dev extras)"
	@echo "test            control plane tests (pytest)"
	@echo "lint            ruff"
	@echo "check-docs      verify relative links in Markdown"
	@echo "run-control     run the control plane locally with a mock external SSO"
	@echo "build-console   typecheck and build the console"
	@echo "wheel           build the console and package it inside the control-plane wheel"
	@echo "smoke-console   console/API smoke test (control plane running, console built)"

install:
	cd services/control && python -m pip install -e '.[dev]'

test:
	cd services/control && python -m pytest -q

lint:
	cd services/control && ruff check src tests

check-docs:
	python3 deploy/scripts/check-links.py

# Local development only: services/control/dev.sh also starts the mock external SSO.
# Never expose this to a network.
run-control:
	cd services/control && ./dev.sh

build-console:
	cd services/console && npm ci && npm run build

wheel:
	bash deploy/scripts/build-wheel.sh

smoke-console:
	node deploy/scripts/console-smoke.mjs
