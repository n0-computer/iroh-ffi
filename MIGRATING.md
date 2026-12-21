# Migrating

## 1.x → 2.0

iroh-ffi 2.0 keeps most of the 1.x API. The major version covers a few breaking
changes, listed below. Two of them affect every language: the network change
watcher is removed, and the home relay callback receives status records.
JavaScript code that passes or compares byte arrays also needs changes, and
Python code needs one rename.

2.0 is built on iroh 1.7.0, iroh-services 2.1.0 and UniFFI 0.33.

### Every package has the same version

All packages, in every language, are released together from one git tag and
share one version number:

| Language | Package | 2.0 version |
|---|---|---|
| JavaScript | `@number0/iroh` (plus one `@number0/iroh-<platform>` package per platform) | `2.0.0` |
| Python | `iroh` | `2.0.0` |
| Kotlin / JVM | `computer.iroh:iroh` | `2.0.0` |
| Android | `computer.iroh:iroh-android` | `2.0.0` |
| Swift | `IrohLib` via SwiftPM, tag `v2.0.0` | `2.0.0` |

A given version means the same Rust core and the same API in every language.

Each binding has to load the native library from its own release. Upgrade
everything together:

- **Kotlin:** upgrade `iroh` and `iroh-android` together. The AAR depends on
  the JAR of the same version.
- **JavaScript:** let npm resolve the `@number0/iroh-<platform>` package
  through `@number0/iroh`. Don't pin it separately.
- **Swift:** the xcframework comes from the same tag as the Swift sources.
  Mixing them fails at startup with a UniFFI checksum mismatch.

### Every language

**`watchNetworkChange` and `NetworkChangeCallback` are removed** (#327). To
tell iroh that the network may have changed, call `Endpoint.networkChange()`.
On Android, call it from the app's connectivity callbacks, because Android
doesn't report network changes to native code. To follow the endpoint's
addresses, use `watchAddr`.

**The `watchHomeRelay` callback receives `RelayStatus` records instead of relay
URLs** (#329). Each record has the relay's `url`, `isConnected`, `lastError`,
`authDeniedReason` and `isProtocolIncompatible` (`snake_case` in Python). The
list holds every home relay, connected or not, as the URL list did. Map each
record to its `url` for the old value.

| Language | 1.x | 2.0 |
|---|---|---|
| Swift | `func onChange(relayUrls: [String]) async throws` | `func onChange(statuses: [RelayStatus]) async throws` |
| Kotlin | `override suspend fun onChange(relayUrls: List<String>)` | `override suspend fun onChange(statuses: List<RelayStatus>)` |
| Python | `async def on_change(self, relay_urls)` | `async def on_change(self, statuses)` |
| JavaScript | `(relayUrls: string[]) => void` | `(statuses: RelayStatus[]) => void` |

`Endpoint.homeRelayStatus()` returns the same records without a callback.

### JavaScript (`@number0/iroh`)

**Byte values are `Uint8Array` instead of `number[]`.** This covers every byte
argument and every byte return value:

| Where | Methods |
|---|---|
| Keys | `SecretKey.fromBytes`, `SecretKey.toBytes`, `SecretKey.sign`, `EndpointId.fromBytes`, `EndpointId.toBytes`, `EndpointId.verify`, `Signature.fromBytes`, `Signature.toBytes` |
| Endpoint setup | `EndpointBuilder.secretKey`, `EndpointBuilder.alpns`, `Endpoint.setAlpns`, `EndpointOptions.secretKey`, `EndpointOptions.alpns`, `ServicesPresetOptions.endpointSecretKey` |
| Connecting | `Endpoint.connect`, `Endpoint.connectPending`, `alpn()` on `Accepting`, `Connecting` and `Connection` |
| Streams | `SendStream.write`, `SendStream.writeAll`, `RecvStream.read`, `RecvStream.readExact`, `RecvStream.readToEnd` |
| Connections | `Connection.close` (the reason), `Connection.sendDatagram`, `Connection.sendDatagramWait`, `Connection.readDatagram` |

What to change:

- **Arguments:** pass a `Uint8Array`. A Node `Buffer` is a `Uint8Array`, so
  `Buffer.from('hello')` works unchanged. A plain `number[]` now throws
  `Get TypedArray info failed`. Wrap old arrays with `new Uint8Array(arr)`.
- **Return values:** code that treats a result as an array mostly keeps
  working: indexing, `.length`, `for...of`, `Buffer.from(x)`. Code that
  depends on it being a plain `Array` breaks:
  - `assert.deepEqual(x, [1, 2, 3])` fails. Compare with
    `new Uint8Array([1, 2, 3])` instead.
  - `JSON.stringify(x)` produces an object, not an array. Use
    `Array.from(x)` first.
  - `Array.isArray(x)` is `false`.
  - `.map` returns a `Uint8Array`.

```js
// 1.x
const key = SecretKey.fromBytes(Array.from(bytes))
await send.writeAll([...Buffer.from('hello')])
const data = Buffer.from(await recv.readToEnd(1024))

// 2.0
const key = SecretKey.fromBytes(bytes)            // a Uint8Array or Buffer
await send.writeAll(Buffer.from('hello'))
const data = await recv.readToEnd(1024)           // already a Uint8Array
```

**New platform, best-effort:** macOS on Intel (`@number0/iroh-darwin-x64`).
Apple and Rust have both deprecated Intel macOS (macOS 26 is the last release
for Intel Macs, and Rust 1.90 moved `x86_64-apple-darwin` to Tier 2), and we
have no control over that. We'll publish it as long as it works, and remove it
rather than fix it once it stops working. Don't depend on it long term. See
the [package README](iroh-js/npm/darwin-x64/README.md).

**New platforms:** FreeBSD on x86_64 and arm64 (`@number0/iroh-freebsd-x64`,
`@number0/iroh-freebsd-arm64`), built on FreeBSD 14.5 (#310).

### Python (`iroh`)

**`uniffi_set_event_loop` is renamed to `uniffi_set_default_event_loop`.**

```python
# 1.x
iroh.iroh_ffi.uniffi_set_event_loop(asyncio.get_running_loop())

# 2.0
iroh.iroh_ffi.uniffi_set_default_event_loop(asyncio.get_running_loop())
```

Async calls now run on the calling thread's event loop. Async callbacks run on
the loop set here, because Rust invokes them from its own threads. Keep the
call if you implement any callback trait, such as `ProtocolHandler` or a watch
callback.

**New platform:** musllinux wheels for x86_64 and aarch64, for Alpine and
other musl-based distributions (#297).

### Kotlin / JVM and Android (`computer.iroh:iroh`, `computer.iroh:iroh-android`)

Besides the changes for [every language](#every-language):

**`EndpointOptions` has two new fields before `protocols`:**
`minRelayProtocolVersion` and `keyExchange` (#328, #329). A call that passes
`protocols` by position no longer compiles. Pass it by name:

```kotlin
EndpointOptions(preset = presetN0(), protocols = mapOf(alpn to creator))
```

- **Android:** the AAR now depends on JNA 5.17.0, whose native libraries are
  aligned to 16 KiB pages on every ABI. Google Play requires that for apps
  targeting Android 15 and newer. `minSdk` stays at 24.
- **JVM:** objects are now freed through JNA's cleaner thread instead of
  `java.lang.ref.Cleaner`. This keeps one generated binding working on
  Android 7 (API 24). It doesn't change how you use the API.

### Swift (`IrohLib`)

No source changes beyond [every language](#every-language).

- **Integrating the xcframework without SwiftPM (iOS):** link `libresolv`.
  The Rust core reads DNS servers through it on iOS. SwiftPM users get this
  from `Package.swift` automatically.

### C static libraries (`libiroh-<target>` release archives)

These export UniFFI's internal C ABI, which changed with UniFFI 0.33. There is
no stable C API. Rebuild anything that links them against the 2.0 archives.

### Performance

These are loopback numbers: both endpoints run in one process, so they measure
the cost of the bindings rather than the network. For the uniffi bindings, the
Before column is uniffi 0.31 on the same iroh version, so the difference shows
the effect of the uniffi upgrade alone. Measured with the cross-language
bench from #324 (`bench/`) on an Apple M-series Mac, median of 3, with
release builds.

| Binding | Scenario | Before | 2.0 |
|---|---|---|---|
| Python | 128 MiB upload, 64 KiB writes | 11 MiB/s | **169 MiB/s** |
| Python | 16 MiB upload, 1 KiB writes | 7.6 MiB/s | **18 MiB/s** |
| Kotlin | 16 MiB upload, 1 KiB writes | 56 MiB/s | **107 MiB/s** |
| Kotlin | 64-byte request/response | 195 µs | **113 µs** |
| Kotlin | 128 MiB upload, 64 KiB writes | 178 MiB/s | 180 MiB/s |
| Swift | all scenarios | ≈ 190 MiB/s, 60 µs | unchanged |

- **Python:** sending is much faster. 1.x copied outgoing bytes into Rust one
  byte at a time (#311). UniFFI 0.33 does it in a single copy.
- **Kotlin:** cheaper per call, from UniFFI 0.33 no longer allocating a JNA
  `Structure` for every call's status. Large transfers are unchanged.
- **JavaScript:** much faster on large transfers, because bytes no longer go
  through `number[]`. A 256 MiB upload in 64 KiB writes measured 9 → 64 MB/s on
  node and 44 → 75 MB/s on bun (#282, measured on its predecessor #317, x86_64
Linux).
- **Swift and the Rust core:** unchanged. Swift was already at the Rust
  ceiling.
