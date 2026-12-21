#!/usr/bin/env bash
# Run the throughput bench in every language available on this machine
# against release builds, appending JSON lines to bench/results/<label>.jsonl.
#
#   bench/run.sh [label] [langs...]      # langs: rust js python kotlin swift
#
# Python needs an active virtualenv with maturin installed. Kotlin needs a
# JDK 17-21. Missing toolchains are skipped with a note.
set -uo pipefail
cd "$(dirname "$0")/.."

LABEL="${1:-$(git rev-parse --short HEAD)}"
shift || true
LANGS="${*:-rust js python kotlin swift}"
mkdir -p bench/results
OUT="$PWD/bench/results/$LABEL.jsonl"
: >"$OUT"
TARGET_DIR=$(cargo metadata --format-version 1 --no-deps | python3 -c 'import json,sys; print(json.load(sys.stdin)["target_directory"])')
case "$(uname -s)" in Darwin) EXT=dylib ;; *) EXT=so ;; esac

tag() { python3 -c '
import json, sys
label = sys.argv[1]
for line in sys.stdin:
    line = line.strip()
    if line.startswith("{") and "\"scenario\"" in line:
        d = json.loads(line); d["label"] = label; print(json.dumps(d), flush=True)
' "$LABEL" | tee -a "$OUT"; }

for lang in $LANGS; do
  echo "==> $lang ($LABEL)" >&2
  case "$lang" in
    rust)
      cargo test -q --release --lib bench -- --ignored --nocapture 2>/dev/null | tag ;;
    js)
      (cd iroh-js && node_modules/.bin/napi build --platform --release --strip >/dev/null 2>&1) \
        || { echo "   skip: iroh-js build failed (run yarn install in iroh-js)" >&2; continue; }
      node bench/throughput.mjs | tag
      if command -v bun >/dev/null; then bun bench/throughput.mjs | tag; fi ;;
    python)
      command -v maturin >/dev/null || { echo "   skip: no maturin (activate a venv with maturin)" >&2; continue; }
      maturin develop --release -q >/dev/null 2>&1 || { echo "   skip: maturin develop failed" >&2; continue; }
      python bench/throughput.py | tag ;;
    kotlin)
      JH=${JAVA_HOME:-}
      if [ -z "$JH" ] && [ -x /usr/libexec/java_home ]; then
        JH=$(/usr/libexec/java_home -v 17 2>/dev/null || /usr/libexec/java_home -v 21 2>/dev/null || true)
      fi
      [ -n "$JH" ] || { echo "   skip: no JDK 17/21 (see bench/README.md)" >&2; continue; }
      cargo build -q --release --lib 2>/dev/null
      LIB="$TARGET_DIR/release/libiroh_ffi.$EXT"
      # Regenerating overwrites the committed binding; put it back afterwards.
      KT=kotlin/lib/src/main/kotlin/computer/iroh/iroh_ffi.kt
      cp "$KT" "$TARGET_DIR/iroh_ffi.kt.bench-backup"
      cargo run -q --bin uniffi-bindgen generate --language kotlin \
        --out-dir kotlin/lib/src/main/kotlin/ --library "$LIB" >/dev/null 2>&1
      mkdir -p kotlin/lib/src/main/resources && cp "$LIB" kotlin/lib/src/main/resources/
      KOUT=$(mktemp)
      (cd kotlin && JAVA_HOME="$JH" IROH_BENCH=1 IROH_BENCH_OUT="$KOUT" \
        ./gradlew -q :lib:test --tests computer.iroh.ThroughputBench --rerun --no-daemon --console=plain >&2) \
        || echo "   kotlin bench failed" >&2
      mv "$TARGET_DIR/iroh_ffi.kt.bench-backup" "$KT"
      tag <"$KOUT"; rm -f "$KOUT" ;;
    swift)
      command -v swiftc >/dev/null || { echo "   skip: no swiftc" >&2; continue; }
      bench/swift/run.sh 2>/dev/null | tag ;;
    *) echo "unknown lang $lang" >&2 ;;
  esac
done
echo "results: $OUT" >&2
