#!/usr/bin/env bash
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
docker build -f "$REPO/test/Dockerfile" -t claude-code-adapter-test "$REPO"
docker run --rm claude-code-adapter-test
