use crate::{phase_timing, pulse::Topic, wire::*};
use anyhow::{Context, Result, bail, ensure};
use rusqlite::{Connection, OptionalExtension, params};
use serde_json::{Value, json};
use std::{
    cell::Cell,
    fs,
    io::Read,
    os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    time::{Duration, Instant},
};
use uuid::Uuid;

pub struct Store {
    pub db: Connection,
    pub identity: Identity,
    pub home: PathBuf,
}

enum Arrival {
    Ask(String),
    Reply(String),
}

struct Received {
    receipt: Option<Packet>,
    arrival: Option<Arrival>,
}

pub(crate) struct AuthenticatedReceipt {
    peer: String,
    message: String,
    digest: String,
}

// Competing writers normally hold the lock for less than a millisecond.
// Back off after short collisions and retain the five-second wait budget.
fn retry_busy(attempt: i32) -> bool {
    thread_local! { static START: Cell<Instant> = Cell::new(Instant::now()); }
    let elapsed = START.with(|slot| {
        if attempt == 0 {
            slot.set(Instant::now());
        }
        slot.get().elapsed()
    });
    let remaining = Duration::from_secs(5).saturating_sub(elapsed);
    if remaining.is_zero() {
        return false;
    }
    let micros = match attempt {
        0..=7 => 150,
        8..=15 => 500,
        16..=23 => 2_000,
        _ => 25_000,
    };
    std::thread::sleep(remaining.min(Duration::from_micros(micros)));
    true
}
pub fn init(
    home: &Path,
    host: &str,
    thread: &str,
    project: &Path,
    fixture: Option<&Path>,
) -> Result<Value> {
    ensure!(
        !host.is_empty()
            && host.len() <= 80
            && host.as_bytes()[0].is_ascii_alphanumeric()
            && host
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
            && thread.len() <= 512
            && !thread.chars().any(char::is_control)
            && !thread.trim().is_empty()
            && !thread.starts_with('-'),
        "invalid host or session"
    );
    let project = project.canonicalize()?;
    ensure!(project.is_dir(), "project must be a directory");
    let fixture = fixture.map(|p| p.canonicalize()).transpose()?;
    if let Some(p) = &fixture {
        ensure!(
            p.starts_with(&project) && p.is_file(),
            "fixture must be a file inside project"
        );
    }
    if !home.exists() {
        std::os::unix::fs::DirBuilderExt::mode(fs::DirBuilder::new().recursive(true), 0o700)
            .create(home)?;
    }
    private_dir(home)?;
    let path = home.join("state.db");
    fs::OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(&path)
        .context("profile already exists or cannot be created")?;
    let db = Connection::open(path)?;
    db.execute_batch("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; BEGIN;
      CREATE TABLE config(secret TEXT,host TEXT,thread TEXT,project TEXT,fixture TEXT);
      CREATE TABLE peers(name TEXT UNIQUE,pk TEXT PRIMARY KEY,route TEXT,enabled INTEGER NOT NULL DEFAULT 1);
      CREATE TABLE outgoing(id TEXT PRIMARY KEY,peer TEXT,body TEXT,packet TEXT,digest TEXT,state TEXT,issued INTEGER,next_attempt INTEGER NOT NULL DEFAULT 0);
      CREATE TABLE incoming(peer TEXT,id TEXT,body TEXT,digest TEXT,issued INTEGER,seen INTEGER DEFAULT 0,reply TEXT,notification TEXT,PRIMARY KEY(peer,id));
      CREATE TABLE returns(request TEXT PRIMARY KEY,reply TEXT,peer TEXT);
      CREATE INDEX outgoing_pending ON outgoing(state,next_attempt);")?;
    let secret = new_secret();
    db.execute(
        "INSERT INTO config VALUES(?,?,?,?,?)",
        params![
            secret,
            host,
            thread,
            project.to_str().context("project path encoding")?,
            fixture.as_ref().and_then(|f| f.to_str())
        ],
    )?;
    db.execute_batch("COMMIT")?;
    Ok(json!({"public_key":Identity::load(&secret)?.public,"host":host,"thread":thread}))
}
pub fn receipt_id(peer: &str, id: &str) -> String {
    Uuid::new_v5(
        &Uuid::NAMESPACE_OID,
        format!("receipt:{peer}:{id}").as_bytes(),
    )
    .to_string()
}
pub fn private_dir(path: &Path) -> Result<()> {
    let m = fs::symlink_metadata(path)?;
    ensure!(
        m.is_dir() && m.permissions().mode() & 0o077 == 0 && m.uid() == unsafe { libc::geteuid() },
        "profile must be an owner-only directory (0700)"
    );
    Ok(())
}
pub fn read_bounded(path: &Path, limit: usize) -> Result<Vec<u8>> {
    let mut b = Vec::new();
    let f = fs::File::open(path)?;
    ensure!(f.metadata()?.is_file(), "expected regular file");
    f.take(limit as u64 + 1).read_to_end(&mut b)?;
    ensure!(b.len() <= limit, "file too large");
    Ok(b)
}
pub fn artifact(path: &Path) -> Result<Artifact> {
    let b = read_bounded(path, MAX_FILE)?;
    let a = Artifact {
        name: path
            .file_name()
            .and_then(|x| x.to_str())
            .context("file name")?
            .into(),
        sha256: hash(&b),
        hex: hex::encode(b),
    };
    a.validate()?;
    Ok(a)
}
impl Store {
    pub fn load(home: &Path) -> Result<Self> {
        private_dir(home)?;
        let db = Connection::open_with_flags(
            home.join("state.db"),
            rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE,
        )?;
        db.busy_handler(Some(retry_busy))?;
        db.execute_batch("PRAGMA synchronous=FULL")?;
        let secret: String = db.query_row("SELECT secret FROM config", [], |r| r.get(0))?;
        Ok(Self {
            db,
            identity: Identity::load(&secret)?,
            home: home.into(),
        })
    }
    pub fn card(&self) -> Result<Value> {
        Ok(json!({"public_key":self.identity.public,"version":1}))
    }
    pub fn pair(&self, name: &str, pk: &str, route: &str) -> Result<()> {
        ensure!(
            !name.is_empty() && name.len() <= 80 && pk != self.identity.public,
            "invalid peer"
        );
        ensure!(
            pk == pk.to_ascii_lowercase(),
            "use the public key exactly as displayed"
        );
        self.identity.validate_peer(pk)?;
        if route.starts_with("ssh:") {
            crate::transport::ssh_target(route)?;
        } else if route != "return-only" {
            let path = route
                .strip_prefix("socket:")
                .or_else(|| route.strip_prefix("drop:"))
                .context("route requires socket:, drop: or ssh:")?;
            ensure!(
                Path::new(path).is_absolute(),
                "route requires an absolute path"
            );
        }
        let changed = self.db.execute(
            "INSERT INTO peers(name,pk,route) VALUES(?,?,?) ON CONFLICT(pk) DO UPDATE SET route=excluded.route WHERE peers.name=excluded.name AND peers.enabled=1",
            params![name,pk,route],
        )?;
        ensure!(
            changed == 1,
            "key already bound to another alias or permanently revoked"
        );
        Ok(())
    }
    pub fn pk(&self, name: &str) -> Result<String> {
        self.db
            .query_row(
                "SELECT pk FROM peers WHERE name=? AND enabled=1",
                [name],
                |r| r.get(0),
            )
            .context("unknown or revoked peer")
    }
    pub fn queue(&self, db: &Connection, peer: &str, id: &str, body: &Body) -> Result<()> {
        let m = Message {
            id: id.to_owned(),
            issued: now(),
            body: body.clone(),
        };
        m.validate()?;
        let body = serde_json::to_string(body)?;
        let old: Option<(String, String)> = db
            .query_row("SELECT peer,body FROM outgoing WHERE id=?", [id], |r| {
                Ok((r.get(0)?, r.get(1)?))
            })
            .optional()?;
        if let Some(old) = old {
            ensure!(
                old == (peer.to_owned(), body),
                "message ID reused with different content"
            );
            return Ok(());
        }
        let packet = serde_json::to_string(&seal(&self.identity, peer, &m)?)?;
        db.execute(
            "INSERT INTO outgoing(id,peer,body,packet,digest,state,issued) VALUES(?,?,?,?,?,'queued',?)",
            params![
                id,
                peer,
                body,
                packet,
                hash(&serde_json::to_vec(&m)?),
                m.issued
            ],
        )?;
        Ok(())
    }
    pub fn ask(&self, peer: &str, id: &str, body: Body) -> Result<Value> {
        let tx = rusqlite::Transaction::new_unchecked(
            &self.db,
            rusqlite::TransactionBehavior::Immediate,
        )?;
        let pk = self.pk(peer)?;
        let route: String =
            tx.query_row("SELECT route FROM peers WHERE pk=?", [&pk], |r| r.get(0))?;
        ensure!(
            route != "return-only",
            "this peer can only collect its own replies"
        );
        self.queue(&tx, &pk, id, &body)?;
        tx.commit()?;
        Ok(json!({"id":id,"accepted_by":"local_outbox"}))
    }
    pub fn receive(&self, p: &Packet, drop_ack: bool) -> Result<Option<Packet>> {
        let inbound_at = phase_timing::now();
        let tx = rusqlite::Transaction::new_unchecked(
            &self.db,
            rusqlite::TransactionBehavior::Immediate,
        )?;
        let received = self.receive_in(&tx, p, drop_ack)?;
        tx.commit()?;
        self.publish_arrivals(
            received
                .arrival
                .into_iter()
                .map(|arrival| (arrival, inbound_at)),
        );
        Ok(received.receipt)
    }

    pub(crate) fn receive_batch(&self, packets: &[Packet]) -> Result<Vec<Result<Option<Packet>>>> {
        let mut tx = rusqlite::Transaction::new_unchecked(
            &self.db,
            rusqlite::TransactionBehavior::Immediate,
        )?;
        let mut receipts = Vec::with_capacity(packets.len());
        let mut arrivals = Vec::new();
        for packet in packets {
            let inbound_at = phase_timing::now();
            let savepoint = tx.savepoint_with_name("receive_packet")?;
            match self.receive_in(&savepoint, packet, false) {
                Ok(received) => {
                    savepoint.commit()?;
                    receipts.push(Ok(received.receipt));
                    if let Some(arrival) = received.arrival {
                        arrivals.push((arrival, inbound_at));
                    }
                }
                Err(error) => {
                    savepoint.finish()?;
                    receipts.push(Err(error));
                }
            }
        }
        tx.commit()?;
        self.publish_arrivals(arrivals);
        Ok(receipts)
    }

    pub(crate) fn authenticate_receipt(
        &self,
        packet: Packet,
        id: &str,
    ) -> Result<AuthenticatedReceipt> {
        let Body::Receipt { message, digest } = open(&self.identity, &packet)?.body else {
            bail!("unexpected receipt");
        };
        ensure!(message == id, "unexpected receipt");
        Ok(AuthenticatedReceipt {
            peer: packet.from,
            message,
            digest,
        })
    }

    pub(crate) fn record_receipts(
        &self,
        receipts: Vec<Option<AuthenticatedReceipt>>,
    ) -> Result<Vec<bool>> {
        let tx = rusqlite::Transaction::new_unchecked(
            &self.db,
            rusqlite::TransactionBehavior::Immediate,
        )?;
        let mut recorded = Vec::with_capacity(receipts.len());
        for receipt in receipts {
            let matched = match receipt {
                Some(receipt) => {
                    Self::record_receipt(&tx, &receipt.peer, &receipt.message, &receipt.digest)?
                }
                None => false,
            };
            recorded.push(matched);
        }
        tx.commit()?;
        Ok(recorded)
    }

    fn record_receipt(db: &Connection, peer: &str, message: &str, digest: &str) -> Result<bool> {
        let matched = db
            .prepare_cached(
                "UPDATE outgoing SET state='received' WHERE id=? AND peer=? AND digest=?
             AND EXISTS(SELECT 1 FROM peers WHERE pk=outgoing.peer AND enabled=1)",
            )?
            .execute(params![message, peer, digest])?;
        Ok(matched == 1)
    }

    fn receive_in(&self, tx: &Connection, p: &Packet, drop_ack: bool) -> Result<Received> {
        let allowed: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM peers WHERE pk=? AND enabled=1)",
            [&p.from],
            |r| r.get(0),
        )?;
        ensure!(allowed, "unpaired sender");
        let m = open(&self.identity, p)?;
        ensure!(
            !matches!(
                m.body,
                Body::Collect { .. } | Body::Observe { .. } | Body::Observation { .. }
            ),
            "queries and observations require a dedicated frame"
        );
        let digest = hash(&serde_json::to_vec(&m)?);
        if let Body::Receipt { message, digest } = &m.body {
            ensure!(
                Self::record_receipt(tx, &p.from, message, digest)?,
                "receipt does not match a local send"
            );
            return Ok(Received {
                receipt: None,
                arrival: None,
            });
        }
        let existing: Option<String> = tx
            .query_row(
                "SELECT digest FROM incoming WHERE peer=? AND id=?",
                params![p.from, m.id],
                |r| r.get(0),
            )
            .optional()?;
        if let Some(ref old) = existing {
            ensure!(old == &digest, "conflicting replay");
        } else {
            if let Body::Ask {
                continuation: Some(link),
                ..
            } = &m.body
            {
                // Both issuance times come from the same authenticated sender. A
                // valid follow-up may spend the rest of its parent's TTL offline.
                let ready: bool = tx.query_row(
                    "SELECT EXISTS(SELECT 1 FROM incoming i JOIN outgoing o ON o.id=i.reply AND o.peer=i.peer
                     WHERE i.peer=?1 AND i.id=?2 AND i.issued>=?4 AND json_extract(i.body,'$.kind')='ask'
                     AND COALESCE(json_extract(i.body,'$.continuation.task'),i.id)=?3
                     AND json_extract(o.body,'$.kind')='turn_status' AND json_extract(o.body,'$.state')='input_required')",
                    params![p.from,link.previous,link.task,m.issued-TTL], |r| r.get(0))?;
                ensure!(
                    ready,
                    "follow-up does not match an open question from this peer"
                );
                // Also covers continuations stored by earlier builds. Each
                // question can acquire exactly one child in the insert below.
                tx.execute_batch(
                    "CREATE UNIQUE INDEX IF NOT EXISTS incoming_one_continuation
                     ON incoming(peer,json_extract(body,'$.continuation.previous'))
                     WHERE json_extract(body,'$.continuation.previous') IS NOT NULL",
                )?;
            }
            if let Some(request) = m.body.response_to() {
                let body: String = tx
                    .query_row(
                        "SELECT body FROM outgoing WHERE id=? AND peer=?",
                        params![request, p.from],
                        |r| r.get(0),
                    )
                    .context("reply has no matching origin binding")?;
                ensure!(
                    matches!(serde_json::from_str::<Body>(&body)?, Body::Ask { .. }),
                    "not a request"
                );
                let has_reply: bool = tx.query_row(
                    "SELECT EXISTS(SELECT 1 FROM returns WHERE request=?)",
                    [request],
                    |row| row.get(0),
                )?;
                ensure!(!has_reply, "request already has an accepted reply");
                tx.execute(
                    "INSERT INTO returns VALUES(?,?,?)",
                    params![request, m.id, p.from],
                )?;
            }
            tx.execute(
                "INSERT INTO incoming(peer,id,body,digest,issued) VALUES(?,?,?,?,?)",
                params![
                    p.from,
                    m.id,
                    serde_json::to_string(&m.body)?,
                    digest,
                    m.issued
                ],
            )?;
        }
        let body = Body::Receipt {
            message: m.id.clone(),
            digest,
        };
        // Use a deterministic receipt ID so repeated mailbox reads cannot grow the outbox.
        let ack_id = receipt_id(&p.from, &m.id);
        let response = if drop_ack {
            self.queue(tx, &p.from, &ack_id, &body)?;
            tx.execute(
                "UPDATE outgoing SET state='queued',next_attempt=0 WHERE id=?",
                [&ack_id],
            )?;
            None
        } else {
            Some(seal(
                &self.identity,
                &p.from,
                &Message {
                    id: ack_id,
                    issued: now(),
                    body,
                },
            )?)
        };
        let arrival = if existing.is_some() {
            None
        } else if matches!(m.body, Body::Ask { .. }) {
            Some(Arrival::Ask(m.id))
        } else {
            m.body.response_to().map(|id| Arrival::Reply(id.to_owned()))
        };
        Ok(Received {
            receipt: response,
            arrival,
        })
    }

    fn publish_arrivals(&self, arrivals: impl IntoIterator<Item = (Arrival, Option<u128>)>) {
        let committed_at = phase_timing::now();
        let mut work = false;
        let mut reply = false;
        for (arrival, inbound_at) in arrivals {
            let (id, frame, durable, signal) = match arrival {
                Arrival::Ask(id) => (id, "ask_frame", "ask_durable", &mut work),
                Arrival::Reply(id) => (id, "reply_frame", "reply_durable", &mut reply),
            };
            phase_timing::record_at(frame, &id, inbound_at);
            phase_timing::record_at(durable, &id, committed_at);
            *signal = true;
        }
        if work {
            Topic::Work.signal(&self.home);
        }
        if reply {
            Topic::Reply.signal(&self.home);
        }
    }
    pub fn answer_collection(&self, packet: &Packet) -> Result<Option<Packet>> {
        let Body::Collect { request } = open(&self.identity, packet)?.body else {
            bail!("expected collection request");
        };
        // Authorization and selection share a database snapshot. The caller supplies no return address.
        let stored: Option<String> = self.db.query_row(
            "SELECT o.packet FROM incoming i JOIN outgoing o ON o.id=i.reply AND o.peer=i.peer
             JOIN peers p ON p.pk=i.peer WHERE p.enabled=1 AND i.peer=? AND i.id=? AND i.issued>=? AND o.issued>=?",
            params![packet.from,request,now()-TTL,now()-TTL],|r|r.get(0)).optional()?;
        stored
            .map(|s| serde_json::from_str(&s))
            .transpose()
            .map_err(Into::into)
    }
    pub fn inbox(&self, id: Option<&str>) -> Result<Value> {
        let scope = if id.is_some() {
            "AND i.id=?1 ORDER BY i.rowid DESC"
        } else {
            "ORDER BY i.rowid DESC LIMIT 100"
        };
        let mut q = self.db.prepare(&format!(
            "SELECT p.name,i.id,i.body,i.seen,i.reply,i.notification FROM incoming i
             JOIN peers p ON p.pk=i.peer WHERE p.enabled=1 {scope}"
        ))?;
        let mut out = Vec::new();
        for row in q.query_map(rusqlite::params_from_iter(id), |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
                r.get::<_, bool>(3)?,
                r.get::<_, Option<String>>(4)?,
                r.get::<_, Option<String>>(5)?,
            ))
        })? {
            let (peer, id, body, seen, reply, notification) = row?;
            let b: Value = serde_json::from_str(&body)?;
            out.push(json!({"peer":peer,"id":id,"kind":b["kind"],"opened_locally":seen,"reply_id":reply,"notification":notification}));
        }
        Ok(json!(out))
    }
    fn received(&self, peer: &str, id: &str) -> Result<(String, Body)> {
        let pk = self.pk(peer)?;
        let body: String = self
            .db
            .query_row(
                "SELECT body FROM incoming WHERE peer=? AND id=? AND issued>=?",
                params![pk, id, now() - TTL],
                |r| r.get(0),
            )
            .context("request missing or expired")?;
        Ok((pk, serde_json::from_str(&body)?))
    }
    pub fn read(&self, peer: &str, id: &str) -> Result<Value> {
        let (pk, b) = self.received(peer, id)?;
        self.db.execute(
            "UPDATE incoming SET seen=1 WHERE peer=? AND id=?",
            params![pk, id],
        )?;
        Ok(json!({"peer":peer,"id":id,"message":b}))
    }
    pub fn reply(
        &self,
        peer: &str,
        id: &str,
        answer: &str,
        evidence: Option<Value>,
    ) -> Result<Value> {
        self.respond(
            peer,
            &Body::Reply {
                request: id.into(),
                answer: answer.into(),
                evidence,
            },
        )
    }
    pub fn respond(&self, peer: &str, body: &Body) -> Result<Value> {
        let tx = rusqlite::Transaction::new_unchecked(
            &self.db,
            rusqlite::TransactionBehavior::Immediate,
        )?;
        let result = self.queue_response(&tx, peer, body)?;
        tx.commit()?;
        Ok(result)
    }
    pub(crate) fn queue_response(
        &self,
        tx: &rusqlite::Transaction<'_>,
        peer: &str,
        body: &Body,
    ) -> Result<Value> {
        let id = body.response_to().context("expected response")?;
        let (pk, original) = self.received(peer, id)?;
        ensure!(
            matches!(original, Body::Ask { .. }),
            "can reply only to a request"
        );
        let prior: Option<String> = tx.query_row(
            "SELECT reply FROM incoming WHERE peer=? AND id=?",
            params![pk, id],
            |r| r.get(0),
        )?;
        let rid = prior.unwrap_or_else(|| Uuid::new_v4().to_string());
        self.queue(tx, &pk, &rid, body)?;
        tx.execute(
            "UPDATE incoming SET reply=? WHERE peer=? AND id=?",
            params![rid, pk, id],
        )?;
        Ok(json!({"id":rid,"request":id,"accepted_by":"local_outbox"}))
    }
    pub fn check(&self, peer: &str, id: &str) -> Result<Value> {
        self.check_request(peer, id, false)
    }
    pub fn check_request(&self, peer: &str, id: &str, automatic: bool) -> Result<Value> {
        let (_, b) = self.received(peer, id)?;
        let Body::Ask {
            revision: Some(expected),
            artifact: Some(a),
            request_check,
            ..
        } = b
        else {
            bail!("requires revision and artifact")
        };
        ensure!(
            !automatic || request_check,
            "request did not select the fixture check"
        );
        match self.fixture_matches(&expected,&a.sha256) {
            Ok(matches) => self.reply(peer,id,if matches {"Fixture matches"} else {"Fixture differs"},
                Some(json!({"check":"local-fixture-equality-v1","revision":expected,"artifact_sha256":a.sha256,"matches":matches}))),
            Err(e) if automatic => {
                eprintln!("fixture check unavailable: {e}");
                self.reply(peer,id,"Fixture check unavailable",
                    Some(json!({"check":"local-fixture-equality-v1","outcome":"unavailable","requested_revision":expected,"artifact_sha256":a.sha256})))
            },
            Err(e) => Err(e)
        }
    }
    fn fixture_matches(&self, expected: &str, artifact_digest: &str) -> Result<bool> {
        let (project, fixture): (String, Option<String>) =
            self.db
                .query_row("SELECT project,fixture FROM config", [], |r| {
                    Ok((r.get(0)?, r.get(1)?))
                })?;
        let head = || -> Result<String> {
            let o = std::process::Command::new("git")
                .args(["-C", &project, "rev-parse", "--verify", "HEAD"])
                .output()?;
            ensure!(o.status.success(), "cannot resolve HEAD");
            Ok(String::from_utf8(o.stdout)?.trim().into())
        };
        ensure!(head()? == expected, "stale checkout; no verdict issued");
        let p = PathBuf::from(fixture.context("no local fixture enrolled")?);
        ensure!(p.canonicalize()? == p, "fixture binding changed");
        let digest = hash(&read_bounded(&p, MAX_FILE)?);
        ensure!(head()? == expected, "checkout changed during check");
        Ok(digest == artifact_digest)
    }
    pub fn wait_status(
        &self,
        id: &str,
        seconds: u64,
        cancelled: &std::sync::atomic::AtomicBool,
    ) -> Result<Value> {
        ensure!(seconds <= 45, "wait_seconds must be between 0 and 45");
        let deadline = std::time::Instant::now() + Duration::from_secs(seconds);
        let mut pulse: Option<crate::pulse::Pulse> = None;
        loop {
            let seen = pulse.as_ref().map(crate::pulse::Pulse::version);
            let mut result = self.status(id)?;
            let remaining = deadline.saturating_duration_since(std::time::Instant::now());
            if !result["result_at_origin_connector"].is_null() {
                result["wait_outcome"] = result["result_at_origin_connector"]["state"]
                    .as_str()
                    .unwrap_or("reply")
                    .into();
                return Ok(result);
            }
            if cancelled.load(std::sync::atomic::Ordering::Relaxed) {
                result["wait_outcome"] = json!("cancelled");
                return Ok(result);
            }
            if remaining.is_zero() || result["expired"] == true {
                result["wait_outcome"] = json!("pending");
                return Ok(result);
            }
            if let (Some(pulse), Some(seen)) = (&pulse, seen) {
                pulse.wait(seen, remaining.min(Duration::from_millis(35)));
            } else {
                // Subscribe only for a pending wait. Read SQLite again after subscribing
                // so a commit between the first read and watcher setup cannot be missed.
                pulse = Some(crate::pulse::Pulse::new(
                    &self.home,
                    crate::pulse::Topic::Reply,
                ));
            }
        }
    }
    pub fn status(&self, id: &str) -> Result<Value> {
        let (peer, state, issued): (String, String, i64) = self.db.query_row(
            "SELECT p.name,o.state,o.issued FROM outgoing o JOIN peers p ON o.peer=p.pk WHERE id=?",
            [id],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )?;
        let result:Option<String>=self.db.query_row("SELECT i.body FROM returns t JOIN incoming i ON t.peer=i.peer AND t.reply=i.id WHERE t.request=?",[id],|r|r.get(0)).optional()?;
        let result: Option<Value> = result.map(|s| serde_json::from_str(&s)).transpose()?;
        Ok(
            json!({"id":id,"peer":peer,"custody":state,"expired":crate::wire::expired(issued),"result_at_origin_connector":result,"native_visibility":"unobserved"}),
        )
    }
}

#[cfg(test)]
mod collection_tests {
    use super::*;

    #[test]
    fn delayed_continuation_uses_its_issuance_time_and_claims_its_parent_once() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let create = |name: &str| {
            let home = tmp.path().join(name);
            init(&home, "manual", name, tmp.path(), None)?;
            Store::load(&home)
        };
        let origin = create("origin")?;
        let other = create("other")?;
        let dest = create("dest")?;
        dest.pair("origin", &origin.identity.public, "return-only")?;
        dest.pair("other", &other.identity.public, "return-only")?;
        let ask = |source: &Store, issued, id, continuation| {
            seal(
                &source.identity,
                &dest.identity.public,
                &Message {
                    issued,
                    id,
                    body: Body::Ask {
                        goal: "record".into(),
                        artifact: None,
                        revision: None,
                        request_check: false,
                        continuation,
                    },
                },
            )
        };
        let root = Uuid::new_v4().to_string();
        dest.receive(&ask(&origin, now(), root.clone(), None)?, false)?;
        let tx = dest.db.unchecked_transaction()?;
        dest.queue_response(
            &tx,
            "origin",
            &Body::TurnStatus {
                request: root.clone(),
                state: TurnState::InputRequired,
                text: "which?".into(),
            },
        )?;
        // Move the stored initial issuance back to represent a week offline.
        let arrival = now();
        tx.execute(
            "UPDATE incoming SET issued=? WHERE id=?",
            params![arrival - TTL - 120, root],
        )?;
        tx.commit()?;
        let follow = |source: &Store, issued| {
            ask(
                source,
                issued,
                Uuid::new_v4().to_string(),
                Some(Continuation {
                    task: root.clone(),
                    previous: root.clone(),
                }),
            )
        };
        assert!(
            dest.receive(&follow(&other, arrival - 180)?, false)
                .is_err()
        );
        assert!(
            dest.receive(&follow(&origin, arrival - 60)?, false)
                .is_err()
        );
        let early = follow(&origin, arrival - 180)?;
        dest.receive(&early, false)?;
        // A database written by the first multi-turn build has the child
        // stored but no expression index. The first new insert backfills it.
        dest.db
            .execute_batch("DROP INDEX incoming_one_continuation")?;
        assert!(
            dest.receive(&follow(&origin, arrival - 170)?, false)
                .is_err()
        );
        dest.receive(&early, false)?;
        let count: u32 = dest
            .db
            .query_row("SELECT count(*) FROM incoming", [], |r| r.get(0))?;
        assert_eq!(count, 2);
        Ok(())
    }

    #[test]
    fn a_contended_writer_times_out_and_can_wait_again_on_the_same_connection() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let home = tmp.path().join("profile");
        init(&home, "manual", "session", tmp.path(), None)?;
        let holder = Store::load(&home)?;
        let writer = Store::load(&home)?;
        holder.db.execute_batch("BEGIN IMMEDIATE")?;
        let start = Instant::now();
        let err = writer.db.execute_batch("BEGIN IMMEDIATE").unwrap_err();
        assert_eq!(
            err.sqlite_error_code(),
            Some(rusqlite::ErrorCode::DatabaseBusy)
        );
        assert!(start.elapsed() >= Duration::from_secs(5));
        let release = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(30));
            holder.db.execute_batch("ROLLBACK")
        });
        writer.db.execute_batch("BEGIN IMMEDIATE; ROLLBACK")?;
        release.join().expect("lock holder")?;
        Ok(())
    }

    #[test]
    fn collection_binds_both_request_id_and_return_identity() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let profiles: Vec<_> = ["origin", "dest", "other"]
            .iter()
            .map(|name| {
                let p = tmp.path().join(name);
                init(&p, "manual", name, tmp.path(), None)?;
                Store::load(&p)
            })
            .collect::<Result<_>>()?;
        let (a, b, c) = (&profiles[0], &profiles[1], &profiles[2]);
        let pk_a = &a.identity.public;
        let pk_b = &b.identity.public;
        b.pair("origin", pk_a, "return-only")?;
        b.pair("other", &c.identity.public, "return-only")?;
        a.pair("dest", pk_b, "socket:/tmp/unused.sock")?;
        let id = Uuid::new_v4().to_string();
        a.ask(
            "dest",
            &id,
            Body::Ask {
                continuation: None,
                goal: "question".into(),
                artifact: None,
                revision: None,
                request_check: false,
            },
        )?;
        let raw: String =
            a.db.query_row("SELECT packet FROM outgoing WHERE id=?", [&id], |r| {
                r.get(0)
            })?;
        b.receive(&serde_json::from_str(&raw)?, false)?;
        b.reply("origin", &id, "answer", None)?;
        let query = |st: &Store, req: &str| {
            seal(
                &st.identity,
                pk_b,
                &Message {
                    id: Uuid::new_v4().to_string(),
                    issued: now(),
                    body: Body::Collect {
                        request: req.into(),
                    },
                },
            )
        };
        assert!(b.answer_collection(&query(c, &id)?)?.is_none());
        assert!(
            b.answer_collection(&query(a, &Uuid::new_v4().to_string())?)?
                .is_none()
        );
        let own = query(a, &id)?;
        let found = b.answer_collection(&own)?.unwrap();
        assert!(
            matches!(open(&a.identity,&found)?.body,Body::Reply{request,answer,..} if request==id && answer=="answer")
        );
        assert!(b.receive(&own, false).is_err());
        let inspect = |caller: &Store| {
            seal(
                &caller.identity,
                pk_b,
                &Message {
                    id: Uuid::new_v4().to_string(),
                    issued: now(),
                    body: Body::Observe {
                        request: id.clone(),
                    },
                },
            )
        };
        let probe = inspect(a)?;
        assert!(crate::observation::respond(b, &probe).is_err());
        crate::observation::set_access(b, "origin", true)?;
        crate::observation::set_access(b, "other", true)?;
        assert!(crate::observation::respond(b, &inspect(c)?).is_err());
        let snapshot = crate::observation::respond(b, &probe)?;
        let challenge = open(&b.identity, &probe)?.id;
        assert!(
            matches!(open(&a.identity,&snapshot)?.body,Body::Observation {request,query,stage:Stage::ReplyCommitted} if request==id && query==challenge)
        );
        assert!(b.receive(&probe, false).is_err());
        assert!(a.receive(&snapshot, false).is_err());
        b.db.execute("UPDATE peers SET enabled=0 WHERE name='origin'", [])?;
        assert!(b.answer_collection(&own)?.is_none());
        assert!(crate::observation::respond(b, &probe).is_err());
        Ok(())
    }
}
