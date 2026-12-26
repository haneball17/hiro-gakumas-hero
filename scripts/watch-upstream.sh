#!/usr/bin/env bash
set -euo pipefail
git fetch --no-tags --no-recurse-submodules "${1:-https://github.com/matto49/hiro-gakumas-hero.git}" refs/heads/main >&2
git rev-parse --verify 'FETCH_HEAD^{commit}'
