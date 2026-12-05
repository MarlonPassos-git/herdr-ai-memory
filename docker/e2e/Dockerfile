# syntax=docker/dockerfile:1
# Sandbox image for the opt-in end-to-end suite.
#
# Build:
#   docker build -f docker/e2e/Dockerfile \
#     --build-arg HERDR_VERSION=0.8.2 \
#     --build-arg AI_MEMORY_VERSION=3.7.3 \
#     -t herdr-ai-memory-e2e:local docker/e2e
#
# or: python3 scripts/run_e2e.py build
#
# The image carries only the toolchain (Herdr, AI Memory, git, fzf, neovim,
# Python). The plugin checkout is mounted read-only at /plugin by the runner.

FROM python:3.13-slim

ARG HERDR_VERSION=0.8.2
ARG AI_MEMORY_VERSION=3.7.3

ENV DEBIAN_FRONTEND=noninteractive
ENV LANG=C.UTF-8

LABEL org.opencontainers.image.title="herdr-ai-memory e2e sandbox"
LABEL org.opencontainers.image.description="Herdr + AI Memory + git/fzf/neovim for end-to-end scenarios"

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      fzf \
      git \
      neovim \
      procps \
      tar \
 && rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    arch="$(dpkg --print-architecture)"; \
    case "$arch" in \
      amd64) herdr_asset="herdr-linux-x86_64"; ai_asset="ai-memory-linux-x86_64.tar.gz" ;; \
      arm64) herdr_asset="herdr-linux-aarch64"; ai_asset="ai-memory-linux-aarch64.tar.gz" ;; \
      *) echo "unsupported architecture: $arch" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /usr/local/bin/herdr \
      "https://github.com/herdrdev/herdr/releases/download/v${HERDR_VERSION}/${herdr_asset}"; \
    chmod 0755 /usr/local/bin/herdr; \
    mkdir -p /tmp/ai-memory; \
    curl -fsSL -o "/tmp/ai-memory/${ai_asset}" \
      "https://github.com/akitaonrails/ai-memory/releases/download/v${AI_MEMORY_VERSION}/${ai_asset}"; \
    curl -fsSL -o "/tmp/ai-memory/${ai_asset}.sha256" \
      "https://github.com/akitaonrails/ai-memory/releases/download/v${AI_MEMORY_VERSION}/${ai_asset}.sha256"; \
    (cd /tmp/ai-memory && sha256sum -c "${ai_asset}.sha256"); \
    tar -xzf "/tmp/ai-memory/${ai_asset}" -C /tmp/ai-memory; \
    install -m 0755 /tmp/ai-memory/ai-memory /usr/local/bin/ai-memory; \
    rm -rf /tmp/ai-memory; \
    herdr --version; \
    ai-memory --version

WORKDIR /plugin
