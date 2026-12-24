package computer.iroh

import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertTrue

private val ALPN = "iroh-ffi/test/0".toByteArray()

/** A user-implemented Preset: minimal baseline + a custom ALPN. */
class CustomPreset : Preset {
    override fun apply(builder: EndpointBuilder) {
        builder.applyMinimal()
        builder.alpns(listOf("custom/preset/1".toByteArray()))
    }
}

class EndpointTest {
    @Test fun customPreset() = runBlocking {
        val ep = Endpoint.bind(EndpointOptions(preset = CustomPreset()))
        assert(ep.boundSockets().isNotEmpty())
        ep.shutdown()
    }

    @Test fun builderBind() = runBlocking {
        val builder = EndpointBuilder()
        builder.applyMinimal()
        val ep = builder.bind()
        assert(ep.boundSockets().isNotEmpty())
        ep.shutdown()
    }

    @Test fun builderBindConsumes() = runBlocking {
        val builder = EndpointBuilder()
        builder.applyMinimal()
        val ep = builder.bind()
        ep.shutdown()
        val err = assertFailsWith<Exception> {
            runBlocking { builder.bind() }
        }
        assert(err.toString().contains("already consumed")) { "got: $err" }
    }

    @Test fun bindLifecycle() = runBlocking {
        val ep = Endpoint.bind(EndpointOptions(preset = presetMinimal()))
        val id = ep.id()
        assert(id.toString().isNotEmpty())
        assert(ep.addr().id() == id)
        assert(ep.boundSockets().isNotEmpty())
        assert(ep.secretKey().public().toBytes() contentEquals id.toBytes())
        ep.shutdown()
        assert(ep.isClosed())
    }

    @Test fun endpointTicketRoundtrip() = runBlocking {
        val ep = Endpoint.bind(EndpointOptions(preset = presetMinimal()))
        val addr = ep.addr()
        val ticket = EndpointTicket.fromAddr(addr)
        val s = ticket.toString()
        assert(s.startsWith("endpoint"))
        val parsed = EndpointTicket.fromString(s)
        assert(parsed.endpointAddr().id() == addr.id())
        ep.shutdown()
    }

    @Test fun endpointTicketRejectsGarbage() {
        assertFailsWith<Exception> {
            EndpointTicket.fromString("not-a-ticket")
        }
    }

    @Test fun connectEchoRoundtrip() = runBlocking {
        val server = Endpoint.bind(
            EndpointOptions(
                preset = presetN0(),
                alpns = listOf(ALPN),
                relayMode = RelayMode.disabled(),
            ),
        )
        val serverAddr = server.addr()
        val serverId = server.id()

        val serverJob = async {
            val incoming = server.acceptNext()!!
            val conn = incoming.accept().connect()
            assert(conn.alpn() contentEquals ALPN)
            val bi = conn.acceptBi()
            val msg = bi.recv().readToEnd(64u)
            bi.send().writeAll(msg)
            bi.send().finish()
            val dg = conn.readDatagram()
            conn.sendDatagram(dg)
            conn.closed()
        }

        val client = Endpoint.bind(
            EndpointOptions(preset = presetN0(), relayMode = RelayMode.disabled()),
        )
        val conn = client.connect(serverAddr, ALPN)
        assert(conn.remoteId() == serverId)
        assert(conn.paths().isNotEmpty())

        val bi = conn.openBi()
        bi.send().writeAll("hello iroh".toByteArray())
        bi.send().finish()
        val echoed = bi.recv().readToEnd(64u)
        assert(String(echoed) == "hello iroh")

        conn.sendDatagram("ping".toByteArray())
        val pong = conn.readDatagram()
        assert(String(pong) == "ping")

        val stats = conn.stats()
        assert(stats.udpTxDatagrams > 0)

        conn.close(0, "bye".toByteArray())
        serverJob.await()
        client.shutdown()
        server.shutdown()
    }

    @Test fun exportKeyingMaterial() = runBlocking {
        val server = Endpoint.bind(
            EndpointOptions(
                preset = presetN0(),
                alpns = listOf(ALPN),
                relayMode = RelayMode.disabled(),
            ),
        )
        val client = Endpoint.bind(
            EndpointOptions(preset = presetN0(), relayMode = RelayMode.disabled()),
        )
        val serverAddr = server.addr()
        val label = "label".toByteArray()
        val context = "context".toByteArray()

        val exported = List(2) {
            val accepted = async { server.acceptNext()!!.accept().connect() }
            val conn = client.connect(serverAddr, ALPN)
            val serverConn = accepted.await()
            val material = conn.exportKeyingMaterial(32u, label, context)
            assertEquals(32, material.size)
            assertTrue(material contentEquals serverConn.exportKeyingMaterial(32u, label, context))
            assertFalse(material contentEquals conn.exportKeyingMaterial(32u, "other label".toByteArray(), context))
            assertFalse(material contentEquals conn.exportKeyingMaterial(32u, label, "other context".toByteArray()))
            for (length in listOf(0u, UInt.MAX_VALUE)) {
                val err = assertFailsWith<IrohException> { conn.exportKeyingMaterial(length, label, context) }
                assertEquals(IrohErrorKind.INVALID_INPUT, err.kind())
            }
            material
        }
        assertFalse(exported[0] contentEquals exported[1])

        client.shutdown()
        server.shutdown()
    }

    // Regression: stopped() must not hold the stream lock across its await.
    @Test fun sendStreamStoppedDoesNotBlockWriteAll() = runBlocking {
        val server = Endpoint.bind(
            EndpointOptions(
                preset = presetN0(),
                alpns = listOf(ALPN),
                relayMode = RelayMode.disabled(),
            ),
        )
        val serverAddr = server.addr()
        val serverJob = async {
            val incoming = server.acceptNext()!!
            val conn = incoming.accept().connect()
            val bi = conn.acceptBi()
            bi.recv().readToEnd(64u)
            bi.send().finish()
            conn.closed()
        }

        val client = Endpoint.bind(
            EndpointOptions(preset = presetN0(), relayMode = RelayMode.disabled()),
        )
        val conn = client.connect(serverAddr, ALPN)
        val bi = conn.openBi()
        val send = bi.send()

        val stoppedJob = async { send.stopped() }
        withTimeout(1_000L) { send.writeAll("race".toByteArray()) }
        send.finish()

        stoppedJob.await()
        conn.close(0, "bye".toByteArray())
        serverJob.await()
        client.shutdown()
        server.shutdown()
    }

    // Regression: watch_* must not panic ("no reactor running") on the caller's thread.
    @Test fun endpointWatchApisNoPanic() = runBlocking {
        val ep = Endpoint.bind(EndpointOptions(preset = presetMinimal()))
        val h1 = ep.watchAddr(object : AddrChangeCallback {
            override suspend fun onChange(addr: EndpointAddr) {}
        })
        val h2 = ep.watchHomeRelay(object : HomeRelayCallback {
            override suspend fun onChange(statuses: List<RelayStatus>) {}
        })
        h1.stop()
        h2.stop()
        ep.shutdown()
    }

    @Test fun endpointHomeRelayStatusWithoutRelays() = runBlocking {
        val ep = Endpoint.bind(EndpointOptions(preset = presetMinimal()))
        assertTrue(ep.homeRelayStatus().isEmpty())
        ep.shutdown()
    }

    @Test fun endpointMinRelayProtocolVersion() = runBlocking {
        val ep = Endpoint.bind(
            EndpointOptions(preset = presetMinimal(), minRelayProtocolVersion = RelayProtocolVersion.V3),
        )
        ep.shutdown()
    }

    @Test fun endpointBuilderMinRelayProtocolVersion() = runBlocking {
        val builder = EndpointBuilder()
        builder.applyMinimal()
        builder.minRelayProtocolVersion(RelayProtocolVersion.V3)
        val ep = builder.bind()
        ep.shutdown()
    }

    @Test fun endpointNetworkChange() = runBlocking {
        val ep = Endpoint.bind(EndpointOptions(preset = presetMinimal()))
        ep.networkChange()
        ep.shutdown()
    }

    @Test fun endpointRequirePostQuantum() = runBlocking {
        val ep = Endpoint.bind(
            EndpointOptions(preset = presetMinimal(), keyExchange = KeyExchange.REQUIRE_POST_QUANTUM),
        )
        ep.shutdown()
    }

    @Test fun endpointBuilderRequirePostQuantum() = runBlocking {
        val builder = EndpointBuilder()
        builder.keyExchange(KeyExchange.REQUIRE_POST_QUANTUM)
        builder.applyMinimal()
        val ep = builder.bind()
        ep.shutdown()
    }

    @Test fun connectionWatchApisNoPanic() = runBlocking {
        val server = Endpoint.bind(
            EndpointOptions(
                preset = presetN0(),
                alpns = listOf(ALPN),
                relayMode = RelayMode.disabled(),
            ),
        )
        val serverAddr = server.addr()
        val serverJob = async {
            val incoming = server.acceptNext()!!
            val conn = incoming.accept().connect()
            conn.closed()
        }

        val client = Endpoint.bind(
            EndpointOptions(preset = presetN0(), relayMode = RelayMode.disabled()),
        )
        val conn = client.connect(serverAddr, ALPN)
        val h1 = conn.watchPaths(object : PathChangeCallback {
            override suspend fun onChange(paths: List<PathSnapshot>) {}
        })
        val h2 = conn.watchPathEvents(object : PathEventCallback {
            override suspend fun onEvent(event: PathEvent) {}
        })
        h1.stop()
        h2.stop()

        conn.close(0, "bye".toByteArray())
        serverJob.await()
        client.shutdown()
        server.shutdown()
    }

    @Test fun uniStream() = runBlocking {
        val server = Endpoint.bind(
            EndpointOptions(
                preset = presetN0(),
                alpns = listOf(ALPN),
                relayMode = RelayMode.disabled(),
            ),
        )
        val serverAddr = server.addr()

        val serverJob = async {
            val incoming = server.acceptNext()!!
            val conn = incoming.accept().connect()
            val recv = conn.acceptUni()
            val msg = recv.readToEnd(32u)
            assert(String(msg) == "unidirectional")
        }

        val client = Endpoint.bind(
            EndpointOptions(preset = presetN0(), relayMode = RelayMode.disabled()),
        )
        val conn = client.connect(serverAddr, ALPN)
        val send = conn.openUni()
        send.writeAll("unidirectional".toByteArray())
        send.finish()

        serverJob.await()
        client.shutdown()
        server.shutdown()
    }
}
