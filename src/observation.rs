//! Opt-in snapshots of one authenticated peer's original request.
use crate::{Store, transport, wire::*};
use anyhow::{Context, Result, ensure};
use rusqlite::{OptionalExtension, TransactionBehavior, params};
use serde_json::{Value, json};
use uuid::Uuid;

pub fn set_access(st: &Store, peer: &str, enabled: bool) -> Result<Value> {
    let tx = rusqlite::Transaction::new_unchecked(&st.db, TransactionBehavior::Immediate)?;
    let pk = st.pk(peer)?;
    tx.execute_batch("CREATE TABLE IF NOT EXISTS observation_access(peer TEXT PRIMARY KEY)")?;
    if enabled {
        tx.execute(
            "INSERT OR IGNORE INTO observation_access(peer) VALUES(?)",
            [pk],
        )?;
    } else {
        tx.execute("DELETE FROM observation_access WHERE peer=?", [pk])?;
    }
    tx.commit()?;
    Ok(json!({"peer":peer,"share_request_status":enabled}))
}

pub fn respond(st: &Store, query: &Packet) -> Result<Packet> {
    let msg = open(&st.identity, query)?;
    let Body::Observe { request } = msg.body else {
        anyhow::bail!("expected observation query")
    };
    // One database snapshot checks the current grant, peer key and request ownership.
    let (seen, reply, notice): (bool, Option<String>, Option<String>) = st
        .db
        .query_row(
            "SELECT i.seen,i.reply,i.notification FROM incoming i JOIN peers p ON p.pk=i.peer
         JOIN observation_access g ON g.peer=p.pk WHERE p.enabled=1 AND i.peer=? AND i.id=?
         AND i.issued>=? AND json_extract(i.body,'$.kind')='ask'",
            params![query.from, request, now() - TTL],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .optional()?
        .context("observation unavailable")?;
    let stage = if reply.is_some() {
        Stage::ReplyCommitted
    } else {
        match notice.as_deref() {
            Some("parked_by_operator") => Stage::Parked,
            Some("receiver_needs_attention") => Stage::NeedsAttention,
            _ if seen => Stage::Opened,
            Some("reserved_for_receiver") => Stage::WakeReserved,
            _ => Stage::Stored,
        }
    };
    seal(
        &st.identity,
        &query.from,
        &Message {
            id: Uuid::new_v4().to_string(),
            issued: now(),
            body: Body::Observation {
                request,
                query: msg.id,
                stage,
            },
        },
    )
}

pub fn observe(st: &Store, id: &str) -> Result<Value> {
    let (peer, route) = transport::request_route(st, id)?;
    ensure!(
        route.starts_with("socket:") || route.starts_with("ssh:"),
        "observation requires a socket or SSH route"
    );
    let challenge = Uuid::new_v4().to_string();
    let q = seal(
        &st.identity,
        &peer,
        &Message {
            id: challenge.clone(),
            issued: now(),
            body: Body::Observe { request: id.into() },
        },
    )?;
    let envelope = transport::exchange(&route, &json!({"observe":q}).to_string())?;
    ensure!(envelope["ok"] == true, "peer observation unavailable");
    let packet: Packet = serde_json::from_value(envelope["observation"].clone())?;
    ensure!(packet.from == peer, "unexpected observation peer");
    let message = open(&st.identity, &packet)?;
    let Body::Observation {
        request,
        query,
        stage,
    } = message.body
    else {
        anyhow::bail!("unexpected observation response")
    };
    ensure!(
        query == challenge && request == id,
        "observation does not match the current query"
    );
    ensure!(
        transport::request_route(st, id)?.0 == peer,
        "peer access changed during observation"
    );
    let mut local = st.status(id)?;
    local["peer_observation"] = json!({"stage":stage,"peer_timestamp":message.issued});
    Ok(local)
}
