use crate::{
    phase_timing,
    store::{Store, read_bounded},
    wire::*,
};
use anyhow::{Context, Result, ensure};
use rusqlite::OptionalExtension;
use rusqlite::params;
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::HashSet,
    fs,
    io::{BufRead, BufReader, Read, Write},
    os::unix::{
        fs::{FileTypeExt, PermissionsExt},
        net::{UnixListener, UnixStream},
    },
    path::Path,
    process::{Command, Stdio},
    time::Duration,
};
use tempfile::NamedTempFile;
pub fn frame<R: Read>(r: R) -> Result<Vec<u8>> {
    let mut data = Vec::new();
    BufReader::new(r.take(MAX_FRAME as u64 + 1)).read_until(b'\n', &mut data)?;
    ensure!(
        data.len() <= MAX_FRAME && !data.is_empty(),
        "invalid frame length"
    );
    Ok(data)
}
fn stage(dir: &Path, packet: &str) -> Result<()> {
    let name = dir.join(format!("{}.handoff", hash(packet.as_bytes())));
    let mut f = NamedTempFile::new_in(dir)?;
    f.write_all(packet.as_bytes())?;
    f.as_file().sync_all()?;
    match f.persist_noclobber(name) {
        Ok(_) => {}
        Err(e) if e.error.kind() == std::io::ErrorKind::AlreadyExists => {}
        Err(e) => return Err(e.into()),
    }
    fs::File::open(dir)?.sync_all()?;
    Ok(())
}
/// A locally configured OpenSSH alias and a profile label, never peer-provided commands.
pub fn ssh_target(route: &str) -> Result<(&str, &str)> {
    let (host, profile) = route
        .strip_prefix("ssh:")
        .and_then(|r| r.split_once('/'))
        .context("use ssh:HOST_ALIAS/PROFILE")?;
    for s in [host, profile] {
        ensure!(
            !s.is_empty()
                && s.len() < 128
                && s.as_bytes()[0].is_ascii_alphanumeric()
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b'_')),
            "invalid SSH host alias or profile name"
        );
    }
    Ok((host, profile))
}
#[derive(Deserialize)]
#[serde(untagged, deny_unknown_fields)]
enum Input {
    Message(Packet),
    Query { collect: Packet },
    Observe { observe: Packet },
}

fn accept_message(st: &Store, packet: &Packet) -> Result<Value> {
    Ok(json!({"ok":true,"ack":st.receive(packet,false)?}))
}

fn accept_input(st: &Store, input: Input) -> Result<Value> {
    match input {
        Input::Message(packet) => accept_message(st, &packet),
        Input::Observe { observe } => Ok(match crate::observation::respond(st, &observe) {
            Ok(snapshot) => json!({"ok":true,"observation":snapshot}),
            Err(_) => json!({"ok":false}),
        }),
        Input::Query { collect } => Ok(json!({"ok":true,"reply":st.answer_collection(&collect)?})),
    }
}

pub fn accept_frame(st: &Store, input: impl Read) -> Result<Value> {
    accept_input(st, serde_json::from_slice(&frame(input)?)?)
}

const SOCKET_BATCH_COUNT: usize = 8;
const SOCKET_BATCH_BYTES: usize = 32 * 1024;
const BATCH_CAPABILITY: &str = "socket_batch_v1";
const BATCH_PREFIX: &str = r#"{"socket_batch_v1":["#;

fn accept_socket_frame(st: &Store, input: impl Read) -> Result<Value> {
    #[derive(Deserialize)]
    #[serde(untagged, deny_unknown_fields)]
    enum SocketInput {
        Batch { socket_batch_v1: Vec<Packet> },
        Single(Input),
    }
    let bytes = frame(input)?;
    match serde_json::from_slice(&bytes)? {
        SocketInput::Batch { socket_batch_v1 } => {
            ensure!(
                bytes.len() <= SOCKET_BATCH_BYTES
                    && (2..=SOCKET_BATCH_COUNT).contains(&socket_batch_v1.len()),
                "invalid socket batch size"
            );
            let results: Vec<_> = st
                .receive_batch(&socket_batch_v1)?
                .into_iter()
                .map(|result| match result {
                    Ok(ack) => json!({"ok":true,"ack":ack}),
                    Err(_) => json!({"ok":false}),
                })
                .collect();
            Ok(json!({"ok":true,"results":results}))
        }
        SocketInput::Single(input) => {
            let mut response = accept_input(st, input)?;
            if response["ack"].is_object() {
                response[BATCH_CAPABILITY] = true.into();
            }
            Ok(response)
        }
    }
}
fn ssh_exchange(route: &str, packet: &str) -> Result<Value> {
    let (host, profile) = ssh_target(route)?;
    let mut cmd = Command::new("ssh");
    if let Some(config) = std::env::var_os("HANDOFF_SSH_CONFIG") {
        cmd.arg("-F").arg(config);
    }
    cmd.args([
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=5",
        "-o",
        "ServerAliveInterval=5",
        "-o",
        "ServerAliveCountMax=1",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ForwardAgent=no",
        "--",
        host,
    ]);
    cmd.arg(format!(r#""$HOME/.local/bin/handoff" --home "$HOME/.local/share/handoff/profiles/{profile}" receive"#));
    // SSH keepalives cover the connection, including when the remote process
    // itself is stuck. Bound the complete exchange, including pipe I/O and exit.
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    runtime.block_on(ssh_frame(cmd, packet, Duration::from_secs(15)))
}

async fn ssh_frame(cmd: Command, packet: &str, budget: Duration) -> Result<Value> {
    use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt};
    let mut child = tokio::process::Command::from(cmd)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .kill_on_drop(true)
        .spawn()?;
    let result = tokio::time::timeout(budget, async {
        let mut stdin = child.stdin.take().context("SSH stdin")?;
        stdin.write_all(packet.as_bytes()).await?;
        stdin.write_all(b"\n").await?;
        drop(stdin);
        let stdout = child.stdout.take().context("SSH stdout")?;
        let mut reader = tokio::io::BufReader::new(stdout.take(MAX_FRAME as u64 + 1));
        let mut bytes = Vec::new();
        reader.read_until(b'\n', &mut bytes).await?;
        ensure!(
            !bytes.is_empty() && bytes.len() <= MAX_FRAME,
            "invalid frame length"
        );
        let response = serde_json::from_slice(&bytes)?;
        ensure!(child.wait().await?.success(), "SSH receive failed");
        Ok(response)
    })
    .await;
    if !matches!(result, Ok(Ok(_))) {
        // Reap the local ssh client. Its peer may already have committed the packet.
        let _ = child.kill().await;
    }
    result.context("SSH exchange timed out")?
}
fn socket_exchange(path: &str, packet: &str, timing: Option<(&str, bool)>) -> Result<Value> {
    let before_connect = timing.and_then(|_| phase_timing::now());
    let mut sock = UnixStream::connect(path)?;
    let connected = timing.and_then(|_| phase_timing::now());
    sock.set_write_timeout(Some(Duration::from_secs(2)))?;
    sock.set_read_timeout(Some(Duration::from_secs(2)))?;
    writeln!(sock, "{packet}")?;
    let response = serde_json::from_slice(&frame(&sock)?)?;
    if let Some((id, reply)) = timing {
        let (start, connect, response) = if reply {
            ("reply_connect_start", "reply_connected", "reply_response")
        } else {
            ("ask_connect_start", "ask_connected", "ask_response")
        };
        let received = phase_timing::now();
        phase_timing::record_at(start, id, before_connect);
        phase_timing::record_at(connect, id, connected);
        phase_timing::record_at(response, id, received);
    }
    Ok(response)
}
pub(crate) fn exchange(route: &str, frame: &str) -> Result<Value> {
    exchange_timed(route, frame, None)
}
fn exchange_timed(route: &str, frame: &str, timing: Option<(&str, bool)>) -> Result<Value> {
    if let Some(path) = route.strip_prefix("socket:") {
        socket_exchange(path, frame, timing)
    } else {
        ssh_exchange(route, frame)
    }
}
pub(crate) fn request_route(st: &Store, id: &str) -> Result<(String, String)> {
    st.db
        .query_row(
            "SELECT p.pk,p.route FROM outgoing o JOIN peers p ON p.pk=o.peer
         WHERE o.id=? AND p.enabled=1 AND o.issued>=? AND json_extract(o.body,'$.kind')='ask'",
            params![id, now() - TTL],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .context("unknown, expired or revoked request")
}
/// Fetch only the selected request's reply over the origin's existing authenticated route.
pub fn collect(st: &Store, id: &str) -> Result<Value> {
    let (peer, route) = request_route(st, id)?;
    let local = st.status(id)?;
    if !local["result_at_origin_connector"].is_null() {
        return Ok(local);
    }
    ensure!(
        route.starts_with("socket:") || route.starts_with("ssh:"),
        "collection requires an SSH or socket route"
    );
    let query = seal(
        &st.identity,
        &peer,
        &Message {
            id: uuid::Uuid::new_v4().to_string(),
            issued: now(),
            body: Body::Collect { request: id.into() },
        },
    )?;
    let response = exchange(&route, &json!({"collect":query}).to_string())?;
    ensure!(
        response["ok"] == true && response.get("reply").is_some(),
        "peer did not accept collection"
    );
    if !response["reply"].is_null() {
        let packet: Packet = serde_json::from_value(response["reply"].clone())?;
        ensure!(packet.from == peer, "unexpected return peer");
        let m = open(&st.identity, &packet)?;
        ensure!(
            m.body.response_to() == Some(id),
            "unexpected return request"
        );
        // Commit the reply and the ack intent together before attempting the final network hop.
        st.receive(&packet, true)?;
        flush(st, Some(&crate::store::receipt_id(&peer, &m.id)))?;
    }
    st.status(id)
}
fn collect_due(st: &Store, peer: &str) -> Result<()> {
    let next:Option<(String,i64)>=st.db.query_row(
        "SELECT o.id,o.issued FROM outgoing o JOIN peers p ON p.pk=o.peer
         WHERE p.name=? AND p.enabled=1 AND o.state='received' AND o.issued>=? AND o.next_attempt<=?
         AND json_extract(o.body,'$.kind')='ask' AND NOT EXISTS(SELECT 1 FROM returns t WHERE t.request=o.id)
         ORDER BY o.next_attempt,o.rowid LIMIT 1",params![peer,now()-TTL,now()],|r|Ok((r.get(0)?,r.get(1)?))).optional()?;
    if let Some((id, issued)) = next {
        let delay = (1 + (now() - issued).max(0) / 8).min(30);
        st.db.execute(
            "UPDATE outgoing SET next_attempt=? WHERE id=?",
            params![now() + delay, id],
        )?;
        collect(st, &id)?;
    }
    Ok(())
}
struct Outbound {
    id: String,
    body: String,
    packet: String,
    route: String,
}

impl Outbound {
    fn can_batch(&self) -> bool {
        matches!(
            serde_json::from_str(&self.body),
            Ok(Body::Ask {
                continuation: None,
                ..
            } | Body::Reply { .. }
                | Body::TurnStatus { .. })
        )
    }
}

fn receipt_packet(mut envelope: Value) -> Result<Packet> {
    let ack = envelope.get_mut("ack").map(Value::take).unwrap_or_default();
    serde_json::from_value(ack).context("peer did not return authenticated receipt")
}

fn accept_receipt(st: &Store, id: &str, envelope: Value) -> Result<()> {
    let ack = receipt_packet(envelope)?;
    let m = open(&st.identity, &ack)?;
    ensure!(
        matches!(m.body,Body::Receipt{message,..} if message==id),
        "unexpected receipt"
    );
    st.receive(&ack, false)?;
    Ok(())
}

fn record_batch(st: &Store, batch: &[Outbound], replies: Vec<Value>) -> Result<Vec<bool>> {
    let receipts = batch
        .iter()
        .zip(replies)
        .map(|(row, reply)| {
            receipt_packet(reply)
                .and_then(|packet| st.authenticate_receipt(packet, &row.id))
                .ok()
        })
        .collect();
    st.record_receipts(receipts)
}

fn send_one(st: &Store, row: &Outbound) -> Result<bool> {
    let Outbound {
        id,
        body,
        packet,
        route,
    } = row;
    let kind: Body = serde_json::from_str(body)?;
    let state = if let Some(path) = route.strip_prefix("drop:") {
        stage(Path::new(path), packet)?;
        "staged"
    } else {
        let timing = match &kind {
            Body::Ask { .. } => Some((id.as_str(), false)),
            other => other.response_to().map(|request| (request, true)),
        };
        let value = exchange_timed(route, packet, timing)?;
        if matches!(kind, Body::Receipt { .. }) {
            ensure!(value["ok"] == true, "peer did not accept receipt");
            "forwarded"
        } else {
            let supports_batch = value[BATCH_CAPABILITY] == true;
            accept_receipt(st, id, value)?;
            return Ok(supports_batch);
        }
    };
    let retry_at = if matches!(kind, Body::Receipt { .. }) {
        i64::MAX
    } else {
        now() + 30
    };
    st.db.execute(
        "UPDATE outgoing SET state=?,next_attempt=? WHERE id=? AND state IN ('queued','staged')",
        params![state, retry_at, id],
    )?;
    Ok(false)
}

fn batch_len(rows: &[Outbound]) -> usize {
    // Two closing characters, and one comma or final newline per packet.
    let mut bytes = BATCH_PREFIX.len() + 2;
    let first = &rows[0];
    rows.iter()
        .take(SOCKET_BATCH_COUNT)
        .take_while(|row| {
            bytes += row.packet.len() + 1;
            row.route == first.route && bytes <= SOCKET_BATCH_BYTES && row.can_batch()
        })
        .count()
}

fn send_batch(path: &str, rows: &[Outbound]) -> Result<Vec<Value>> {
    let mut request = String::from(BATCH_PREFIX);
    for (i, row) in rows.iter().enumerate() {
        if i != 0 {
            request.push(',');
        }
        request.push_str(&row.packet);
    }
    request.push_str("]}");
    let mut response = socket_exchange(path, &request, None)?;
    ensure!(response["ok"] == true, "socket batch rejected");
    let Value::Array(results) = response["results"].take() else {
        anyhow::bail!("missing socket batch receipts");
    };
    ensure!(
        results.len() == rows.len(),
        "socket batch receipt count mismatch"
    );
    Ok(results)
}

#[derive(Default)]
struct SendReport {
    sent: usize,
    errors: Vec<Value>,
}

impl SendReport {
    fn add(&mut self, st: &Store, id: &str, result: Result<()>) -> Result<()> {
        match result {
            Ok(()) => self.sent += 1,
            Err(e) => {
                st.db.execute(
                    "UPDATE outgoing SET next_attempt=? WHERE id=?",
                    params![now() + 2, id],
                )?;
                self.errors.push(json!({"id":id,"reason":e.to_string()}));
            }
        }
        Ok(())
    }
}

pub fn flush(st: &Store, only: Option<&str>) -> Result<Value> {
    flush_pending(st, only, &mut HashSet::new())
}

fn flush_pending(
    st: &Store,
    only: Option<&str>,
    batch_routes: &mut HashSet<String>,
) -> Result<Value> {
    let mut q=st.db.prepare("SELECT o.id,o.body,o.packet,p.route FROM outgoing o JOIN peers p ON o.peer=p.pk WHERE o.state IN ('queued','staged') AND p.route!='return-only' AND p.enabled=1 AND o.issued>=? AND ((? IS NULL AND o.next_attempt<=?) OR o.id=?) ORDER BY o.next_attempt,o.rowid LIMIT 64")?;
    let rows = q
        .query_map(params![now() - TTL, only, now(), only], |r| {
            Ok(Outbound {
                id: r.get(0)?,
                body: r.get(1)?,
                packet: r.get(2)?,
                route: r.get(3)?,
            })
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    drop(q);
    let mut report = SendReport::default();
    let mut remaining = rows.as_slice();
    let mut serial = 0usize;
    while let Some(row) = remaining.first() {
        let socket = row.route.strip_prefix("socket:");
        if serial == 0
            && let Some(path) = socket
            && batch_routes.contains(&row.route)
        {
            let count = batch_len(remaining);
            if count > 1 {
                let (batch, rest) = remaining.split_at(count);
                if let Ok(recorded) =
                    send_batch(path, batch).and_then(|replies| record_batch(st, batch, replies))
                {
                    for (message, received) in batch.iter().zip(recorded) {
                        let result = if received {
                            Ok(())
                        } else {
                            send_one(st, message).map(|_| ())
                        };
                        report.add(st, &message.id, result)?;
                    }
                    remaining = rest;
                    continue;
                }
                // The remote may have committed part or all of the batch.
                // Old receivers and interrupted exchanges use the usual replay path.
                batch_routes.remove(&row.route);
                serial = count;
            }
        }
        let result = send_one(st, row);
        if socket.is_some() && matches!(result, Ok(true)) {
            batch_routes.insert(row.route.clone());
        }
        report.add(st, &row.id, result.map(|_| ()))?;
        remaining = &remaining[1..];
        serial = serial.saturating_sub(1);
    }
    Ok(json!({"sent":report.sent,"pending_errors":report.errors}))
}

pub fn sync(st: &Store, drop_dir: Option<&Path>) -> Result<Value> {
    sync_pending(st, drop_dir, &mut HashSet::new())
}

fn sync_pending(
    st: &Store,
    drop_dir: Option<&Path>,
    batch_routes: &mut HashSet<String>,
) -> Result<Value> {
    let mut received = 0;
    let mut rejected = 0;
    if let Some(dir) = drop_dir {
        for entry in fs::read_dir(dir)? {
            let e = entry?;
            let p = e.path();
            if p.extension().is_none_or(|x| x != "handoff") || !e.file_type()?.is_file() {
                continue;
            }
            let process = || -> Result<()> {
                let packet: Packet = serde_json::from_slice(&read_bounded(&p, MAX_FRAME)?)?;
                st.receive(&packet, true)?;
                Ok(())
            };
            match process() {
                Ok(()) => {
                    if let Err(e) = fs::remove_file(p)
                        && e.kind() != std::io::ErrorKind::NotFound
                    {
                        return Err(e.into());
                    }
                    received += 1
                }
                Err(e)
                    if e.downcast_ref::<std::io::Error>()
                        .is_some_and(|io| io.kind() == std::io::ErrorKind::NotFound) =>
                {
                    continue;
                }
                Err(e)
                    if e.downcast_ref::<rusqlite::Error>().is_some()
                        || e.downcast_ref::<std::io::Error>().is_some() =>
                {
                    return Err(e);
                }
                Err(_) => {
                    fs::rename(&p, p.with_extension("rejected"))?;
                    rejected += 1
                }
            }
        }
    }
    Ok(
        json!({"received":received,"rejected":rejected,"outbox":flush_pending(st,None,batch_routes)?}),
    )
}
fn notify_next(st: &Store, check_peers: &str) -> Result<()> {
    use rusqlite::OptionalExtension;
    let next: Option<(String, String)> = st
        .db
        .query_row(
            "SELECT p.name,i.id FROM incoming i JOIN peers p ON i.peer=p.pk
        WHERE p.enabled=1 AND i.notification IS NULL AND i.issued>=?
        AND NOT (json_extract(i.body,'$.request_check') IS 1 AND p.pk IN (SELECT value FROM json_each(?))) ORDER BY i.rowid LIMIT 1",
            params![now() - TTL,check_peers],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .optional()?;
    if let Some((peer, id)) = next {
        crate::notify(st, &peer, &id)?;
    }
    Ok(())
}
fn check_next(st: &Store, grants: &str) -> Result<bool> {
    let next: Option<(String, String)> = st
        .db
        .query_row(
            "SELECT p.name,i.id FROM incoming i JOIN peers p ON i.peer=p.pk WHERE p.enabled=1
         AND p.pk IN (SELECT value FROM json_each(?)) AND i.issued>=? AND i.reply IS NULL
         AND json_extract(i.body,'$.request_check') IS 1 ORDER BY i.rowid LIMIT 1",
            params![grants, now() - TTL],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?;
    if let Some((peer, id)) = next {
        crate::deliver(st, st.check_request(&peer, &id, true)?)?;
        Ok(true)
    } else {
        Ok(false)
    }
}
// A restored SSH forward has a locally visible Unix socket again. Only shorten
// the retry for routes previously observed missing and still bound to queued work.
fn reconnect_sockets(st: &Store, missing: &mut HashSet<String>) -> Result<()> {
    let mut query = st.db.prepare_cached(
        "SELECT DISTINCT p.route FROM outgoing o JOIN peers p ON p.pk=o.peer
         WHERE o.state='queued' AND o.next_attempt>0 AND o.issued>=? AND p.enabled=1
         AND p.route LIKE 'socket:%'",
    )?;
    let routes = query
        .query_map([now() - TTL], |row| row.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let mut still_missing = HashSet::new();
    for route in routes {
        let Some(path) = route.strip_prefix("socket:") else {
            continue;
        };
        match fs::metadata(path) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                still_missing.insert(route);
            }
            Ok(meta) if meta.file_type().is_socket() && missing.contains(&route) => {
                st.db.execute(
                    "UPDATE outgoing SET next_attempt=0 WHERE state='queued' AND next_attempt>?
                     AND issued>=? AND peer IN (SELECT pk FROM peers WHERE enabled=1 AND route=?)",
                    params![now(), now() - TTL, route],
                )?;
            }
            _ => {}
        }
    }
    *missing = still_missing;
    Ok(())
}

pub fn serve(
    st: Store,
    path: &Path,
    drop_dir: Option<&Path>,
    notify_incoming: bool,
    collect_from: Vec<String>,
    check_from: Vec<String>,
) -> Result<()> {
    // An advisory profile lock prevents two daemons racing to unlink a live socket.
    let lock = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .open(st.home.join("service.lock"))?;
    lock.try_lock()
        .context("another service owns this profile")?;
    crate::store::private_dir(path.parent().context("socket parent")?)?;
    if let Ok(m) = fs::symlink_metadata(path) {
        ensure!(m.file_type().is_socket(), "refusing to replace non-socket");
        ensure!(UnixStream::connect(path).is_err(), "socket already active");
        fs::remove_file(path)?
    }
    let listener = UnixListener::bind(path)?;
    fs::set_permissions(path, fs::Permissions::from_mode(0o600))?;
    let home = st.home.clone();
    let drop_dir = drop_dir.map(Path::to_path_buf);
    let outbox = crate::pulse::Pulse::new(&home, crate::pulse::Topic::Outbox);
    std::thread::spawn(move || {
        let mut missing = HashSet::new();
        let mut batch_routes = HashSet::new();
        loop {
            let seen = outbox.version();
            if let Err(e) = reconnect_sockets(&st, &mut missing) {
                eprintln!("socket reconnect: {e}");
            }
            if let Err(e) = sync_pending(&st, drop_dir.as_deref(), &mut batch_routes) {
                eprintln!("sync: {e}")
            }
            outbox.wait(seen, Duration::from_millis(500));
        }
    });
    let checks = Store::load(&home)?;
    let grants = check_from
        .iter()
        .map(|name| checks.pk(name))
        .collect::<Result<Vec<_>>>()?;
    let check_peers = serde_json::to_string(&grants)?;
    if !grants.is_empty() {
        let enrolled: bool =
            checks
                .db
                .query_row("SELECT fixture IS NOT NULL FROM config", [], |r| r.get(0))?;
        ensure!(enrolled, "no private fixture enrolled for this profile");
        let allowed = check_peers.clone();
        std::thread::spawn(move || {
            loop {
                match check_next(&checks, &allowed) {
                    Ok(true) => continue,
                    Err(e) => eprintln!("automatic fixture check: {e}"),
                    Ok(false) => {}
                }
                std::thread::sleep(Duration::from_millis(50));
            }
        });
    }
    if notify_incoming {
        let notifier = Store::load(&home)?;
        let host: String = notifier
            .db
            .query_row("SELECT host FROM config", [], |row| row.get(0))?;
        crate::wake::adapter(&host)?;
        std::thread::spawn(move || {
            loop {
                if let Err(e) = notify_next(&notifier, &check_peers) {
                    eprintln!("native notification: {e}");
                }
                std::thread::sleep(Duration::from_millis(500));
            }
        });
    }
    if !collect_from.is_empty() {
        let collector = Store::load(&home)?;
        for name in &collect_from {
            let route: String = collector
                .db
                .query_row(
                    "SELECT route FROM peers WHERE name=? AND enabled=1",
                    [name],
                    |r| r.get(0),
                )
                .context("unknown collection peer")?;
            ensure!(
                route.starts_with("socket:") || route.starts_with("ssh:"),
                "collection requires an SSH or socket route"
            );
        }
        std::thread::spawn(move || {
            loop {
                for name in &collect_from {
                    if let Err(e) = collect_due(&collector, name) {
                        eprintln!("reply collection: {e}");
                    }
                }
                std::thread::sleep(Duration::from_millis(120));
            }
        });
    }
    let inbound = Store::load(&home)?;
    for incoming in listener.incoming() {
        let mut stream = incoming?;
        stream.set_read_timeout(Some(Duration::from_secs(2)))?;
        stream.set_write_timeout(Some(Duration::from_secs(2)))?;
        let reply = accept_socket_frame(&inbound, &stream).unwrap_or_else(|_| json!({"ok":false}));
        let _ = writeln!(stream, "{reply}");
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn test_ask(goal: &str) -> Body {
        Body::Ask {
            continuation: None,
            goal: goal.into(),
            revision: None,
            artifact: None,
            request_check: false,
        }
    }

    #[test]
    fn socket_batch_receipts_are_independent_correlated_and_durable() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let origin = dir.path().join("origin");
        let receiver = dir.path().join("receiver");
        for profile in [&origin, &receiver] {
            crate::store::init(profile, "manual", "session", dir.path(), None)?;
        }
        let origin = Store::load(&origin)?;
        let inbound = Store::load(&receiver)?;
        origin.pair("peer", &inbound.identity.public, "socket:/tmp/unused.sock")?;
        inbound.pair("peer", &origin.identity.public, "return-only")?;

        let queued = |id: &str| -> Result<Packet> {
            origin.ask("peer", id, test_ask("queued"))?;
            let value: String =
                origin
                    .db
                    .query_row("SELECT packet FROM outgoing WHERE id=?", [id], |row| {
                        row.get(0)
                    })?;
            Ok(serde_json::from_str(&value)?)
        };
        let id1 = uuid::Uuid::new_v4().to_string();
        let id2 = uuid::Uuid::new_v4().to_string();
        let packet1 = queued(&id1)?;
        let packet2 = queued(&id2)?;
        let conflicting = seal(
            &origin.identity,
            &inbound.identity.public,
            &Message {
                id: id1.clone(),
                issued: now(),
                body: test_ask("conflicting replay"),
            },
        )?;
        let unpaired = Identity::load(&new_secret())?;
        let unauthorized = seal(
            &unpaired,
            &inbound.identity.public,
            &Message {
                id: uuid::Uuid::new_v4().to_string(),
                issued: now(),
                body: test_ask("unpaired"),
            },
        )?;

        let first = serde_json::to_vec(&packet1)?;
        let legacy = accept_frame(&inbound, first.as_slice())?;
        assert!(legacy.get(BATCH_CAPABILITY).is_none());
        let negotiation = accept_socket_frame(&inbound, first.as_slice())?;
        assert_eq!(negotiation[BATCH_CAPABILITY], true);
        accept_receipt(&origin, &id1, negotiation)?;

        let batch = serde_json::to_vec(
            &json!({"socket_batch_v1":[packet1, conflicting, unauthorized, packet2]}),
        )?;
        let wrong_digest = || {
            seal(
                &inbound.identity,
                &origin.identity.public,
                &Message {
                    id: uuid::Uuid::new_v4().to_string(),
                    issued: now(),
                    body: Body::Receipt {
                        message: id2.clone(),
                        digest: hash(b"different ask"),
                    },
                },
            )
        };
        assert!(accept_frame(&inbound, batch.as_slice()).is_err());
        for _ in 0..2 {
            let response = accept_socket_frame(&inbound, batch.as_slice())?;
            let replies = response["results"].as_array().unwrap();
            assert_eq!(replies.len(), 4);
            assert_eq!(replies[1], json!({"ok":false}));
            assert_eq!(replies[2], json!({"ok":false}));
            let authenticate = |slot: usize, id: &str| {
                origin.authenticate_receipt(receipt_packet(replies[slot].clone())?, id)
            };
            assert!(authenticate(0, &id2).is_err());
            let valid = authenticate(3, &id2)?;
            origin.db.execute("UPDATE peers SET enabled=0", [])?;
            assert_eq!(origin.record_receipts(vec![Some(valid)])?, [false]);
            origin.db.execute("UPDATE peers SET enabled=1", [])?;
            assert_eq!(
                origin.record_receipts(vec![
                    Some(authenticate(0, &id1)?),
                    Some(origin.authenticate_receipt(wrong_digest()?, &id2)?),
                    Some(authenticate(3, &id2)?),
                ])?,
                [true, false, true],
            );
        }
        drop(inbound);
        let inbound = Store::load(&receiver)?;
        let durable: usize = inbound
            .db
            .query_row("SELECT COUNT(*) FROM incoming", [], |row| row.get(0))?;
        assert_eq!(durable, 2);
        let received: usize = origin.db.query_row(
            "SELECT COUNT(*) FROM outgoing WHERE state='received'",
            [],
            |row| row.get(0),
        )?;
        assert_eq!(received, 2);
        Ok(())
    }

    #[test]
    fn failed_batch_reply_rolls_back_its_return_binding() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let profile = dir.path().join("origin");
        crate::store::init(&profile, "manual", "session", dir.path(), None)?;
        let origin = Store::load(&profile)?;
        let sender = Identity::load(&new_secret())?;
        origin.pair("peer", &sender.public, "socket:/tmp/unused.sock")?;
        let id = || uuid::Uuid::new_v4().to_string();
        let request = id();
        origin.ask("peer", &request, test_ask("queued"))?;
        let reply = |answer: &str| Body::Reply {
            request: request.clone(),
            answer: answer.into(),
            evidence: None,
        };
        let packet = |id, body| {
            seal(
                &sender,
                &origin.identity.public,
                &Message {
                    id,
                    issued: now(),
                    body,
                },
            )
        };
        let ask = id();
        let rejected = id();
        let accepted = id();
        origin.db.execute_batch(
            "CREATE TEMP TRIGGER reject_reply BEFORE INSERT ON incoming
             WHEN json_extract(NEW.body,'$.answer')='reject me'
             BEGIN SELECT RAISE(ABORT, 'injected insert error'); END;",
        )?;
        let batch = serde_json::to_vec(&json!({"socket_batch_v1":[
            packet(ask.clone(), test_ask("accepted first"))?,
            packet(rejected, reply("reject me"))?,
            packet(accepted.clone(), reply("accept me"))?,
        ]}))?;
        let response = accept_socket_frame(&origin, batch.as_slice())?;
        assert_eq!(response["results"][1], json!({"ok":false}));
        for (slot, expected) in [(0, &ask), (2, &accepted)] {
            let ack = receipt_packet(response["results"][slot].clone())?;
            let receipt = open(&sender, &ack)?;
            assert!(matches!(&receipt.body, Body::Receipt {message, ..} if message == expected));
        }
        drop(origin);
        let origin = Store::load(&profile)?;
        let mut query = origin
            .db
            .prepare("SELECT id FROM incoming ORDER BY rowid")?;
        let ids = query
            .query_map([], |row| row.get::<_, String>(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        assert_eq!(ids, [ask, accepted]);
        Ok(())
    }

    #[tokio::test]
    async fn lost_batch_receipts_replay_as_single_packets_to_a_legacy_socket() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let origin = dir.path().join("origin");
        let receiver = dir.path().join("receiver");
        let socket = dir.path().join("peer.sock");
        let route = format!("socket:{}", socket.display());
        for profile in [&origin, &receiver] {
            crate::store::init(profile, "manual", "session", dir.path(), None)?;
        }
        let origin = Store::load(&origin)?;
        let mut inbound = Store::load(&receiver)?;
        origin.pair("peer", &inbound.identity.public, &route)?;
        inbound.pair("peer", &origin.identity.public, "return-only")?;
        for _ in 0..2 {
            origin.ask(
                "peer",
                &uuid::Uuid::new_v4().to_string(),
                test_ask("queued"),
            )?;
        }

        let listener = tokio::net::UnixListener::bind(&socket)?;
        let peer = async move {
            for batch in [true, false, false] {
                let (stream, _) =
                    tokio::time::timeout(Duration::from_secs(3), listener.accept()).await??;
                let mut stream = stream.into_std()?;
                stream.set_nonblocking(false)?;
                stream.set_read_timeout(Some(Duration::from_secs(2)))?;
                if batch {
                    let response = accept_socket_frame(&inbound, &stream)?;
                    let results = response["results"].as_array().unwrap();
                    assert_eq!(results.len(), 2);
                    assert!(results.iter().all(|r| r["ack"].is_object()));
                    drop(stream);
                    drop(inbound);
                    inbound = Store::load(&receiver)?;
                } else {
                    // Simulate a legacy receiver taking over that route after disconnect.
                    let response = accept_frame(&inbound, &stream)?;
                    writeln!(stream, "{response}")?;
                }
            }
            let durable: usize =
                inbound
                    .db
                    .query_row("SELECT COUNT(*) FROM incoming", [], |row| row.get(0))?;
            assert_eq!(durable, 2);
            Ok::<_, anyhow::Error>(())
        };
        let sender = tokio::task::spawn_blocking(move || {
            let mut caps = HashSet::from([route]);
            assert_eq!(
                flush_pending(&origin, None, &mut caps)?,
                json!({"sent":2,"pending_errors":[]})
            );
            assert!(caps.is_empty());
            let received: usize = origin.db.query_row(
                "SELECT COUNT(*) FROM outgoing WHERE state='received'",
                [],
                |row| row.get(0),
            )?;
            assert_eq!(received, 2);
            Ok::<_, anyhow::Error>(())
        });
        let (peer, sender) = tokio::join!(peer, sender);
        peer?;
        sender??;
        Ok(())
    }

    #[test]
    fn only_a_restored_socket_with_an_enabled_peer_shortens_a_retry() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let profile = dir.path().join("profile");
        crate::store::init(&profile, "manual", "session", dir.path(), None)?;
        let st = Store::load(&profile)?;
        let mut known_missing = HashSet::new();
        let deferred = now() + 120;
        let mut sockets = Vec::new();
        let mut ids = Vec::new();
        for name in ["restored", "present", "revoked"] {
            let path = dir.path().join(name);
            let key = Identity::load(&new_secret())?.public;
            st.pair(name, &key, &format!("socket:{}", path.display()))?;
            let id = uuid::Uuid::new_v4().to_string();
            st.ask(
                name,
                &id,
                Body::Ask {
                    continuation: None,
                    goal: "lookup".into(),
                    revision: None,
                    artifact: None,
                    request_check: false,
                },
            )?;
            st.db.execute(
                "UPDATE outgoing SET next_attempt=? WHERE id=?",
                params![deferred, id],
            )?;
            if name == "present" {
                sockets.push(UnixListener::bind(path)?);
            }
            ids.push(id);
        }
        reconnect_sockets(&st, &mut known_missing)?;
        st.db
            .execute("UPDATE peers SET enabled=0 WHERE name='revoked'", [])?;
        for name in ["restored", "revoked"] {
            sockets.push(UnixListener::bind(dir.path().join(name))?);
        }
        reconnect_sockets(&st, &mut known_missing)?;
        for (id, expected) in ids.iter().zip([0, deferred, deferred]) {
            let next: i64 =
                st.db
                    .query_row("SELECT next_attempt FROM outgoing WHERE id=?", [id], |r| {
                        r.get(0)
                    })?;
            assert_eq!(next, expected);
        }
        assert!(known_missing.is_empty());
        Ok(())
    }

    #[tokio::test]
    async fn deadline_covers_blocked_input_silent_receiver_and_missing_exit() {
        for (script, payload) in [
            ("exec sleep 20", "x".repeat(MAX_FRAME)),
            ("cat >/dev/null; exec sleep 20", String::new()),
            ("cat >/dev/null; echo '{}'; exec sleep 20", String::new()),
        ] {
            let mut cmd = Command::new("sh");
            cmd.args(["-c", script]);
            let result = tokio::time::timeout(
                Duration::from_secs(3),
                ssh_frame(cmd, &payload, Duration::from_millis(150)),
            )
            .await
            .unwrap();
            assert_eq!(result.unwrap_err().to_string(), "SSH exchange timed out");
        }
    }

    #[tokio::test]
    async fn receipt_requires_valid_json_and_a_successful_exit() {
        for (script, ok) in [
            ("cat", true),
            ("cat; exit 1", false),
            ("echo invalid", false),
        ] {
            let mut cmd = Command::new("sh");
            cmd.args(["-c", script]);
            assert_eq!(
                ssh_frame(cmd, "{}", Duration::from_secs(2)).await.is_ok(),
                ok
            );
        }
    }
}
