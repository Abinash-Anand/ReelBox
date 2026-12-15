#!/usr/bin/env bash
# O1-Kit SessionStart hook (installed in ~/.claude/hooks/).
# Runs at startup, resume, /clear and compaction in every project.
# Prints nothing in projects without .claude/docs/HANDOFF.md.
# Plain stdout is added to Claude's context (Claude Code caps it at 10,000 characters).
# Always exits 0, so it can never block a session.
set -uo pipefail

ROOT="${CLAUDE_PROJECT_DIR:-$(pwd)}"
HANDOFF="$ROOT/.claude/docs/HANDOFF.md"

[[ -f "$HANDOFF" ]] || exit 0

# If the kit is also committed inside this project (for cloud sessions), let the project's copy
# of this hook do the work, so the handoff isn't loaded twice on your computer.
SELF="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
PROJECT_HOOK="$ROOT/.claude/hooks/o1-session-start.sh"
if [[ -f "$PROJECT_HOOK" && "$SELF" != "$(cd "$(dirname "$PROJECT_HOOK")" && pwd)/o1-session-start.sh" ]]; then
  exit 0
fi

echo "=== HANDOFF.md (already in context; do not re-read) ==="
head -c 6000 "$HANDOFF"
echo

if git -C "$ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "=== Last commit ==="
  git -C "$ROOT" log -1 --oneline 2>/dev/null || echo "(no commits yet)"
  STATUS="$(git -C "$ROOT" status --short --untracked-files=all 2>/dev/null | head -30)"
  if [[ -n "$STATUS" ]]; then
    echo "=== Work in progress (git status --short, max 30 lines) ==="
    echo "$STATUS"
  else
    echo "=== Working tree clean ==="
  fi
fi

exit 0
