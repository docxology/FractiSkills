#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
uv sync --locked --extra dev
uv run --no-sync pytest tests/ -q --cov=src --cov-fail-under=90
