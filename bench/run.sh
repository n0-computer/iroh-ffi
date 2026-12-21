#!/usr/bin/env bash
# Run the throughput bench in every language available on this machine,
# appending JSON lines to bench/results/<label>.jsonl.
#
#   bench/run.sh [label] [langs...]      # langs: rust js python kotlin swift
#
# Env:
#   BENCH_PROFILE  cargo profile to build with (default: release; CI uses ci)
#   BENCH_PHASE    build | run | all (default: all). bench/ci-compare.sh builds
#                  once, then runs several rounds.
#   BENCH_OUT_DIR  where results go (default: bench/results)
#
# Python gets its own virtualenv under the cargo target dir. Kotlin needs a
# JDK 17-21. Missing toolchains are skipped with a note.
set -uo pipefail
cd "$(dirname "$0")/.."

LABEL="${1:-$(git rev-parse --short HEAD)}"
shift || true
LANGS="${*:-rust js python kotlin swift}"
PROFILE="${BENCH_PROFILE:-release}"
PHASE="${BENCH_PHASE:-all}"
OUT_DIR="${BENCH_OUT_DIR:-$PWD/bench/results}"
mkdir -p "$OUT_DIR"
OUT="$OUT_DIR/$LABEL.jsonl"
TARGET_DIR=$(cargo metadata --format-version 1 --no-deps | python3 -c 'import json,sys; print(json.load(sys.stdin)["target_directory"])')
case "$(uname -s)" in Darwin) EXT=dylib ;; *) EXT=so ;; esac
LIB="$TARGET_DIR/$PROFILE/libiroh_ffi.$EXT"
VENV="$TARGET_DIR/bench-venv"

building() { [ "$PHASE" != run ]; }
running() { [ "$PHASE" != build ]; }
[ "$PHASE" = build ] || : >"$OUT"

tag() { python3 -c '
import json, sys
label = sys.argv[1]
for line in sys.stdin:
    line = line.strip()
    if line.startswith("{") and "\"scenario\"" in line:
        d = json.loads(line); d["label"] = label; print(json.dumps(d), flush=True)
' "$LABEL" | tee -a "$OUT"; }

java_home() {
  if [ -n "${JAVA_HOME:-}" ]; then echo "$JAVA_HOME"; return; fi
  [ -x /usr/libexec/java_home ] || return 0
  /usr/libexec/java_home -v 17 2>/dev/null || /usr/libexec/java_home -v 21 2>/dev/null || true
}

for lang in $LANGS; do
  echo "==> $lang ($LABEL, $PROFILE, $PHASE)" >&2
  case "$lang" in
    rust)
      if building; then cargo test -q --profile "$PROFILE" --lib --no-run 2>/dev/null; fi
      if running; then cargo test -q --profile "$PROFILE" --lib bench -- --ignored --nocapture 2>/dev/null | tag; fi ;;
    js)
      if building; then
        (cd iroh-js && node_modules/.bin/napi build --platform --profile "$PROFILE" --strip >/dev/null 2>&1) \
          || { echo "   skip: iroh-js build failed (run yarn install in iroh-js)" >&2; continue; }
      fi
      if running; then
        node bench/throughput.mjs | tag
        if command -v bun >/dev/null; then bun bench/throughput.mjs | tag; fi
      fi ;;
    python)
      if building; then
        [ -x "$VENV/bin/maturin" ] || { python3 -m venv "$VENV" && "$VENV/bin/pip" install -q maturin; } \
          || { echo "   skip: could not create $VENV" >&2; continue; }
        VIRTUAL_ENV="$VENV" PATH="$VENV/bin:$PATH" maturin develop --profile "$PROFILE" -q >/dev/null 2>&1 \
          || { echo "   skip: maturin develop failed" >&2; continue; }
      fi
      if running; then "$VENV/bin/python" bench/throughput.py | tag; fi ;;
    kotlin)
      JH=$(java_home)
      [ -n "$JH" ] || { echo "   skip: no JDK 17/21 (see bench/README.md)" >&2; continue; }
      if building; then cargo build -q --profile "$PROFILE" --lib 2>/dev/null; fi
      if running; then
        # Regenerating overwrites the committed binding; put it back afterwards.
        KT=kotlin/lib/src/main/kotlin/computer/iroh/iroh_ffi.kt
        cp "$KT" "$TARGET_DIR/iroh_ffi.kt.bench-backup"
        cargo run -q --bin uniffi-bindgen generate --language kotlin \
          --out-dir kotlin/lib/src/main/kotlin/ --library "$LIB" >/dev/null 2>&1
        mkdir -p kotlin/lib/src/main/resources && cp "$LIB" kotlin/lib/src/main/resources/
        KOUT=$(mktemp)
        (cd kotlin && JAVA_HOME="$JH" IROH_BENCH=1 IROH_BENCH_OUT="$KOUT" \
          ./gradlew -q :lib:test --tests computer.iroh.ThroughputBench --rerun --console=plain >&2) \
          || echo "   kotlin bench failed" >&2
        mv "$TARGET_DIR/iroh_ffi.kt.bench-backup" "$KT"
        tag <"$KOUT"; rm -f "$KOUT"
      fi ;;
    swift)
      command -v swiftc >/dev/null || { echo "   skip: no swiftc" >&2; continue; }
      BENCH_PROFILE="$PROFILE" BENCH_PHASE="$PHASE" bench/swift/run.sh 2>/dev/null | tag ;;
    *) echo "unknown lang $lang" >&2 ;;
  esac
done
running && echo "results: $OUT" >&2
exit 0
