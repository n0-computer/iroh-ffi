#!/usr/bin/env bash
# Build and run the Swift throughput bench against a release cdylib, using
# plain swiftc (works with just the Command Line Tools; no Xcode needed).
set -euo pipefail
cd "$(dirname "$0")/../.."

TARGET_DIR=$(cargo metadata --format-version 1 --no-deps | python3 -c 'import json,sys; print(json.load(sys.stdin)["target_directory"])')
PROFILE="${BENCH_PROFILE:-release}"
cargo build --lib --profile "$PROFILE"
LIB="$TARGET_DIR/$PROFILE/libiroh_ffi.dylib"

OUT="$TARGET_DIR/bench-swift"
rm -rf "$OUT" && mkdir -p "$OUT/gen"
cargo run -q --bin uniffi-bindgen generate --language swift --out-dir "$OUT/gen" --library "$LIB"
mv "$OUT/gen/iroh_ffiFFI.modulemap" "$OUT/gen/module.modulemap"

swiftc -O -swift-version 5 -parse-as-library \
  -I "$OUT/gen" -L "$TARGET_DIR/$PROFILE" -liroh_ffi \
  -Xlinker -rpath -Xlinker "$TARGET_DIR/$PROFILE" \
  "$OUT/gen/iroh_ffi.swift" bench/swift/main.swift -o "$OUT/throughput"

"$OUT/throughput"
