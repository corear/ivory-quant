#!/usr/bin/env bash
# One headless night run of the Astra desk in Codex.
# ASTRA_EFFORT = low | medium | high | xhigh (default) | max | persistent
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if ! command -v codex >/dev/null 2>&1; then
  echo "codex is not installed. Install it with one of:" >&2
  echo "  npm install -g @openai/codex" >&2
  echo "  brew install --cask codex" >&2
  exit 1
fi

EFFORT="${ASTRA_EFFORT:-xhigh}"
case "$EFFORT" in
  low|medium|high|xhigh|max|persistent) ;;
  *) echo "ASTRA_EFFORT must be low, medium, high, xhigh, max or persistent (got '$EFFORT')." >&2; exit 1 ;;
esac

DATE="$(date +%F)"
OUT="out/astra/$DATE"
mkdir -p "$OUT"

ARGS=(exec -m gpt-6.3-astra -s workspace-write -c sandbox_workspace_write.network_access=true --skip-git-repo-check -C "$ROOT" -o "$OUT/last_message.md")
if [ "$EFFORT" = "persistent" ]; then
  echo "Persistent mode must be on in Codex settings (no effort override is passed)."
else
  ARGS+=(-c "model_reasoning_effort=$EFFORT")
fi

echo "Astra night run $DATE, effort $EFFORT. Output in $OUT/"
{ printf "Today's date: %s\n\n" "$DATE"; cat astra/night.md; } | codex "${ARGS[@]}" -
