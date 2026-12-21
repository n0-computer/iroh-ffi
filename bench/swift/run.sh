#!/usr/bin/env bash
# Build and run the Swift throughput bench against the cdylib, using plain
# swiftc (works with just the Command Line Tools; no Xcode needed).
#   BENCH_PROFILE: cargo profile (default release). BENCH_PHASE: build|run|all.
set -euo pipefail
cd "$(dirname "$0")/../.."

TARGET_DIR=$(cargo metadata --format-version 1 --no-deps | python3 -c 'import json,sys; print(json.load(sys.stdin)["target_directory"])')
PROFILE="${BENCH_PROFILE:-release}"
PHASE="${BENCH_PHASE:-all}"
LIB_DIR="$TARGET_DIR/$PROFILE"
OUT="$TARGET_DIR/bench-swift-$PROFILE"

if [ "$PHASE" != run ]; then
  cargo build --lib --profile "$PROFILE"
  rm -rf "$OUT" && mkdir -p "$OUT/gen"
  cargo run -q --bin uniffi-bindgen generate --language swift --out-dir "$OUT/gen" --library "$LIB_DIR/libiroh_ffi.dylib"
  mv "$OUT/gen/iroh_ffiFFI.modulemap" "$OUT/gen/module.modulemap"
  swiftc -O -swift-version 5 -parse-as-library \
    -I "$OUT/gen" -L "$LIB_DIR" -liroh_ffi \
    -Xlinker -rpath -Xlinker "$LIB_DIR" \
    "$OUT/gen/iroh_ffi.swift" bench/swift/main.swift -o "$OUT/throughput"
fi

if [ "$PHASE" != build ]; then
  "$OUT/throughput"
fi
