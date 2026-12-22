PYTHON ?= python3
ARCH ?= amd64
IMAGE_TAG ?= ha-agent-apps/home-agent:dev

.PHONY: test lint manifest-check shell-check hygiene-check docker-build docker-smoke

test:
	$(PYTHON) -m unittest discover -s home-agent/tests -p "test_*.py" -v

manifest-check:
	$(PYTHON) scripts/check_app_manifests.py home-agent

shell-check:
	@for f in home-agent/rootfs/usr/local/bin/ha-mcp-launch home-agent/rootfs/usr/local/bin/home-agent-shell; do \
		bash -n "$$f"; \
	done
	@if command -v shellcheck >/dev/null 2>&1; then \
		shellcheck home-agent/rootfs/usr/local/bin/ha-mcp-launch home-agent/rootfs/usr/local/bin/home-agent-shell; \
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

docker-smoke: docker-build
	$(PYTHON) home-agent/tests/smoke_container.py $(IMAGE_TAG)
