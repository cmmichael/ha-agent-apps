PYTHON ?= python3
ARCH ?= amd64
IMAGE_TAG ?= ha-agent-apps/home-agent:dev

.PHONY: test lint manifest-check shell-check hygiene-check docker-build docker-smoke

test:
	$(PYTHON) -m unittest discover -s home-agent/tests -p "test_*.py" -v

manifest-check:
	$(PYTHON) scripts/check_app_manifests.py home-agent playwright-browser

shell-check:
	@for f in home-agent/rootfs/usr/local/bin/ha-agy-setup home-agent/rootfs/usr/local/bin/ha-mcp-launch home-agent/rootfs/usr/local/bin/ha-playwright-mcp-launch home-agent/rootfs/usr/local/bin/home-agent-shell home-agent/rootfs/usr/local/share/home-agent/git-hooks/pre-commit; do \
		bash -n "$$f"; \
	done
	@if command -v shellcheck >/dev/null 2>&1; then \
		shellcheck home-agent/rootfs/usr/local/bin/ha-agy-setup home-agent/rootfs/usr/local/bin/ha-mcp-launch home-agent/rootfs/usr/local/bin/ha-playwright-mcp-launch home-agent/rootfs/usr/local/bin/home-agent-shell home-agent/rootfs/usr/local/share/home-agent/git-hooks/pre-commit; \
	fi

hygiene-check:
	$(PYTHON) scripts/check_public_hygiene.py --repo .

lint: manifest-check shell-check hygiene-check

docker-build:
	docker build \
		--build-arg BUILD_FROM=ghcr.io/home-assistant/$(ARCH)-base-debian:trixie \
		--build-arg BUILD_ARCH=$(ARCH) \
		--build-arg BUILD_VERSION=dev \
		-t $(IMAGE_TAG) \
		./home-agent

docker-build-browser:
	docker build \
		--build-arg BUILD_VERSION=dev \
		-t ha-agent-apps/playwright-browser:dev \
		./playwright-browser

docker-smoke: docker-build docker-build-browser
	$(PYTHON) home-agent/tests/smoke_container.py $(IMAGE_TAG)
	$(PYTHON) home-agent/tests/smoke_browser_acceptance.py --home-agent-image $(IMAGE_TAG) --browser-image ha-agent-apps/playwright-browser:dev
