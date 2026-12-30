#!/usr/bin/env bash
set -euo pipefail

# Credentials must be inherited. Never source a file containing a secret.
: "${OPENAI_API_KEY:?Set OPENAI_API_KEY in the parent environment.}"
: "${DEEPSEEK_API_KEY:?Set DEEPSEEK_API_KEY in the parent environment.}"
export OPENAI_API_KEY DEEPSEEK_API_KEY
export OPENAI_BASE_URL="${OPENAI_BASE_URL:-https://api.openai.com/v1}"
export OPENAI_MODEL="${OPENAI_MODEL:-deepseek-flash}"
export EM_GRAPH_EMBED_MODEL="${EM_GRAPH_EMBED_MODEL:-text-embedding-3-small}"
export EM_GRAPH_EXTRACT_WORKERS="${EM_GRAPH_EXTRACT_WORKERS:-8}"
task_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$task_root"
task_python="${RESEARCH_PYTHON:-$task_root/outputs/runtime/bin/python}"
exec "$task_python" experiments/exp_2026_12_22_deepseek_v41_cross_dataset/driver.py "$@"
