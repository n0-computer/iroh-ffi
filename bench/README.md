# Throughput benchmarks

The same small set of scenarios is implemented in each language, so they can be
compared with each other and across versions of uniffi, napi, or iroh.

| Language | Bench | Built as |
|---|---|---|
| Rust (FFI crate API, the ceiling) | `src/bench.rs` (ignored test) | `cargo test --release` |
| JS (node and bun) | `bench/throughput.mjs` | `napi build --release` |
| Python | `bench/throughput.py` | `maturin develop --release` |
| Kotlin (JVM) | `kotlin/lib/src/test/.../ThroughputBench.kt` (skipped unless `IROH_BENCH=1`) | release cdylib + Gradle |
| Swift | `bench/swift/main.swift` | release cdylib + `swiftc -O` (no Xcode needed) |

## Scenarios

Both endpoints run in one process and never touch the network outside the
machine. They use the minimal preset (no address lookup, relays or network
probes), and bind sockets only on `127.0.0.1` and `[::1]`, which replaces
iroh's `0.0.0.0`/`[::]` defaults. The client dials the server's full
`EndpointAddr`, so nothing is looked up. Each bench fails if the server
advertises any address outside loopback. One connection is reused for
everything. A 16 MiB transfer runs first to warm up.
Each scenario runs `BENCH_RUNS` times, and the median is reported.

- `bulk-64k`: upload `BENCH_BULK_MB` (default 128) MiB on one uni stream with
  `write_all` in 64 KiB chunks. The receiver calls `read(64 KiB)` until the
  end of the stream. This is the large-transfer case, bound by bandwidth and
  copies.
- `small-1k`: the same, with `BENCH_SMALL_MB` (default 16) MiB in 1 KiB
  writes. This is bound by the per-call overhead of the FFI.
- `rpc-64b`: `BENCH_RPC` (default 1000) sequential request/response round trips.
  Each one opens a bi stream, writes 64 bytes and finishes. The peer reads to
  the end, echoes, and finishes. The client then reads to the end. This is
  bound by latency.

Each result is one JSON line:

```json
{"lang":"python","scenario":"bulk-64k","runs":3,"bytes":134217728,"ops":2048,"secs":1.2,"cpu_s":1.9,"mb_s":106.6,"us_per_op":585.9}
```

`cpu_s` is the CPU time of the whole process, including the Rust runtime's
threads, during the measured run. With both endpoints in the process, it
counts both the sender and the receiver.

## Running

```sh
bench/run.sh <label> [rust js python kotlin swift]   # results in bench/results/<label>.jsonl
python3 bench/compare.py bench/results/a.jsonl bench/results/b.jsonl
```

`run.sh` skips any language whose toolchain is missing:

- **JS**: run `yarn install` in `iroh-js` first. bun runs too if it's installed.
- **Python**: `run.sh` creates a virtualenv with `maturin` under the cargo target dir.
- **Kotlin**: needs JDK 17 or 21. On macOS, `brew install --cask temurin@17`;
  `run.sh` finds it with `/usr/libexec/java_home`. The script regenerates
  `iroh_ffi.kt` from the release library, then restores the committed copy.
- **Swift**: `swiftc` from the Xcode Command Line Tools is enough.

For a quick smoke run: `BENCH_BULK_MB=16 BENCH_SMALL_MB=2 BENCH_RPC=100 BENCH_RUNS=1 bench/run.sh smoke`.

Loopback numbers on a laptop are noisy. Compare runs taken back to back on an
idle machine, and treat differences under ~10% as noise.

## In CI

`.github/workflows/bench.yml` runs on PRs that touch the Rust crates, the
uniffi config, or the bench itself. It checks out the PR and its base side by
side on one runner, builds both with the `ci` profile (release without LTO),
and runs `bench/ci-compare.sh`. That script alternates base and head runs for
`BENCH_ROUNDS` paired rounds and writes a table to the job summary. The table
gives the median of each round's change, so drift on the machine cancels out.

- Rust, JS, Python and Kotlin run on Linux. Swift runs on a macOS runner only
  when `uniffi.toml`, `Cargo.lock`, or the Swift sources change.
- If the base has no harness (for example, the PR that adds it), head is
  compared with itself. That A/A run shows the runner's noise floor.
- **Report only for now.** Slowdowns beyond `BENCH_WARN_BELOW` (7%) are marked
  ⚠️, and nothing fails. Once we've seen the noise floor on CI, set
  `BENCH_FAIL_BELOW` in the workflow, likely around 15%. A slowdown past it
  then gets one more round, and fails the check only if it repeats.

To run the same comparison locally against another checkout:

```sh
git worktree add ../iroh-ffi-main main
bench/ci-compare.sh ../iroh-ffi-main . rust js python kotlin
```
