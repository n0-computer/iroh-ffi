//! Throughput benchmark on the FFI crate's own Rust API: the ceiling every
//! binding can reach. Scenarios and output format are described in
//! bench/README.md; every language implements the same ones.
//!
//!   cargo test --release --lib bench -- --ignored --nocapture

use std::{
    sync::Arc,
    time::{Duration, Instant},
};

use crate::{Connection, Endpoint, EndpointBuilder, RelayMode};

const ALPN: &[u8] = b"iroh-ffi/bench/0";
const MIB: usize = 1024 * 1024;
const READ_SIZE: u32 = 64 * 1024;

fn env(k: &str, d: usize) -> usize {
    std::env::var(k)
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(d)
}

async fn bind(server: bool) -> Arc<Endpoint> {
    // Hermetic: no address lookup, relays or net probes, and sockets only on
    // loopback (binding both families replaces iroh's 0.0.0.0 and [::]
    // defaults). The client gets the server's full address, so nothing is
    // looked up.
    let b = EndpointBuilder::new();
    b.apply_minimal();
    if server {
        b.alpns(vec![ALPN.to_vec()]);
    }
    b.relay_mode(&RelayMode::disabled());
    b.bind_addr("127.0.0.1:0".into()).unwrap();
    b.bind_addr("[::1]:0".into()).unwrap();
    b.bind().await.unwrap().into()
}

fn is_loopback(addr: &str) -> bool {
    addr.parse::<std::net::SocketAddr>()
        .is_ok_and(|a| a.ip().is_loopback())
}

async fn drain(conn: &Connection) -> usize {
    let recv = conn.accept_uni().await.unwrap();
    let mut n = 0;
    loop {
        let chunk = recv.read(READ_SIZE).await.unwrap();
        if chunk.is_empty() {
            return n;
        }
        n += chunk.len();
    }
}

async fn upload(conn: &Connection, total: usize, chunk_size: usize) {
    let chunk = vec![0xab; chunk_size];
    let send = conn.open_uni().await.unwrap();
    let mut sent = 0;
    while sent < total {
        send.write_all(&chunk).await.unwrap();
        sent += chunk_size;
    }
    send.finish().await.unwrap();
}

async fn rpc_server(conn: &Connection, n: usize) {
    for _ in 0..n {
        let bi = conn.accept_bi().await.unwrap();
        let req = bi.recv().read_to_end(1024).await.unwrap();
        let send = bi.send();
        send.write_all(&req).await.unwrap();
        send.finish().await.unwrap();
    }
}

async fn rpc_client(conn: &Connection, n: usize) {
    let req = vec![0xcd; 64];
    for _ in 0..n {
        let bi = conn.open_bi().await.unwrap();
        let send = bi.send();
        send.write_all(&req).await.unwrap();
        send.finish().await.unwrap();
        let resp = bi.recv().read_to_end(1024).await.unwrap();
        assert_eq!(resp.len(), req.len(), "short rpc response");
    }
}

#[cfg(not(unix))]
fn cpu_time() -> Duration {
    // Not measured off unix; cpu_s reports 0.
    Duration::ZERO
}

#[cfg(unix)]
fn cpu_time() -> Duration {
    // SAFETY: getrusage writes into the zeroed struct we pass it.
    let u = unsafe {
        let mut u = std::mem::zeroed::<libc::rusage>();
        libc::getrusage(libc::RUSAGE_SELF, &mut u);
        u
    };
    let tv = |t: libc::timeval| Duration::new(t.tv_sec as u64, t.tv_usec as u32 * 1000);
    tv(u.ru_utime) + tv(u.ru_stime)
}

async fn measure<F: std::future::Future<Output = ()>>(f: F) -> (f64, f64) {
    let cpu0 = cpu_time();
    let t0 = Instant::now();
    f.await;
    (
        t0.elapsed().as_secs_f64(),
        (cpu_time() - cpu0).as_secs_f64(),
    )
}

fn report(scenario: &str, mut runs: Vec<(f64, f64)>, bytes: usize, ops: usize) {
    let lang = std::env::var("BENCH_LANG").unwrap_or_else(|_| "rust".into());
    let n = runs.len();
    runs.sort_by(|a, b| a.0.total_cmp(&b.0));
    let secs = runs[n / 2].0;
    let mut cpus: Vec<f64> = runs.iter().map(|r| r.1).collect();
    cpus.sort_by(f64::total_cmp);
    let cpu = cpus[n / 2];
    let mut out = format!(
        r#"{{"lang":"{lang}","scenario":"{scenario}","runs":{n},"bytes":{bytes},"ops":{ops},"secs":{secs},"cpu_s":{cpu}"#
    );
    if bytes > 0 {
        out += &format!(r#","mb_s":{}"#, bytes as f64 / MIB as f64 / secs);
    }
    if ops > 0 {
        out += &format!(r#","us_per_op":{}"#, secs / ops as f64 * 1e6);
    }
    println!("{out}}}");
}

// Current-thread, like the runtime uniffi's `tokio` feature (async-compat)
// runs every binding's futures on, so the numbers are comparable.
#[tokio::test]
#[ignore = "benchmark; run explicitly with --ignored --nocapture"]
async fn throughput() {
    let bulk_mb = env("BENCH_BULK_MB", 128);
    let small_mb = env("BENCH_SMALL_MB", 16);
    let rpc_n = env("BENCH_RPC", 1000);
    let runs = env("BENCH_RUNS", 3);

    let server = bind(true).await;
    let client = bind(false).await;
    let accept = {
        let server = server.clone();
        tokio::spawn(async move {
            let incoming = server.accept_next().await.unwrap();
            incoming.accept().await.unwrap().connect().await.unwrap()
        })
    };
    let server_addr = server.addr();
    assert!(
        server_addr
            .direct_addresses()
            .iter()
            .all(|a| is_loopback(a)),
        "bench must stay on loopback: {:?}",
        server_addr.direct_addresses()
    );
    let client_conn = Arc::new(client.connect(&server_addr, ALPN).await.unwrap());
    let server_conn = Arc::new(accept.await.unwrap());

    let transfer = |total: usize, chunk: usize| {
        let (s, c) = (server_conn.clone(), client_conn.clone());
        async move {
            let (got, ()) = tokio::join!(drain(&s), upload(&c, total, chunk));
            assert_eq!(got, total);
        }
    };

    transfer(16 * MIB, 64 * 1024).await; // warm up

    for (name, mb, chunk) in [
        ("bulk-64k", bulk_mb, 64 * 1024),
        ("small-1k", small_mb, 1024),
    ] {
        let total = mb * MIB;
        let mut rs = Vec::new();
        for _ in 0..runs {
            rs.push(measure(transfer(total, chunk)).await);
        }
        report(name, rs, total, total / chunk);
    }

    let mut rs = Vec::new();
    for _ in 0..runs {
        rs.push(
            measure(async {
                tokio::join!(
                    rpc_server(&server_conn, rpc_n),
                    rpc_client(&client_conn, rpc_n)
                );
            })
            .await,
        );
    }
    report("rpc-64b", rs, 0, rpc_n);

    client_conn.close(0, b"done").unwrap();
    client.close().await.unwrap();
    server.close().await.unwrap();
}
