// Throughput benchmark for the JS binding. Scenarios and output format are
// described in bench/README.md; every language implements the same ones.
//
//   cd iroh-js && yarn build && cd .. && node bench/throughput.mjs
import pkg from '../iroh-js/index.js'
const { Endpoint, RelayMode } = pkg

const ALPN = Buffer.from('iroh-ffi/bench/0')
const MiB = 1024 * 1024
const env = (k, d) => Number(process.env[k] ?? d)
const BULK_MB = env('BENCH_BULK_MB', 128)
const SMALL_MB = env('BENCH_SMALL_MB', 16)
const RPC_N = env('BENCH_RPC', 1000)
const RUNS = env('BENCH_RUNS', 3)
const READ_SIZE = 64 * 1024
const LANG = process.env.BENCH_LANG ?? `js-${typeof Bun !== 'undefined' ? 'bun' : 'node'}`

async function bind(server) {
  // Hermetic: no address lookup, relays or net probes, and sockets only on
  // loopback (binding both families replaces iroh's 0.0.0.0 and [::]
  // defaults). The client gets the server's full address, so nothing is
  // looked up.
  const b = Endpoint.builder()
  b.applyMinimal()
  if (server) b.alpns([ALPN])
  b.relayMode(RelayMode.disabled())
  b.bindAddr('127.0.0.1:0')
  b.bindAddr('[::1]:0')
  return await b.bind()
}

// Server side of a one-way transfer: drain one uni stream.
async function drain(conn) {
  const recv = await conn.acceptUni()
  let n = 0
  for (;;) {
    const chunk = await recv.read(READ_SIZE)
    if (chunk.length === 0) return n
    n += chunk.length
  }
}

async function upload(conn, total, chunkSize) {
  const chunk = Buffer.alloc(chunkSize, 0xab)
  const send = await conn.openUni()
  for (let sent = 0; sent < total; sent += chunkSize) await send.writeAll(chunk)
  await send.finish()
}

async function rpcServer(conn, n) {
  for (let i = 0; i < n; i++) {
    const bi = await conn.acceptBi()
    const req = await bi.recv.readToEnd(1024)
    await bi.send.writeAll(req)
    await bi.send.finish()
  }
}

async function rpcClient(conn, n) {
  const req = Buffer.alloc(64, 0xcd)
  for (let i = 0; i < n; i++) {
    const bi = await conn.openBi()
    await bi.send.writeAll(req)
    await bi.send.finish()
    const resp = await bi.recv.readToEnd(1024)
    if (resp.length !== req.length) throw new Error('short rpc response')
  }
}

async function measure(fn) {
  const cpu0 = process.cpuUsage()
  const t0 = process.hrtime.bigint()
  await fn()
  const secs = Number(process.hrtime.bigint() - t0) / 1e9
  const cpu = process.cpuUsage(cpu0)
  return { secs, cpu: (cpu.user + cpu.system) / 1e6 }
}

const median = (xs) => [...xs].sort((a, b) => a - b)[Math.floor(xs.length / 2)]

function report(scenario, runs, bytes, ops) {
  const secs = median(runs.map((r) => r.secs))
  const cpu = median(runs.map((r) => r.cpu))
  const out = { lang: LANG, scenario, runs: runs.length, bytes, ops, secs, cpu_s: cpu }
  if (bytes) out.mb_s = bytes / MiB / secs
  if (ops) out.us_per_op = (secs / ops) * 1e6
  console.log(JSON.stringify(out))
}

const server = await bind(true)
const client = await bind(false)
const serverConnP = (async () => (await (await server.acceptNext()).accept()).connect())()
const serverAddr = server.addr()
const isLoopback = (a) => a.startsWith('127.0.0.1:') || a.startsWith('[::1]:')
if (!serverAddr.directAddresses().every(isLoopback))
  throw new Error(`bench must stay on loopback: ${serverAddr.directAddresses()}`)
const clientConn = await client.connect(serverAddr, ALPN)
const serverConn = await serverConnP

async function transfer(total, chunkSize) {
  const [got] = await Promise.all([drain(serverConn), upload(clientConn, total, chunkSize)])
  if (got !== total) throw new Error(`received ${got} of ${total} bytes`)
}

// Warm up: congestion window, JIT, allocator.
await transfer(16 * MiB, 64 * 1024)

for (const [name, mb, chunk] of [
  ['bulk-64k', BULK_MB, 64 * 1024],
  ['small-1k', SMALL_MB, 1024],
]) {
  const total = mb * MiB
  const runs = []
  for (let i = 0; i < RUNS; i++) runs.push(await measure(() => transfer(total, chunk)))
  report(name, runs, total, total / chunk)
}

{
  const runs = []
  for (let i = 0; i < RUNS; i++)
    runs.push(await measure(() => Promise.all([rpcServer(serverConn, RPC_N), rpcClient(clientConn, RPC_N)])))
  report('rpc-64b', runs, 0, RPC_N)
}

clientConn.close(0n, Buffer.from('done'))
await client.close()
await server.close()
