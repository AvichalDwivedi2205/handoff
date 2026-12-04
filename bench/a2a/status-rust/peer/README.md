# Official Rust SDK and minimal Axum read service

The SDK arm mounts the upstream JSON-RPC router and DefaultRequestHandler. The handler authorizes GetTask, loads a typed Task through the SDK's TaskStore trait, and truncates history according to the protocol request. The SDK provides an in-memory store. For this read test we supply an indexed SQLite implementation. The minimal arm uses the same Axum runtime, HTTP bearer check, SQLite database, task decoder and owner-and-task-ID query. It implements only the JSON-RPC method under test. Both serve persisted fixtures after the seeding process exits. The ledger is served read-only, with a cached statement and a separate SQLite connection per participating runtime thread. [Official source at the tested commit](https://github.com/a2aproject/a2a-rs/tree/48422201629096a3fa6c75121eefacaedb2403b8) · [Default GetTask implementation](https://github.com/a2aproject/a2a-rs/blob/48422201629096a3fa6c75121eefacaedb2403b8/a2a-server/src/handler.rs#L1236)

The Rust project publishes the server as a2a-server-lf. Its manifest at the measured Git commit says 0.6.0. The crates.io 0.6.0 package records an earlier source revision, 434ca2bbf230633e574a7d6c3bf5edd14cbb81fc. This benchmark pins upstream Git at 4842220. The lockfile resolves Axum 0.8.9, Tokio 1.54.1 and rusqlite 0.32.1 with bundled SQLite 3.46.0. [Published crate](https://crates.io/crates/a2a-server-lf/0.6.0) · [Tested adapter](src/main.rs)

From the repository root, build the release executable with the dependency lock and an isolated target directory.

```sh
cargo build --locked --release --manifest-path bench/a2a/status-rust/peer/Cargo.toml --target-dir target/status-rust-peer
```

The runner calls `status-rust-peer seed DB` with a JSON array of owner and task records on stdin, then starts separate `sdk DB` and `minimal DB` processes. The server prints its ephemeral loopback port on stdout. The runner supplies an ephemeral STATUS_BEARER and checks denial on an invalid bearer and on a known foreign task ID.
