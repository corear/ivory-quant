#!/usr/bin/env bash
# Install the requirements and make the skill links Codex reads.
# Usage: astra/setup.sh [--api]     (--api also installs the openai package for astra/agent.py)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

API=0
for a in "$@"; do
  case "$a" in
    --api) API=1 ;;
    *) echo "unknown option: $a (only --api)" >&2; exit 1 ;;
  esac
done

PY="$(command -v python3 || command -v python || true)"
if [ -z "$PY" ]; then echo "python was not found on PATH." >&2; exit 1; fi

REQ=(-r strategies/requirements.txt -r bots/requirements.txt)
if [ "$API" = "1" ]; then REQ+=(-r astra/requirements.txt); fi
"$PY" -m pip install "${REQ[@]}"

mkdir -p .agents/skills
link() {  # link <name> <target relative to .agents/skills>
  local p=".agents/skills/$1"
  if [ -L "$p" ]; then
    echo "link ok: $p -> $(readlink "$p")"
    return
  fi
  if [ -d "$p" ]; then
    echo "$p is a real folder, not a link. Move it away and run this again." >&2
    exit 1
  fi
  rm -f "$p"
  ln -s "$2" "$p"
  echo "link made: $p -> $2"
}
link desks ../../skills
link strategies ../../strategies
link bots ../../bots

if command -v codex >/dev/null 2>&1; then
  echo "codex found: $(command -v codex)"
else
  echo "codex is not on PATH. Install it with one of:"
  echo "  npm install -g @openai/codex"
  echo "  brew install --cask codex"
fi
