package computer.iroh

// Throughput benchmark for the Kotlin binding. Scenarios and output format
// are described in bench/README.md; every language implements the same ones.
//
// Skipped unless IROH_BENCH=1, so it never runs in the normal test suite:
//   IROH_BENCH=1 ./gradlew :lib:test --tests computer.iroh.ThroughputBench
// Results are appended to $IROH_BENCH_OUT if set (Gradle swallows stdout).

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.runBlocking
import org.junit.jupiter.api.Assumptions.assumeTrue
import java.io.File
import java.lang.management.ManagementFactory
import kotlin.test.Test

private val BENCH_ALPN = "iroh-ffi/bench/0".toByteArray()
private const val MIB = 1024 * 1024
private const val READ_SIZE = 65536u

private fun env(k: String, d: Int) = System.getenv(k)?.toIntOrNull() ?: d

class ThroughputBench {
    private val lang = System.getenv("BENCH_LANG") ?: "kotlin"
    private val out = System.getenv("IROH_BENCH_OUT")?.let(::File)

    // Hermetic: no address lookup, relays or net probes, and sockets only on
    // loopback (binding both families replaces iroh's 0.0.0.0 and [::]
    // defaults). The client gets the server's full address, so nothing is
    // looked up.
    private suspend fun bind(server: Boolean): Endpoint {
        val b = EndpointBuilder()
        b.applyMinimal()
        if (server) b.alpns(listOf(BENCH_ALPN))
        b.relayMode(RelayMode.disabled())
        b.bindAddr("127.0.0.1:0")
        b.bindAddr("[::1]:0")
        return b.bind()
    }

    private suspend fun drain(conn: Connection): Long {
        val recv = conn.acceptUni()
        var n = 0L
        while (true) {
            val chunk = recv.read(READ_SIZE)
            if (chunk.isEmpty()) return n
            n += chunk.size
        }
    }

    private suspend fun upload(conn: Connection, total: Long, chunkSize: Int) {
        val chunk = ByteArray(chunkSize) { 0xab.toByte() }
        val send = conn.openUni()
        var sent = 0L
        while (sent < total) {
            send.writeAll(chunk)
            sent += chunkSize
        }
        send.finish()
    }

    private suspend fun rpcServer(conn: Connection, n: Int) {
        repeat(n) {
            val bi = conn.acceptBi()
            val req = bi.recv().readToEnd(1024u)
            val send = bi.send()
            send.writeAll(req)
            send.finish()
        }
    }

    private suspend fun rpcClient(conn: Connection, n: Int) {
        val req = ByteArray(64) { 0xcd.toByte() }
        repeat(n) {
            val bi = conn.openBi()
            val send = bi.send()
            send.writeAll(req)
            send.finish()
            val resp = bi.recv().readToEnd(1024u)
            check(resp.size == req.size) { "short rpc response" }
        }
    }

    private fun cpuSeconds(): Double {
        val os = ManagementFactory.getOperatingSystemMXBean() as com.sun.management.OperatingSystemMXBean
        return os.processCpuTime / 1e9
    }

    private suspend fun measure(body: suspend () -> Unit): Pair<Double, Double> {
        val cpu0 = cpuSeconds()
        val t0 = System.nanoTime()
        body()
        return (System.nanoTime() - t0) / 1e9 to cpuSeconds() - cpu0
    }

    private fun report(scenario: String, runs: List<Pair<Double, Double>>, bytes: Long, ops: Long) {
        val secs = runs.map { it.first }.sorted()[runs.size / 2]
        val cpu = runs.map { it.second }.sorted()[runs.size / 2]
        val sb = StringBuilder(
            """{"lang":"$lang","scenario":"$scenario","runs":${runs.size},"bytes":$bytes,"ops":$ops,"secs":$secs,"cpu_s":$cpu""",
        )
        if (bytes > 0) sb.append(""","mb_s":${bytes.toDouble() / MIB / secs}""")
        if (ops > 0) sb.append(""","us_per_op":${secs / ops * 1e6}""")
        sb.append("}")
        println(sb)
        out?.appendText("$sb\n")
    }

    @Test fun throughput() {
        assumeTrue(System.getenv("IROH_BENCH") == "1", "set IROH_BENCH=1 to run")
        val bulkMb = env("BENCH_BULK_MB", 128)
        val smallMb = env("BENCH_SMALL_MB", 16)
        val rpcN = env("BENCH_RPC", 1000)
        val runs = env("BENCH_RUNS", 3)

        runBlocking(Dispatchers.Default) {
            val server = bind(true)
            val client = bind(false)
            val accept = async { server.acceptNext()!!.accept().connect() }
            val serverAddr = server.addr()
            check(serverAddr.directAddresses().all { it.startsWith("127.0.0.1:") || it.startsWith("[::1]:") }) {
                "bench must stay on loopback: ${serverAddr.directAddresses()}"
            }
            val clientConn = client.connect(serverAddr, BENCH_ALPN)
            val serverConn = accept.await()

            suspend fun transfer(total: Long, chunkSize: Int) {
                val got = async { drain(serverConn) }
                upload(clientConn, total, chunkSize)
                val n = got.await()
                check(n == total) { "received $n of $total bytes" }
            }

            transfer(16L * MIB, 64 * 1024) // warm up

            for ((name, mb, chunk) in listOf(Triple("bulk-64k", bulkMb, 64 * 1024), Triple("small-1k", smallMb, 1024))) {
                val total = mb.toLong() * MIB
                val rs = (0 until runs).map { measure { transfer(total, chunk) } }
                report(name, rs, total, total / chunk)
            }

            val rs = (0 until runs).map {
                measure {
                    listOf(async { rpcServer(serverConn, rpcN) }, async { rpcClient(clientConn, rpcN) }).awaitAll()
                }
            }
            report("rpc-64b", rs, 0, rpcN.toLong())

            clientConn.close(0, "done".toByteArray())
            client.shutdown()
            server.shutdown()
        }
    }
}
