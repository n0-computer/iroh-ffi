import { test, suite } from 'node:test'
import assert from 'node:assert'

import pkg from '../index.js'
const { Endpoint, EndpointTicket, KeyExchange, RelayMode, RelayProtocolVersion, presetMinimal } = pkg

const ALPN = Buffer.from('iroh-ffi/test/0', 'utf8')

// A "preset" in JS is any function that configures an EndpointBuilder.
async function bindMinimal() {
  const b = Endpoint.builder()
  presetMinimal(b)
  return await b.bind()
}

async function bindServer() {
  const b = Endpoint.builder()
  b.applyN0()
  b.alpns([ALPN])
  b.relayMode(RelayMode.disabled())
  return await b.bind()
}

async function bindClient() {
  const b = Endpoint.builder()
  b.applyN0()
  b.relayMode(RelayMode.disabled())
  return await b.bind()
}

suite('endpoint', () => {
  test('builder + preset: id, addr, sockets, secretKey, close', async () => {
    const ep = await bindMinimal()
    const id = ep.id()
    assert.ok(id.toString().length > 0)

    const addr = ep.addr()
    assert.ok(addr.id().equals(id))

    assert.ok(ep.boundSockets().length > 0)
    assert.deepEqual(ep.secretKey().public().toBytes(), id.toBytes())

    await ep.close()
    assert.ok(ep.isClosed())
  })

  test('builder.bind() consumes — second call errors', async () => {
    const b = Endpoint.builder()
    presetMinimal(b)
    const ep = await b.bind()
    await ep.close()
    await assert.rejects(() => b.bind(), /already consumed/)
  })

  test('custom preset function', async () => {
    // A user-defined preset is just a function over the builder.
    const myPreset = (b) => {
      b.applyMinimal()
      b.alpns([ALPN])
    }
    const b = Endpoint.builder()
    myPreset(b)
    const ep = await b.bind()
    assert.ok(ep.id().toString().length > 0)
    await ep.close()
  })

  test('endpoint ticket round trip', async () => {
    const ep = await bindMinimal()
    const addr = ep.addr()

    const ticket = EndpointTicket.fromAddr(addr)
    const str = ticket.toString()
    assert.ok(str.startsWith('endpoint'))

    const parsed = EndpointTicket.fromString(str)
    assert.ok(parsed.endpointAddr().id().equals(addr.id()))

    await ep.close()
  })

  test('endpoint ticket rejects garbage', () => {
    assert.throws(() => EndpointTicket.fromString('not-a-ticket'))
  })

  test('connect / echo / datagram round trip', async () => {
    const server = await bindServer()
    const serverAddr = server.addr()
    const serverId = server.id()

    const serverTask = (async () => {
      const incoming = await server.acceptNext()
      assert.ok(incoming)
      const accepting = await incoming.accept()
      const conn = await accepting.connect()
      assert.ok(conn.alpn() instanceof Uint8Array)
      assert.deepEqual(conn.alpn(), new Uint8Array(ALPN))
      const bi = await conn.acceptBi()
      const recv = bi.recv
      const send = bi.send
      const msg = await recv.readToEnd(64)
      await send.writeAll(msg)
      await send.finish()
      const dg = await conn.readDatagram()
      conn.sendDatagram(dg)
      await conn.closed()
    })()

    const client = await bindClient()
    const conn = await client.connect(serverAddr, ALPN)
    assert.ok(conn.remoteId().equals(serverId))
    assert.ok(conn.paths().length > 0)

    const bi = await conn.openBi()
    await bi.send.writeAll(Buffer.from('hello iroh'))
    await bi.send.finish()
    const echoed = await bi.recv.readToEnd(64)
    assert.ok(echoed instanceof Uint8Array)
    assert.equal(Buffer.from(echoed).toString('utf8'), 'hello iroh')

    conn.sendDatagram(Buffer.from('ping'))
    const pong = await conn.readDatagram()
    assert.ok(pong instanceof Uint8Array)
    assert.equal(Buffer.from(pong).toString('utf8'), 'ping')

    const stats = conn.stats()
    assert.ok(stats.udpTxDatagrams > 0)

    conn.close(0n, Buffer.from('bye'))
    await serverTask
    await client.close()
    await server.close()
  })

  // Regression: stopped() must not hold the stream lock across its await.
  test('SendStream.stopped() does not block concurrent writeAll', async () => {
    const server = await bindServer()
    const serverAddr = server.addr()
    const serverTask = (async () => {
      const incoming = await server.acceptNext()
      const conn = await (await incoming.accept()).connect()
      const bi = await conn.acceptBi()
      await bi.recv.readToEnd(64)
      await bi.send.finish()
      await conn.closed()
    })()

    const client = await bindClient()
    const conn = await client.connect(serverAddr, ALPN)
    const bi = await conn.openBi()

    const stoppedTask = bi.send.stopped()
    const t0 = Date.now()
    await bi.send.writeAll(Buffer.from('race'))
    const elapsed = Date.now() - t0
    assert.ok(elapsed < 1000, `writeAll took ${elapsed}ms — likely blocked behind stopped()`)
    await bi.send.finish()

    // Let both sides drain.
    await stoppedTask
    conn.close(0n, Buffer.from('bye'))
    await serverTask
    await client.close()
    await server.close()
  })

  // Regression: stop() and reset() must not wait for I/O that waits on the peer.
  test('stop() and reset() interrupt a pending read and write', async () => {
    const server = await bindServer()
    const serverAddr = server.addr()
    // Accepts the stream, then neither reads nor writes until the client ends it.
    const serverTask = (async () => {
      const incoming = await server.acceptNext()
      const conn = await (await incoming.accept()).connect()
      const bi = await conn.acceptBi()
      const codes = [await bi.send.stopped(), await bi.recv.receivedReset()]
      conn.close(0n, Buffer.from('bye'))
      return codes
    })()

    const client = await bindClient()
    const conn = await client.connect(serverAddr, ALPN)
    const bi = await conn.openBi()
    // More than the peer's receive window, so the write waits for the peer to read.
    const write = assert.rejects(bi.send.writeAll(new Uint8Array(64 << 20)), /ClosedStream/)
    const read = assert.rejects(bi.recv.read(64), /ClosedStream/)
    await new Promise((resolve) => setTimeout(resolve, 200))

    // Closing the connection ends the pending I/O, so a regression fails instead of hanging.
    const watchdog = setTimeout(() => conn.close(1n, Buffer.from('timed out')), 5000)
    const t0 = Date.now()
    await bi.recv.stop(7n)
    await bi.send.reset(8n)
    const elapsed = Date.now() - t0
    clearTimeout(watchdog)
    assert.ok(elapsed < 1000, `stop and reset took ${elapsed}ms — likely blocked behind pending I/O`)
    await read
    await write

    assert.deepEqual(await serverTask, [7, 8])
    await client.close()
    await server.close()
  })

  // Regression: watch* must not panic ("no reactor running") on the napi thread.
  test('endpoint watch* registers and stops without panic', async () => {
    const ep = await bindMinimal()
    const h1 = ep.watchAddr(() => {})
    const h2 = ep.watchHomeRelay(() => {})
    await h1.stop()
    await h2.stop()
    await ep.close()
  })

  test('homeRelayStatus is empty without relays', async () => {
    const ep = await bindMinimal()
    assert.deepStrictEqual(ep.homeRelayStatus(), [])
    await ep.close()
  })

  test('endpoint binds with a minimum relay protocol version', async () => {
    const b = Endpoint.builder()
    presetMinimal(b)
    b.minRelayProtocolVersion(RelayProtocolVersion.V3)
    const ep = await b.bind()
    await ep.close()
  })

  test('endpoint binds with post-quantum key exchange required', async () => {
    const b = Endpoint.builder()
    b.keyExchange(KeyExchange.RequirePostQuantum)
    presetMinimal(b)
    const ep = await b.bind()
    await ep.close()
  })

  test('Endpoint.bind takes the key exchange option', async () => {
    const ep = await Endpoint.bind({ keyExchange: KeyExchange.RequirePostQuantum }, RelayMode.disabled())
    await ep.close()
  })

  test('networkChange resolves on a bound endpoint', async () => {
    const ep = await bindMinimal()
    await ep.networkChange()
    await ep.close()
  })

  test('connection watch* registers and stops without panic', async () => {
    const server = await bindServer()
    const serverAddr = server.addr()
    const serverTask = (async () => {
      const incoming = await server.acceptNext()
      const conn = await (await incoming.accept()).connect()
      await conn.closed()
    })()

    const client = await bindClient()
    const conn = await client.connect(serverAddr, ALPN)
    const h1 = conn.watchPaths(() => {})
    const h2 = conn.watchPathEvents(() => {})
    await h1.stop()
    await h2.stop()

    conn.close(0n, Buffer.from('bye'))
    await serverTask
    await client.close()
    await server.close()
  })

  test('unidirectional stream', async () => {
    const server = await bindServer()
    const serverAddr = server.addr()

    const serverTask = (async () => {
      const incoming = await server.acceptNext()
      const conn = await (await incoming.accept()).connect()
      const recv = await conn.acceptUni()
      const msg = await recv.readToEnd(32)
      assert.equal(Buffer.from(msg).toString('utf8'), 'unidirectional')
    })()

    const client = await bindClient()
    const conn = await client.connect(serverAddr, ALPN)
    const send = await conn.openUni()
    await send.writeAll(Buffer.from('unidirectional'))
    await send.finish()

    await serverTask
    await client.close()
    await server.close()
  })
})
