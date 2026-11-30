PORT ?= 8000

.PHONY: setup kit contrast dev test docs docker sdk-test sdk-release keycloak-theme-release

# Portal-Image (tools/build-image.sh, docs/image-tag.md): hka/portal:test-JJJJMMTT-HHMM, Produktiv-Build: STUFE=prod
# Standard: gehärtetes Dockerfile (docker login dhi.io) für die VM (linux/amd64).
DOCKERFILE ?= Dockerfile
PLATFORM ?= linux/amd64

setup:
	uv sync

kit:
	uv run python kit/tools/build.py

contrast:
	uv run python kit/tools/contrast.py

dev: kit
	uv run uvicorn portal.dev:app --reload --reload-dir src --reload-dir dev --port $(PORT)

docker:
	bash tools/build-image.sh --file $(DOCKERFILE) --platform $(PLATFORM)

test: contrast sdk-test
	uv run pytest -q tests

# Portal-SDK (sdk/README.md): Tests und Freigabe nach sdk/dist/<sprache>/platform_sdk
sdk-test:
	PYTHONPATH=sdk/python uv run pytest -q sdk/python/tests
	cd sdk/javascript && { test -d node_modules || npm ci --no-audit --no-fund; } && npm test

sdk-release: sdk-test
	uv run python sdk/tools/release.py

# Design-Kit für das Keycloak-Login-Theme im Security-Gateway: kit.css + fonts/ nach sdk/dist/keycloak-theme/
# (mit VERSION und SHA256). Im Gateway-Repository: make keycloak-theme-update THEME_DIST=…/sdk/dist/keycloak-theme
keycloak-theme-release:
	uv run python sdk/tools/keycloak_theme_release.py

# API-Dokumentation als HTML aus den Docstrings: docs/api/_build/html/index.html
# portal.dev bleibt draußen, weil der Import die Anwendung erzeugt.
docs:
	rm -rf docs/api/generated docs/api/_build
	uv run --group doc sphinx-apidoc --force --separate --module-first --implicit-namespaces \
		-o docs/api/generated src/portal src/portal/dev.py
	uv run --group doc python -m sphinx -b html -W --keep-going docs/api docs/api/_build/html
