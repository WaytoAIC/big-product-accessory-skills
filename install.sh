#!/usr/bin/env bash
# 用法: ./install.sh [--target codex|claude|openclaw] [--dest 文件夹] [--dry-run]
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="${CODEX_HOME:-$HOME/.codex}"
ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --target)
      case "${2:-}" in
        codex) HOME_DIR="${CODEX_HOME:-$HOME/.codex}" ;;
        claude) HOME_DIR="$HOME/.claude" ;;
        openclaw) HOME_DIR="$HOME/.openclaw" ;;
        *) echo "--target 只能是 codex、claude、openclaw" >&2; exit 2 ;;
      esac
      shift 2 ;;
    --dest) [ $# -ge 2 ] || { echo "--dest 后面要写文件夹" >&2; exit 2; }; HOME_DIR="$2"; shift 2 ;;
    *) ARGS+=("$1"); shift ;;
  esac
done
exec python3 "$ROOT/scripts/install_suite.py" --codex-home "$HOME_DIR" ${ARGS[@]+"${ARGS[@]}"}
