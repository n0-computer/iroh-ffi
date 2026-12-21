# Throughput benchmark for the Python binding. Scenarios and output format are
# described in bench/README.md; every language implements the same ones.
#
#   maturin develop --release && python bench/throughput.py
import asyncio
import json
import os
import time

import iroh
from iroh import EndpointBuilder, RelayMode

ALPN = b"iroh-ffi/bench/0"
MiB = 1024 * 1024
BULK_MB = int(os.environ.get("BENCH_BULK_MB", 128))
SMALL_MB = int(os.environ.get("BENCH_SMALL_MB", 16))
RPC_N = int(os.environ.get("BENCH_RPC", 1000))
RUNS = int(os.environ.get("BENCH_RUNS", 3))
READ_SIZE = 64 * 1024
LANG = os.environ.get("BENCH_LANG", "python")


async def bind(server):
    # Hermetic: no address lookup, relays or net probes, and sockets only on
    # loopback (binding both families replaces iroh's 0.0.0.0 and [::]
    # defaults). The client gets the server's full address, so nothing is
    # looked up.
    b = EndpointBuilder()
    b.apply_minimal()
    if server:
        b.alpns([ALPN])
    b.relay_mode(RelayMode.disabled())
    b.bind_addr("127.0.0.1:0")
    b.bind_addr("[::1]:0")
    return await b.bind()


async def drain(conn):
    recv = await conn.accept_uni()
    n = 0
    while True:
        chunk = await recv.read(READ_SIZE)
        if not chunk:
            return n
        n += len(chunk)


async def upload(conn, total, chunk_size):
    chunk = b"\xab" * chunk_size
    send = await conn.open_uni()
    sent = 0
    while sent < total:
        await send.write_all(chunk)
        sent += chunk_size
    await send.finish()


async def rpc_server(conn, n):
    for _ in range(n):
        bi = await conn.accept_bi()
        req = await bi.recv().read_to_end(1024)
        send = bi.send()
        await send.write_all(req)
        await send.finish()


async def rpc_client(conn, n):
    req = b"\xcd" * 64
    for _ in range(n):
        bi = await conn.open_bi()
        send = bi.send()
        await send.write_all(req)
        await send.finish()
        resp = await bi.recv().read_to_end(1024)
        assert len(resp) == len(req), "short rpc response"


async def measure(coro_fn):
    cpu0 = time.process_time()
    t0 = time.perf_counter()
    await coro_fn()
    return time.perf_counter() - t0, time.process_time() - cpu0


def report(scenario, runs, nbytes, ops):
    secs = sorted(r[0] for r in runs)[len(runs) // 2]
    cpu = sorted(r[1] for r in runs)[len(runs) // 2]
    out = dict(lang=LANG, scenario=scenario, runs=len(runs), bytes=nbytes, ops=ops, secs=secs, cpu_s=cpu)
    if nbytes:
        out["mb_s"] = nbytes / MiB / secs
    if ops:
        out["us_per_op"] = secs / ops * 1e6
    print(json.dumps(out), flush=True)


async def main():
    # uniffi < 0.33 needs the loop registered; 0.33 renamed the setter and
    # prefers the running loop anyway.
    ffi = iroh.iroh_ffi
    setter = getattr(ffi, "uniffi_set_default_event_loop", None) or getattr(ffi, "uniffi_set_event_loop")
    setter(asyncio.get_running_loop())

    server = await bind(True)
    client = await bind(False)

    async def accept():
        incoming = await server.accept_next()
        return await (await incoming.accept()).connect()

    server_conn_task = asyncio.create_task(accept())
    server_addr = server.addr()
    addrs = server_addr.direct_addresses()
    assert all(a.startswith(("127.0.0.1:", "[::1]:")) for a in addrs), f"bench must stay on loopback: {addrs}"
    client_conn = await client.connect(server_addr, ALPN)
    server_conn = await server_conn_task

    async def transfer(total, chunk_size):
        got, _ = await asyncio.gather(drain(server_conn), upload(client_conn, total, chunk_size))
        assert got == total, f"received {got} of {total} bytes"

    await transfer(16 * MiB, 64 * 1024)  # warm up

    for name, mb, chunk in [("bulk-64k", BULK_MB, 64 * 1024), ("small-1k", SMALL_MB, 1024)]:
        total = mb * MiB
        runs = [await measure(lambda: transfer(total, chunk)) for _ in range(RUNS)]
        report(name, runs, total, total // chunk)

    runs = [
        await measure(lambda: asyncio.gather(rpc_server(server_conn, RPC_N), rpc_client(client_conn, RPC_N)))
        for _ in range(RUNS)
    ]
    report("rpc-64b", runs, 0, RPC_N)

    client_conn.close(0, b"done")
    await client.close()
    await server.close()


if __name__ == "__main__":
    asyncio.run(main())
