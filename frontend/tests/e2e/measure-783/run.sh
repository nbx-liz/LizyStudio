#!/bin/bash
# usage (from frontend/): bash tests/e2e/measure-783/run.sh <noload|load> <outfile>
mode="$1"; out="$2"
pids=()
if [ "$mode" = "load" ]; then
  for i in 1 2 3 4 5 6; do yes > /dev/null & pids+=($!); done
fi
start=$(date +%s)
pnpm exec playwright test measure-783 --project=chromium --repeat-each=50 --retries=0 --reporter=list > "$out" 2>&1
echo "WALL_SECONDS $(( $(date +%s) - start ))" >> "$out"
for p in "${pids[@]}"; do kill "$p" 2>/dev/null; done
