//! Owner-scoped workers share a receiver's durable inbox. All ownership changes
//! and the accepted reply are fenced by the same SQLite writer transaction.
use crate::{
    Store,
    pulse::{Pulse, Topic},
    wire,
};
use anyhow::{Context, Result, ensure};
use rusqlite::{OptionalExtension, Transaction, TransactionBehavior, params};
use serde_json::{Value, json};
use std::sync::Arc;
use std::{
    sync::atomic::{AtomicBool, Ordering},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

#[derive(Clone, Copy)]
pub enum Response<'a> {
    Answer(&'a str),
    Status(wire::TurnState, &'a str),
}

impl<'a> Response<'a> {
    pub fn new(state: Option<wire::TurnState>, text: &'a str) -> Self {
        match state {
            Some(state) => Self::Status(state, text),
            None => Self::Answer(text),
        }
    }

    fn fingerprint(self) -> String {
        match self {
            Self::Answer(text) => wire::hash(text.as_bytes()),
            Self::Status(state, text) => {
                format!("{}:{}", state.name(), wire::hash(text.as_bytes()))
            }
        }
    }
    pub fn body(self, request: &str) -> wire::Body {
        match self {
            Self::Answer(text) => wire::Body::Reply {
                request: request.into(),
                answer: text.into(),
                evidence: None,
            },
            Self::Status(state, text) => wire::Body::TurnStatus {
                request: request.into(),
                state,
                text: text.into(),
            },
        }
    }
}

#[derive(Clone)]
pub struct Worker {
    peer: String,
    pub notice: Option<String>,
    name: String,
    lease_ms: i64,
    generation: i64,
    work: Arc<Pulse>,
}

pub const MAX_BATCH: usize = 4;

#[derive(serde::Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
pub struct Completion {
    pub claim_id: uuid::Uuid,
    pub answer: String,
}

struct Claim {
    request: String,
    state: String,
    expires: i64,
    issued: i64,
    reply: Option<String>,
    answer_hash: Option<String>,
}

fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("system clock")
        .as_millis() as i64
}

impl Claim {
    fn result(&self, id: &str) -> Value {
        let mut v = json!({"claim_id":id,"request_id":self.request,"state":self.state});
        if self.state == "held" {
            v["expires_at_ms"] = self.expires.into();
        }
        if self.state == "completed" {
            v["reply_id"] = json!(self.reply);
            v["accepted_by"] = "local_outbox".into();
        }
        v
    }
}

fn prepare<'a>(st: &'a Store, peer: &str, name: &str) -> Result<(Transaction<'a>, String)> {
    ensure!(
        !name.is_empty()
            && name.len() <= 100
            && name
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b)),
        "invalid worker name"
    );
    st.db.execute_batch("
            CREATE TABLE IF NOT EXISTS worker_access(
                peer TEXT NOT NULL, worker TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
                generation INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(peer,worker));
            CREATE TABLE IF NOT EXISTS worker_claims(
                peer TEXT NOT NULL, worker TEXT NOT NULL, claim_id TEXT NOT NULL,
                request TEXT NOT NULL, state TEXT NOT NULL, expires INTEGER NOT NULL, answer_hash TEXT,
                PRIMARY KEY(peer,worker,claim_id));
            CREATE TABLE IF NOT EXISTS worker_successors(
                peer TEXT NOT NULL, worker TEXT NOT NULL, completed_claim TEXT NOT NULL,
                next_claim TEXT, PRIMARY KEY(peer,worker,completed_claim));
            CREATE TABLE IF NOT EXISTS worker_exchanges(
                peer TEXT NOT NULL, worker TEXT NOT NULL, first_claim TEXT NOT NULL,
                fingerprint TEXT NOT NULL, successors TEXT NOT NULL, PRIMARY KEY(peer,worker,first_claim));
            CREATE UNIQUE INDEX IF NOT EXISTS worker_held ON worker_claims(peer,request) WHERE state='held';
            CREATE INDEX IF NOT EXISTS worker_reserved_notice ON incoming(notification)
                WHERE notification IN ('reserved_for_receiver','receiver_needs_attention') AND reply IS NULL;
            CREATE INDEX IF NOT EXISTS worker_text_inbox ON incoming(peer)
                WHERE reply IS NULL AND json_extract(body,'$.kind')='ask'
                AND json_extract(body,'$.artifact') IS NULL AND json_extract(body,'$.request_check') IS NOT 1;
        ")?;
    let tx = Transaction::new_unchecked(&st.db, TransactionBehavior::Immediate)?;
    let pk = st.pk(peer)?;
    tx.execute(
        "INSERT INTO worker_access(peer,worker) VALUES(?,?) ON CONFLICT DO NOTHING",
        params![pk, name],
    )?;
    Ok((tx, pk))
}

pub fn set_access(st: &Store, peer: &str, name: &str, enabled: bool) -> Result<Value> {
    let (tx, pk) = prepare(st, peer, name)?;
    tx.execute(
        "UPDATE worker_access SET enabled=?,generation=generation+1 WHERE peer=? AND worker=? AND enabled!=?",
        params![enabled, pk, name, enabled],
    )?;
    let released = if enabled {
        0
    } else {
        tx.execute(
            "UPDATE worker_claims SET state='revoked' WHERE peer=? AND worker=? AND state='held'",
            params![pk, name],
        )?
    };
    tx.commit()?;
    Ok(json!({"peer":peer,"worker":name,"enabled":enabled,"released_claims":released}))
}

fn generation(tx: &Transaction<'_>, pk: &str, name: &str) -> Result<i64> {
    tx.query_row(
        "SELECT generation FROM worker_access WHERE peer=? AND worker=? AND enabled=1",
        params![pk, name],
        |row| row.get(0),
    )
    .optional()?
    .context("worker access disabled")
}

impl Worker {
    pub fn open(st: &Store, peer: String, name: String, seconds: u32) -> Result<Self> {
        let (tx, pk) = prepare(st, &peer, &name)?;
        let generation = generation(&tx, &pk, &name)?;
        tx.commit()?;
        Ok(Self {
            notice: None,
            peer,
            name,
            lease_ms: i64::from(seconds) * 1000,
            generation,
            work: Arc::new(Pulse::new(&st.home, Topic::Work)),
        })
    }

    // Acquiring the write lock precedes both the authorization and the time check.
    fn transaction<'a>(&self, st: &'a Store) -> Result<(Transaction<'a>, String, i64)> {
        let tx = Transaction::new_unchecked(&st.db, TransactionBehavior::Immediate)?;
        let pk = st.pk(&self.peer)?;
        ensure!(
            generation(&tx, &pk, &self.name)? == self.generation,
            "worker access changed; reconnect"
        );
        Ok((tx, pk, now_ms()))
    }

    fn lookup(&self, tx: &Transaction<'_>, pk: &str, id: &str, now: i64) -> Result<Option<Claim>> {
        let found = tx.query_row(
            "SELECT c.request,c.state,c.expires,i.issued,i.reply,c.answer_hash FROM worker_claims c
             JOIN incoming i ON i.peer=c.peer AND i.id=c.request
             WHERE c.peer=? AND c.worker=? AND c.claim_id=?",
            params![pk, self.name, id],
            |row| Ok(Claim {
                request: row.get(0)?,
                state: row.get(1)?,
                expires: row.get(2)?,
                issued: row.get(3)?,
                reply: row.get(4)?,
                answer_hash: row.get(5)?,
            }),
        ).optional()?;
        let Some(mut claim) = found else {
            return Ok(None);
        };
        if claim.state == "held" && (claim.reply.is_some() || claim.expires <= now) {
            claim.state = if claim.reply.is_some() {
                "answered_elsewhere"
            } else {
                "expired"
            }
            .into();
            tx.execute(
                "UPDATE worker_claims SET state=? WHERE peer=? AND worker=? AND claim_id=?",
                params![claim.state, pk, self.name, id],
            )?;
        }
        Ok(Some(claim))
    }

    fn expiry(&self, now: i64, issued: i64) -> i64 {
        (now + self.lease_ms).min((issued + wire::TTL + 1) * 1000)
    }

    pub fn ready(&self, st: &Store) -> Result<Value> {
        let (tx, pk, _) = self.transaction(st)?;
        tx.commit()?;
        Ok(
            json!({"receiver_key":st.identity.public,"peer":self.peer,"peer_key":pk,
                  "worker":self.name,"scope":"text_requests"}),
        )
    }

    fn claim_once(&self, st: &Store, id: &str, request: Option<&str>) -> Result<Option<Value>> {
        let (tx, pk, now) = self.transaction(st)?;
        let result = if let Some(prior) = self.lookup(&tx, &pk, id, now)? {
            ensure!(
                request.is_none_or(|rid| rid == prior.request),
                "claim already bound to a different request"
            );
            Some(self.assignment(st, &pk, id, &prior)?)
        } else {
            self.take_available(st, &tx, &pk, id, now, request)?
        };
        tx.commit()?;
        if let Some(id) = result
            .as_ref()
            .and_then(|result| result["request_id"].as_str())
        {
            crate::phase_timing::record("worker_claim", id);
        }
        Ok(result)
    }

    fn eligible(
        tx: &Transaction<'_>,
        pk: &str,
        now: i64,
        request: Option<&str>,
        undispatched: bool,
    ) -> Result<Option<(String, i64)>> {
        // Selection does not depend on the recent-inbox display limit or on a
        // client's wall clock. An older worker loses its claim before reassignment.
        const ELIGIBLE: &str = "SELECT i.id,i.issued FROM incoming i WHERE i.peer=?1 AND i.reply IS NULL
                 AND json_extract(i.body,'$.kind')='ask' AND json_extract(i.body,'$.artifact') IS NULL
                 AND json_extract(i.body,'$.request_check') IS NOT 1 AND i.issued>=?2
                 AND NOT EXISTS (SELECT 1 FROM worker_claims c WHERE c.peer=i.peer AND c.request=i.id
                                 AND c.state='held' AND c.expires>?3)";
        let cutoff = now / 1000 - wire::TTL;
        let read = |row: &rusqlite::Row<'_>| Ok((row.get::<_, String>(0)?, row.get::<_, i64>(1)?));
        let pending = if undispatched {
            " AND i.notification IS NULL AND i.seen=0"
        } else {
            ""
        };
        let row = if let Some(rid) = request {
            tx.query_row(
                &format!("{ELIGIBLE} AND i.id=?4"),
                params![pk, cutoff, now, rid],
                read,
            )
        } else {
            tx.query_row(
                &format!("{ELIGIBLE}{pending} ORDER BY i.rowid LIMIT 1"),
                params![pk, cutoff, now],
                read,
            )
        }
        .optional()?;
        Ok(row)
    }

    // Persist the intent before releasing the notice to a native launcher. A lost
    // response must never silently launch a second native turn for that notice.
    pub fn next_notice(&self, st: &Store, host: &str, wait: u64) -> Result<Value> {
        let binding: (String, String, String) =
            st.db
                .query_row("SELECT host,thread,project FROM config", [], |r| {
                    Ok((r.get(0)?, r.get(1)?, r.get(2)?))
                })?;
        ensure!(
            binding.0 == host,
            "receiver host differs from profile binding"
        );
        let result = self.poll(wait, &AtomicBool::new(false), || {
            let (tx, pk, now) = self.transaction(st)?;
            let reserved: Option<(String, String)> = tx.query_row(
                "SELECT peer,id FROM incoming WHERE notification IN ('reserved_for_receiver','receiver_needs_attention') AND reply IS NULL LIMIT 1",
                [], |r| Ok((r.get(0)?,r.get(1)?)),
            ).optional()?;
            if let Some((owner, rid)) = reserved {
                return Ok(Some(json!({"state":"needs_attention","request_id":(owner==pk).then_some(rid)})));
            }
            let Some((rid, _)) = Self::eligible(&tx, &pk, now, None, true)? else {
                return Ok(None);
            };
            tx.execute(
                "UPDATE incoming SET notification='reserved_for_receiver' WHERE peer=? AND id=? AND notification IS NULL",
                params![pk,rid],
            )?;
            tx.commit()?;
            Ok(Some(json!({"state":"reserved","request_id":rid,"session":binding.1,"project":binding.2})))
        })?;
        Ok(result.unwrap_or_else(|| json!({"state":"empty"})))
    }

    pub fn mark_notice(&self, st: &Store, rid: &str, park: bool) -> Result<Value> {
        let (tx, pk, _) = self.transaction(st)?;
        let state = if park {
            "parked_by_operator"
        } else {
            "receiver_needs_attention"
        };
        ensure!(tx.execute(
            "UPDATE incoming SET notification=?1 WHERE peer=?2 AND id=?3 AND reply IS NULL
             AND (notification IN ('reserved_for_receiver','receiver_needs_attention') OR notification=?1)",
            params![state,pk,rid],
        )? == 1, "no pending reservation for this peer and request");
        tx.commit()?;
        Ok(json!({"state":state,"request_id":rid}))
    }

    pub fn claim_status(&self, st: &Store, id: &str) -> Result<Value> {
        let (tx, pk, now) = self.transaction(st)?;
        let claim = self
            .lookup(&tx, &pk, id, now)?
            .context("unknown claim for this worker")?;
        tx.commit()?;
        Ok(claim.result(id))
    }

    fn take_available(
        &self,
        st: &Store,
        tx: &Transaction<'_>,
        pk: &str,
        id: &str,
        now: i64,
        request: Option<&str>,
    ) -> Result<Option<Value>> {
        let next = Self::eligible(tx, pk, now, request, false)?;
        let Some((request, issued)) = next else {
            return Ok(None);
        };
        let expires = self.expiry(now, issued);
        tx.execute(
            "UPDATE worker_claims SET state='expired' WHERE peer=? AND request=? AND state='held'",
            params![pk, request],
        )?;
        tx.execute(
                "INSERT INTO worker_claims(peer,worker,claim_id,request,state,expires) VALUES(?,?,?,?,'held',?)",
                params![pk, self.name, id, request, expires],
            )?;
        let claim = Claim {
            request,
            issued,
            expires,
            state: "held".into(),
            reply: None,
            answer_hash: None,
        };
        Ok(Some(self.assignment(st, pk, id, &claim)?))
    }

    fn assignment(&self, st: &Store, sender: &str, id: &str, claim: &Claim) -> Result<Value> {
        let mut result = claim.result(id);
        if claim.state == "held" {
            let read = st.read(&self.peer, &claim.request)?;
            // These authenticated public keys have fixed-width hex encodings.
            // Keep the exact request spelling used by the receiver's inbox.
            result["idempotency_key"] = wire::hash(
                format!(
                    "handoff-effect-v1/{}/{}/{}",
                    st.identity.public, sender, claim.request
                )
                .as_bytes(),
            )
            .into();
            result["peer"] = json!(self.peer);
            result["message"] = read["message"].clone();
        }
        Ok(result)
    }

    pub fn claim(
        &self,
        st: &Store,
        id: &str,
        request: Option<&str>,
        wait: u64,
        cancelled: &AtomicBool,
    ) -> Result<Value> {
        Ok(self
            .poll(wait, cancelled, || self.claim_once(st, id, request))?
            .unwrap_or_else(|| {
                let state = if cancelled.load(Ordering::Relaxed) {
                    "cancelled"
                } else {
                    "empty"
                };
                json!({"state":state,"claim_id":id})
            }))
    }

    fn poll(
        &self,
        wait: u64,
        cancelled: &AtomicBool,
        mut next: impl FnMut() -> Result<Option<Value>>,
    ) -> Result<Option<Value>> {
        let deadline = Instant::now() + Duration::from_secs(wait);
        while !cancelled.load(Ordering::Relaxed) {
            let seen = self.work.version();
            if let Some(result) = next()? {
                return Ok(Some(result));
            }
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                break;
            }
            self.work
                .wait(seen, remaining.min(Duration::from_millis(150)));
        }
        Ok(None)
    }

    pub fn update(&self, st: &Store, id: &str, renew: bool) -> Result<Value> {
        let (tx, pk, now) = self.transaction(st)?;
        let mut claim = self
            .lookup(&tx, &pk, id, now)?
            .context("unknown claim for this worker")?;
        if claim.state == "held" {
            if renew {
                claim.expires = claim.expires.max(self.expiry(now, claim.issued));
            } else {
                claim.state = "released".into();
            }
            tx.execute(
                "UPDATE worker_claims SET state=?,expires=? WHERE peer=? AND worker=? AND claim_id=?",
                params![claim.state, claim.expires, pk, self.name, id],
            )?;
        }
        tx.commit()?;
        Ok(claim.result(id))
    }

    fn successor(
        &self,
        st: &Store,
        tx: &Transaction<'_>,
        pk: &str,
        completed: &str,
        now: i64,
        replay: bool,
    ) -> Result<Value> {
        if replay {
            let saved: Option<String> = tx.query_row(
                "SELECT next_claim FROM worker_successors WHERE peer=? AND worker=? AND completed_claim=?",
                params![pk, self.name, completed], |row| row.get(0),
            ).optional()?.context("original completion did not request a successor")?;
            let Some(id) = saved else {
                return Ok(json!({"state":"empty"}));
            };
            let claim = self
                .lookup(tx, pk, &id, now)?
                .context("missing successor claim")?;
            return self.assignment(st, pk, &id, &claim);
        }
        let id = uuid::Uuid::new_v4().to_string();
        let next = self.take_available(st, tx, pk, &id, now, None)?;
        tx.execute(
            "INSERT INTO worker_successors(peer,worker,completed_claim,next_claim) VALUES(?,?,?,?)",
            params![pk, self.name, completed, next.as_ref().map(|_| &id)],
        )?;
        Ok(next.unwrap_or_else(|| json!({"state":"empty"})))
    }

    fn finish_held(
        &self,
        st: &Store,
        tx: &Transaction<'_>,
        pk: &str,
        id: &str,
        claim: &mut Claim,
        response: Response<'_>,
    ) -> Result<()> {
        let queued = st.queue_response(tx, &self.peer, &response.body(&claim.request))?;
        claim.reply = Some(queued["id"].as_str().context("missing reply ID")?.into());
        claim.state = "completed".into();
        tx.execute(
            "UPDATE worker_claims SET state='completed',answer_hash=? WHERE peer=? AND worker=? AND claim_id=?",
            params![response.fingerprint(), pk, self.name, id],
        )?;
        Ok(())
    }

    /// The first completed claim identifies the exchange. Its immutable manifest
    /// binds every answer and the requested capacity, including an empty reservation.
    pub fn exchange(&self, st: &Store, answers: &[Completion], capacity: usize) -> Result<Value> {
        ensure!(
            (1..=MAX_BATCH).contains(&answers.len()) && capacity <= MAX_BATCH,
            "invalid exchange size"
        );
        for (i, answer) in answers.iter().enumerate() {
            ensure!(
                !answers[..i].iter().any(|a| a.claim_id == answer.claim_id),
                "duplicate claim in exchange"
            );
            ensure!(
                !answer.answer.trim().is_empty() && answer.answer.len() <= 16384,
                "invalid answer"
            );
        }
        let anchor = answers[0].claim_id.to_string();
        let fingerprint = wire::hash(&serde_json::to_vec(&(answers, capacity))?);
        let (tx, pk, now) = self.transaction(st)?;
        let saved: Option<(String,String)> = tx.query_row(
            "SELECT fingerprint,successors FROM worker_exchanges WHERE peer=? AND worker=? AND first_claim=?",
            params![pk,self.name,anchor], |r| Ok((r.get(0)?,r.get(1)?)),
        ).optional()?;
        if let Some((original, _)) = &saved {
            ensure!(
                *original == fingerprint,
                "exchange retry changed the original arguments"
            );
        }
        let mut completed = Vec::new();
        for answer in answers {
            let id = answer.claim_id.to_string();
            let mut claim = self
                .lookup(&tx, &pk, &id, now)?
                .with_context(|| format!("unknown claim {id}"))?;
            if saved.is_some() {
                ensure!(claim.state == "completed", "missing completed claim {id}");
            } else {
                ensure!(
                    claim.state == "held",
                    "claim {id} is {}; exchange refused",
                    claim.state
                );
                self.finish_held(
                    st,
                    &tx,
                    &pk,
                    &id,
                    &mut claim,
                    Response::Answer(&answer.answer),
                )?;
            }
            completed.push(claim.result(&id));
        }
        let mut next = Vec::new();
        if let Some((_, encoded)) = saved {
            for id in serde_json::from_str::<Vec<String>>(&encoded)? {
                let claim = self
                    .lookup(&tx, &pk, &id, now)?
                    .context("missing exchange successor")?;
                next.push(self.assignment(st, &pk, &id, &claim)?);
            }
        } else {
            let mut ids = Vec::new();
            for _ in 0..capacity {
                let id = uuid::Uuid::new_v4().to_string();
                let Some(assignment) = self.take_available(st, &tx, &pk, &id, now, None)? else {
                    break;
                };
                ids.push(id);
                next.push(assignment);
            }
            tx.execute("INSERT INTO worker_exchanges(peer,worker,first_claim,fingerprint,successors) VALUES(?,?,?,?,?)",
                params![pk,self.name,anchor,fingerprint,serde_json::to_string(&ids)?])?;
        }
        tx.commit()?;
        for result in &completed {
            if let Some(id) = result["request_id"].as_str() {
                crate::phase_timing::record("worker_done", id);
            }
        }
        for result in &next {
            if let Some(id) = result["request_id"].as_str() {
                crate::phase_timing::record("worker_claim", id);
            }
        }
        Topic::Outbox.signal(&st.home);
        Ok(json!({"completed":completed,"next":next}))
    }

    pub fn respond(
        &self,
        st: &Store,
        id: &str,
        response: Response<'_>,
        claim_next: bool,
    ) -> Result<Value> {
        let (tx, pk, now) = self.transaction(st)?;
        let mut claim = self
            .lookup(&tx, &pk, id, now)?
            .context("unknown claim for this worker")?;
        ensure!(
            self.notice
                .as_ref()
                .is_none_or(|rid| rid == &claim.request && !claim_next),
            "claim outside the bound notice"
        );
        let replay = claim.state == "completed";
        match claim.state.as_str() {
            "completed" => ensure!(
                claim.answer_hash.as_ref() == Some(&response.fingerprint()),
                "a different answer was already committed"
            ),
            "held" => self.finish_held(st, &tx, &pk, id, &mut claim, response)?,
            _ => {
                tx.commit()?;
                anyhow::bail!("claim is {}; completion refused", claim.state);
            }
        }
        let mut result = claim.result(id);
        if claim_next {
            result["next"] = self.successor(st, &tx, &pk, id, now, replay)?;
        }
        tx.commit()?;
        Topic::Outbox.signal(&st.home);
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        store,
        wire::{Body, Message},
    };
    use uuid::Uuid;

    #[test]
    fn effect_keys_bind_both_profiles_and_survive_worker_takeover() -> Result<()> {
        let root = tempfile::tempdir()?;
        let origins = [
            wire::Identity::load(&wire::new_secret())?,
            wire::Identity::load(&wire::new_secret())?,
        ];
        let mut all_keys = std::collections::HashSet::new();
        let rid = Uuid::new_v4().to_string();
        for receiver in ["first", "second"] {
            let profile = root.path().join(receiver);
            store::init(&profile, "manual", "thread", root.path(), None)?;
            let st = Store::load(&profile)?;
            for (index, origin) in origins.iter().enumerate() {
                let alias = format!("source-{index}");
                st.pair(&alias, &origin.public, "return-only")?;
                st.receive(
                    &wire::seal(
                        origin,
                        &st.identity.public,
                        &Message {
                            id: rid.clone(),
                            issued: wire::now(),
                            body: Body::Ask {
                                continuation: None,
                                goal: "create ticket".into(),
                                revision: None,
                                artifact: None,
                                request_check: false,
                            },
                        },
                    )?,
                    false,
                )?;
                let old = Worker::open(&st, alias.clone(), "first".into(), 10)?;
                let cid = Uuid::new_v4().to_string();
                let result = old.claim_once(&st, &cid, Some(&rid))?.unwrap();
                let key = result["idempotency_key"].as_str().unwrap().to_owned();
                assert!(all_keys.insert(key.clone()));
                old.update(&st, &cid, false)?;
                let new = Worker::open(&st, alias, "replacement".into(), 10)?;
                let again = new
                    .claim_once(&st, &Uuid::new_v4().to_string(), Some(&rid))?
                    .unwrap();
                assert_eq!(again["idempotency_key"], key);
            }
        }
        Ok(())
    }

    #[test]
    fn failed_claim_commit_rolls_back_the_outgoing_reply() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let home = tmp.path().join("profile");
        store::init(&home, "manual", "worker", tmp.path(), None)?;
        let st = Store::load(&home)?;
        let source = wire::Identity::load(&wire::new_secret())?;
        st.pair("source", &source.public, "return-only")?;
        let id = Uuid::new_v4().to_string();
        st.receive(
            &wire::seal(
                &source,
                &st.identity.public,
                &Message {
                    id: id.clone(),
                    issued: wire::now(),
                    body: Body::Ask {
                        continuation: None,
                        goal: "answer me".into(),
                        revision: None,
                        artifact: None,
                        request_check: false,
                    },
                },
            )?,
            false,
        )?;
        let w = Worker::open(&st, "source".into(), "test".into(), 30)?;
        let claim_id = Uuid::new_v4().to_string();
        assert_eq!(
            w.claim_once(&st, &claim_id, None)?.unwrap()["request_id"],
            id
        );
        st.db.execute_batch(
            "CREATE TEMP TRIGGER fault BEFORE UPDATE OF state ON worker_claims
            WHEN NEW.state='completed' BEGIN SELECT RAISE(ABORT,'simulated commit failure'); END;",
        )?;
        assert!(
            w.respond(&st, &claim_id, Response::Answer("answer"), false)
                .is_err()
        );
        let queued = || {
            st.db.query_row(
                "SELECT count(*) FROM outgoing WHERE json_extract(body,'$.kind')='reply'",
                [],
                |row| row.get::<_, i64>(0),
            )
        };
        assert_eq!(queued()?, 0);
        assert!(st.inbox(None)?[0]["reply_id"].is_null());
        assert_eq!(
            w.claim_once(&st, &claim_id, None)?.unwrap()["state"],
            "held"
        );
        st.db.execute_batch("DROP TRIGGER fault")?;
        st.db.execute_batch(
            "CREATE TEMP TRIGGER fault BEFORE INSERT ON worker_successors
             BEGIN SELECT RAISE(ABORT,'simulated successor failure'); END;",
        )?;
        assert!(
            w.respond(&st, &claim_id, Response::Answer("answer"), true)
                .is_err()
        );
        assert_eq!(queued()?, 0);
        assert_eq!(
            w.claim_once(&st, &claim_id, None)?.unwrap()["state"],
            "held"
        );
        st.db.execute_batch("DROP TRIGGER fault")?;
        let next_request = Uuid::new_v4().to_string();
        st.receive(
            &wire::seal(
                &source,
                &st.identity.public,
                &Message {
                    id: next_request.clone(),
                    issued: wire::now(),
                    body: Body::Ask {
                        continuation: None,
                        goal: "next".into(),
                        revision: None,
                        artifact: None,
                        request_check: false,
                    },
                },
            )?,
            false,
        )?;
        st.db.execute_batch(
            "CREATE TEMP TRIGGER fault BEFORE INSERT ON worker_exchanges
            BEGIN SELECT RAISE(ABORT,'simulated failure after reservation'); END;",
        )?;
        let batch = [Completion {
            claim_id: Uuid::parse_str(&claim_id)?,
            answer: "answer".into(),
        }];
        assert!(w.exchange(&st, &batch, 4).is_err());
        assert_eq!(queued()?, 0);
        assert_eq!(
            w.claim_once(&st, &claim_id, None)?.unwrap()["state"],
            "held"
        );
        let count: i64 = st.db.query_row(
            "SELECT count(*) FROM worker_claims WHERE request=?",
            [&next_request],
            |row| row.get(0),
        )?;
        assert_eq!(count, 0);
        st.db.execute_batch("DROP TRIGGER fault")?;
        let done = w.respond(&st, &claim_id, Response::Answer("answer"), false)?;
        assert_eq!(
            w.respond(&st, &claim_id, Response::Answer("answer"), false)?,
            done
        );
        assert!(
            w.respond(&st, &claim_id, Response::Answer("answer"), true)
                .is_err()
        );
        assert_eq!(queued()?, 1);
        Ok(())
    }
}
