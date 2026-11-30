#!/bin/bash
# Blocks until handoff/NEXT.md holds a complete task that has no report yet.
# Usage: bash handoff/wait_next.sh [max_seconds]   (default 540)
# Exit 0 and prints "NEW TASK <id>" when a task is ready; exit 3 and prints "NO NEW TASK YET" on timeout.
dir="$(cd "$(dirname "$0")" && pwd)"
max="${1:-540}"; waited=0
while :; do
  id="$(head -1 "$dir/NEXT.md" 2>/dev/null | sed -n 's/^# TASK \([0-9][0-9]*\).*/\1/p')"
  if [ -n "$id" ] && [ ! -e "$dir/reports/$id.md" ] && grep -q '^END-OF-TASK$' "$dir/NEXT.md"; then
    echo "NEW TASK $id"; exit 0
  fi
  [ "$waited" -ge "$max" ] && { echo "NO NEW TASK YET"; exit 3; }
  sleep 5; waited=$((waited+5))
done
