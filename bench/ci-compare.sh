#!/usr/bin/env bash
# Compare two checkouts on this machine: build both, then alternate
# base/head runs for several rounds, and print a markdown table.
#
#   bench/ci-compare.sh <base-dir> <head-dir> [langs...]
#
# Each side runs its own copy of the bench harness. A side without
# bench/run.sh (e.g. a base from before the harness existed) is reported and
# the comparison is skipped.
#
# Env:
#   BENCH_ROUNDS      paired rounds (default 3)
#   BENCH_PROFILE     cargo profile (default ci: release without LTO)
#   BENCH_WARN_BELOW  percent slowdown that gets a warning (default 7)
#   BENCH_FAIL_BELOW  percent slowdown that fails; unset = report only. When
#                     set and something fails, one more round runs first, so
#                     only a slowdown that repeats fails the check.
#   BENCH_OUT_DIR     where per-round results go (default: a temp dir)
#   GITHUB_STEP_SUMMARY  if set, the table is appended to it as well
#   Plus the BENCH_*_MB / BENCH_RPC / BENCH_RUNS sizes, passed through.
set -uo pipefail

BASE=$(cd "$1" && pwd)
HEAD=$(cd "$2" && pwd)
shift 2
LANGS="${*:-rust js python kotlin}"
ROUNDS="${BENCH_ROUNDS:-3}"
export BENCH_PROFILE="${BENCH_PROFILE:-ci}"
WARN="${BENCH_WARN_BELOW:-7}"
FAIL="${BENCH_FAIL_BELOW:-}"
OUT_DIR="${BENCH_OUT_DIR:-$(mktemp -d)}"
mkdir -p "$OUT_DIR"
COMPARE="$HEAD/bench/compare.py"

summary() { if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then tee -a "$GITHUB_STEP_SUMMARY"; else cat; fi; }

if [ ! -x "$HEAD/bench/run.sh" ]; then
  printf '### Throughput\n\nSkipped: head has no bench/run.sh.\n' | summary
  exit 0
fi
NOTE=""
if [ ! -x "$BASE/bench/run.sh" ]; then
  # Base predates the harness (e.g. the PR that adds it). Compare head with
  # itself instead: an A/A run, which shows this machine's noise floor.
  BASE="$HEAD"
  NOTE="**A/A run:** the base has no bench harness, so the head is compared with itself. Every Δ here is noise."
fi

echo "==> building base and head ($BENCH_PROFILE)" >&2
(cd "$BASE" && BENCH_PHASE=build bench/run.sh base $LANGS) || exit 1
if [ "$BASE" != "$HEAD" ]; then
  (cd "$HEAD" && BENCH_PHASE=build bench/run.sh head $LANGS) || exit 1
fi

run_round() {
  local r=$1
  echo "==> round $r: base" >&2
  (cd "$BASE" && BENCH_PHASE=run BENCH_OUT_DIR="$OUT_DIR" bench/run.sh "base-$r" $LANGS >/dev/null)
  echo "==> round $r: head" >&2
  (cd "$HEAD" && BENCH_PHASE=run BENCH_OUT_DIR="$OUT_DIR" bench/run.sh "head-$r" $LANGS >/dev/null)
}

compare() {
  local n=$1 bases=() heads=()
  for r in $(seq 1 "$n"); do bases+=("$OUT_DIR/base-$r.jsonl"); heads+=("$OUT_DIR/head-$r.jsonl"); done
  python3 "$COMPARE" --base "${bases[@]}" --head "${heads[@]}" --warn-below "$WARN" ${FAIL:+--fail-below "$FAIL"}
}

for r in $(seq 1 "$ROUNDS"); do run_round "$r"; done
n=$ROUNDS
if [ -n "$FAIL" ] && ! compare "$n" >/dev/null; then
  echo "==> regression beyond ${FAIL}%: running one more round to confirm" >&2
  n=$((n + 1))
  run_round "$n"
fi

{
  echo "### Throughput: head vs base ($LANGS)"
  echo
  echo "Profile \`$BENCH_PROFILE\`, loopback, both endpoints in one process, $n paired rounds on one machine. Details: \`bench/README.md\`."
  echo
  if [ -n "$NOTE" ]; then echo "$NOTE"; echo; fi
} | summary
compare "$n" | summary
exit "${PIPESTATUS[0]}"
