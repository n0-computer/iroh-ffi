// Throughput benchmark for the Swift binding. Scenarios and output format are
// described in bench/README.md; every language implements the same ones.
//
// Built by bench/swift/run.sh, which compiles this file together with the
// generated binding (so there is no `import Iroh` here).
import Foundation

let ALPN = Data("iroh-ffi/bench/0".utf8)
let MiB = 1024 * 1024
func envInt(_ k: String, _ d: Int) -> Int { ProcessInfo.processInfo.environment[k].flatMap(Int.init) ?? d }
let BULK_MB = envInt("BENCH_BULK_MB", 128)
let SMALL_MB = envInt("BENCH_SMALL_MB", 16)
let RPC_N = envInt("BENCH_RPC", 1000)
let RUNS = envInt("BENCH_RUNS", 3)
let READ_SIZE: UInt32 = 64 * 1024
let LANG = ProcessInfo.processInfo.environment["BENCH_LANG"] ?? "swift"

// Hermetic: no address lookup, relays or net probes, and sockets only on
// loopback (binding both families replaces iroh's 0.0.0.0 and [::]
// defaults). The client gets the server's full address, so nothing is
// looked up.
func bind(_ server: Bool) async throws -> Endpoint {
    let b = EndpointBuilder()
    b.applyMinimal()
    if server { b.alpns(alpns: [ALPN]) }
    b.relayMode(mode: RelayMode.disabled())
    try b.bindAddr(addr: "127.0.0.1:0")
    try b.bindAddr(addr: "[::1]:0")
    return try await b.bind()
}

func drain(_ conn: Connection) async throws -> Int {
    let recv = try await conn.acceptUni()
    var n = 0
    while true {
        let chunk = try await recv.read(sizeLimit: READ_SIZE)
        if chunk.isEmpty { return n }
        n += chunk.count
    }
}

func upload(_ conn: Connection, _ total: Int, _ chunkSize: Int) async throws {
    let chunk = Data(repeating: 0xab, count: chunkSize)
    let send = try await conn.openUni()
    var sent = 0
    while sent < total {
        try await send.writeAll(buf: chunk)
        sent += chunkSize
    }
    try await send.finish()
}

func rpcServer(_ conn: Connection, _ n: Int) async throws {
    for _ in 0..<n {
        let bi = try await conn.acceptBi()
        let req = try await bi.recv().readToEnd(sizeLimit: 1024)
        let send = bi.send()
        try await send.writeAll(buf: req)
        try await send.finish()
    }
}

func rpcClient(_ conn: Connection, _ n: Int) async throws {
    let req = Data(repeating: 0xcd, count: 64)
    for _ in 0..<n {
        let bi = try await conn.openBi()
        let send = bi.send()
        try await send.writeAll(buf: req)
        try await send.finish()
        let resp = try await bi.recv().readToEnd(sizeLimit: 1024)
        precondition(resp.count == req.count, "short rpc response")
    }
}

func cpuSeconds() -> Double {
    var u = rusage()
    getrusage(RUSAGE_SELF, &u)
    func s(_ t: timeval) -> Double { Double(t.tv_sec) + Double(t.tv_usec) / 1e6 }
    return s(u.ru_utime) + s(u.ru_stime)
}

func measure(_ body: () async throws -> Void) async throws -> (Double, Double) {
    let cpu0 = cpuSeconds()
    let t0 = DispatchTime.now().uptimeNanoseconds
    try await body()
    let secs = Double(DispatchTime.now().uptimeNanoseconds - t0) / 1e9
    return (secs, cpuSeconds() - cpu0)
}

func report(_ scenario: String, _ runs: [(Double, Double)], _ bytes: Int, _ ops: Int) {
    let secs = runs.map { $0.0 }.sorted()[runs.count / 2]
    let cpu = runs.map { $0.1 }.sorted()[runs.count / 2]
    var out: [String: Any] = ["lang": LANG, "scenario": scenario, "runs": runs.count,
                              "bytes": bytes, "ops": ops, "secs": secs, "cpu_s": cpu]
    if bytes > 0 { out["mb_s"] = Double(bytes) / Double(MiB) / secs }
    if ops > 0 { out["us_per_op"] = secs / Double(ops) * 1e6 }
    let json = try! JSONSerialization.data(withJSONObject: out, options: [.sortedKeys])
    print(String(decoding: json, as: UTF8.self))
    fflush(stdout)
}

@main
struct Bench {
    static func main() async throws {
        let server = try await bind(true)
        let client = try await bind(false)
        let accept = Task { try await server.acceptNext()!.accept().connect() }
        let serverAddr = server.addr()
        precondition(serverAddr.directAddresses().allSatisfy { $0.hasPrefix("127.0.0.1:") || $0.hasPrefix("[::1]:") },
                     "bench must stay on loopback: \(serverAddr.directAddresses())")
        let clientConn = try await client.connect(addr: serverAddr, alpn: ALPN)
        let serverConn = try await accept.value

        func transfer(_ total: Int, _ chunkSize: Int) async throws {
            async let got = drain(serverConn)
            try await upload(clientConn, total, chunkSize)
            let n = try await got
            precondition(n == total, "received \(n) of \(total) bytes")
        }

        try await transfer(16 * MiB, 64 * 1024) // warm up

        for (name, mb, chunk) in [("bulk-64k", BULK_MB, 64 * 1024), ("small-1k", SMALL_MB, 1024)] {
            let total = mb * MiB
            var runs: [(Double, Double)] = []
            for _ in 0..<RUNS { runs.append(try await measure { try await transfer(total, chunk) }) }
            report(name, runs, total, total / chunk)
        }

        var runs: [(Double, Double)] = []
        for _ in 0..<RUNS {
            runs.append(try await measure {
                async let s: Void = rpcServer(serverConn, RPC_N)
                try await rpcClient(clientConn, RPC_N)
                try await s
            })
        }
        report("rpc-64b", runs, 0, RPC_N)

        try clientConn.close(errorCode: 0, reason: Data("done".utf8))
        try await client.close()
        try await server.close()
    }
}
