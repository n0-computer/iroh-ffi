# Tests that correspond to the `src/endpoint.rs` rust api.
import asyncio

import pytest

import iroh
from iroh import Endpoint, EndpointBuilder, EndpointOptions, EndpointTicket, KeyExchange, RelayMode, RelayProtocolVersion, preset_minimal, preset_n0

ALPN = b"iroh-ffi/test/0"


class CustomPreset(iroh.Preset):
    """A user-implemented Preset: minimal baseline + a custom ALPN."""

    def apply(self, builder):
        builder.apply_minimal()
        builder.alpns([b"custom/preset/1"])


async def test_custom_preset():
    ep = await Endpoint.bind(EndpointOptions(preset=CustomPreset()))
    assert len(ep.bound_sockets()) > 0
    await ep.close()


async def test_builder_bind():
    builder = EndpointBuilder()
    builder.apply_minimal()
    ep = await builder.bind()
    assert len(ep.bound_sockets()) > 0
    await ep.close()


async def test_builder_bind_consumes():
    builder = EndpointBuilder()
    builder.apply_minimal()
    ep = await builder.bind()
    await ep.close()
    with pytest.raises(Exception) as exc_info:
        await builder.bind()
    assert "already consumed" in repr(exc_info.value)


async def test_bind_lifecycle():
    ep = await Endpoint.bind(EndpointOptions(preset=preset_minimal()))
    id_ = ep.id()
    assert len(str(id_)) > 0
    assert ep.addr().id() == id_
    assert len(ep.bound_sockets()) > 0
    assert ep.secret_key().public().to_bytes() == id_.to_bytes()
    await ep.close()
    assert ep.is_closed()


async def test_endpoint_ticket_roundtrip():
    ep = await Endpoint.bind(EndpointOptions(preset=preset_minimal()))
    addr = ep.addr()
    ticket = EndpointTicket.from_addr(addr)
    s = str(ticket)
    assert s.startswith("endpoint")
    parsed = EndpointTicket.from_string(s)
    assert parsed.endpoint_addr().id() == addr.id()
    await ep.close()


def test_endpoint_ticket_rejects_garbage():
    with pytest.raises(Exception):
        EndpointTicket.from_string("not-a-ticket")


async def test_connect_echo_roundtrip():
    server = await Endpoint.bind(
        EndpointOptions(
            preset=preset_n0(),
            alpns=[ALPN],
            relay_mode=RelayMode.disabled(),
        )
    )
    server_addr = server.addr()
    server_id = server.id()

    async def serve():
        incoming = await server.accept_next()
        assert incoming is not None
        accepting = await incoming.accept()
        conn = await accepting.connect()
        assert conn.alpn() == ALPN
        bi = await conn.accept_bi()
        recv = bi.recv()
        send = bi.send()
        msg = await recv.read_to_end(64)
        await send.write_all(msg)
        await send.finish()
        dg = await conn.read_datagram()
        conn.send_datagram(dg)
        await conn.closed()

    server_task = asyncio.create_task(serve())

    client = await Endpoint.bind(
        EndpointOptions(preset=preset_n0(), relay_mode=RelayMode.disabled())
    )
    conn = await client.connect(server_addr, ALPN)
    assert conn.remote_id() == server_id
    assert len(conn.paths()) > 0

    bi = await conn.open_bi()
    send = bi.send()
    recv = bi.recv()
    await send.write_all(b"hello iroh")
    await send.finish()
    echoed = await recv.read_to_end(64)
    assert echoed == b"hello iroh"

    conn.send_datagram(b"ping")
    pong = await conn.read_datagram()
    assert pong == b"ping"

    stats = conn.stats()
    assert stats.udp_tx_datagrams > 0

    conn.close(0, b"bye")
    await server_task
    await client.close()
    await server.close()


# Regression: stopped() must not hold the stream lock across its await.
async def test_send_stream_stopped_does_not_block_write_all():
    server = await Endpoint.bind(
        EndpointOptions(
            preset=preset_n0(),
            alpns=[ALPN],
            relay_mode=RelayMode.disabled(),
        )
    )
    server_addr = server.addr()

    async def serve():
        incoming = await server.accept_next()
        conn = await (await incoming.accept()).connect()
        bi = await conn.accept_bi()
        await bi.recv().read_to_end(64)
        await bi.send().finish()
        await conn.closed()

    server_task = asyncio.create_task(serve())

    client = await Endpoint.bind(
        EndpointOptions(preset=preset_n0(), relay_mode=RelayMode.disabled())
    )
    conn = await client.connect(server_addr, ALPN)
    bi = await conn.open_bi()
    send = bi.send()

    stopped_task = asyncio.create_task(send.stopped())
    await asyncio.wait_for(send.write_all(b"race"), timeout=1.0)
    await send.finish()

    await stopped_task
    conn.close(0, b"bye")
    await server_task
    await client.close()
    await server.close()


# Regression: stop() and reset() must not wait for I/O that waits on the peer.
async def test_stop_and_reset_interrupt_pending_io():
    server = await Endpoint.bind(
        EndpointOptions(preset=preset_n0(), alpns=[ALPN], relay_mode=RelayMode.disabled())
    )
    server_addr = server.addr()

    # Accepts the stream, then neither reads nor writes until the client ends it.
    async def server_side():
        incoming = await server.accept_next()
        conn = await (await incoming.accept()).connect()
        bi = await conn.accept_bi()
        codes = (await bi.send().stopped(), await bi.recv().received_reset())
        conn.close(0, b"bye")
        return codes

    server_task = asyncio.create_task(server_side())

    client = await Endpoint.bind(EndpointOptions(preset=preset_n0(), relay_mode=RelayMode.disabled()))
    conn = await client.connect(server_addr, ALPN)
    bi = await conn.open_bi()
    # More than the peer's receive window, so the write waits for the peer to read.
    write = asyncio.create_task(bi.send().write_all(bytes(64 << 20)))
    read = asyncio.create_task(bi.recv().read(64))
    await asyncio.sleep(0.2)
    assert not write.done() and not read.done()

    await asyncio.wait_for(bi.recv().stop(7), timeout=1.0)
    await asyncio.wait_for(bi.send().reset(8), timeout=1.0)
    for pending in (read, write):
        with pytest.raises(iroh.IrohError):
            await pending

    assert await server_task == (7, 8)
    await client.close()
    await server.close()

# Regression: watch_* must not panic ("no reactor running") on the caller's thread.
class _NoopAddrCb(iroh.AddrChangeCallback):
    async def on_change(self, addr):
        pass


class _NoopHomeRelayCb(iroh.HomeRelayCallback):
    async def on_change(self, statuses):
        pass


class _NoopPathChangeCb(iroh.PathChangeCallback):
    async def on_change(self, paths):
        pass


class _NoopPathEventCb(iroh.PathEventCallback):
    async def on_event(self, event):
        pass


async def test_endpoint_watch_apis_no_panic():
    ep = await Endpoint.bind(EndpointOptions(preset=preset_minimal()))
    h1 = ep.watch_addr(_NoopAddrCb())
    h2 = ep.watch_home_relay(_NoopHomeRelayCb())
    await h1.stop()
    await h2.stop()
    await ep.close()


async def test_endpoint_network_change():
    ep = await Endpoint.bind(EndpointOptions(preset=preset_minimal()))
    await ep.network_change()
    await ep.close()


async def test_connection_watch_apis_no_panic():
    server = await Endpoint.bind(
        EndpointOptions(
            preset=preset_n0(),
            alpns=[ALPN],
            relay_mode=RelayMode.disabled(),
        )
    )
    server_addr = server.addr()

    async def serve():
        incoming = await server.accept_next()
        conn = await (await incoming.accept()).connect()
        await conn.closed()

    server_task = asyncio.create_task(serve())

    client = await Endpoint.bind(
        EndpointOptions(preset=preset_n0(), relay_mode=RelayMode.disabled())
    )
    conn = await client.connect(server_addr, ALPN)
    h1 = conn.watch_paths(_NoopPathChangeCb())
    h2 = conn.watch_path_events(_NoopPathEventCb())
    await h1.stop()
    await h2.stop()

    conn.close(0, b"bye")
    await server_task
    await client.close()
    await server.close()


async def test_uni_stream():
    server = await Endpoint.bind(
        EndpointOptions(
            preset=preset_n0(),
            alpns=[ALPN],
            relay_mode=RelayMode.disabled(),
        )
    )
    server_addr = server.addr()

    async def serve():
        incoming = await server.accept_next()
        conn = await (await incoming.accept()).connect()
        recv = await conn.accept_uni()
        msg = await recv.read_to_end(32)
        assert msg == b"unidirectional"

    server_task = asyncio.create_task(serve())

    client = await Endpoint.bind(
        EndpointOptions(preset=preset_n0(), relay_mode=RelayMode.disabled())
    )
    conn = await client.connect(server_addr, ALPN)
    send = await conn.open_uni()
    await send.write_all(b"unidirectional")
    await send.finish()

    await server_task
    await client.close()
    await server.close()


async def test_endpoint_min_relay_protocol_version():
    ep = await Endpoint.bind(
        EndpointOptions(preset=preset_minimal(), min_relay_protocol_version=RelayProtocolVersion.V3)
    )
    await ep.close()


async def test_endpoint_require_post_quantum():
    ep = await Endpoint.bind(
        EndpointOptions(preset=preset_minimal(), key_exchange=KeyExchange.REQUIRE_POST_QUANTUM)
    )
    await ep.close()


async def test_endpoint_builder_min_relay_protocol_version():
    builder = EndpointBuilder()
    builder.apply_minimal()
    builder.min_relay_protocol_version(RelayProtocolVersion.V3)
    ep = await builder.bind()
    await ep.close()


async def test_endpoint_home_relay_status_without_relays():
    ep = await Endpoint.bind(EndpointOptions(preset=preset_minimal()))
    assert ep.home_relay_status() == []
    await ep.close()


async def test_endpoint_builder_require_post_quantum():
    builder = EndpointBuilder()
    builder.key_exchange(KeyExchange.REQUIRE_POST_QUANTUM)
    builder.apply_minimal()
    ep = await builder.bind()
    await ep.close()
