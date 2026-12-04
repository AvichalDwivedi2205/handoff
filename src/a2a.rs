//! A2A 1.0 text handoffs. The gateway shares the profile's durable outbox;
//! the ordinary delivery service owns transport retries and return collection.
use crate::{
    Store,
    wire::{self, Body},
};
use anyhow::{Context, Result, ensure};
use axum::{
    Json, Router,
    body::Bytes,
    extract::{DefaultBodyLimit, State},
    http::{HeaderMap, HeaderValue, StatusCode, Uri, header},
    response::{
        IntoResponse, Response, Sse,
        sse::{Event, KeepAlive},
    },
    routing::{get, post},
};
use rusqlite::{Connection, OpenFlags, OptionalExtension, TransactionBehavior, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    net::SocketAddr,
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    time::Duration,
};
use subtle::ConstantTimeEq;
use tokio::sync::Semaphore;
use uuid::Uuid;

const TASK_SCHEMA: &str = "BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS a2a_tasks(scope TEXT NOT NULL,message TEXT NOT NULL,fingerprint TEXT NOT NULL,id TEXT NOT NULL UNIQUE,context TEXT NOT NULL,failed INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(scope,message));
        CREATE TABLE IF NOT EXISTS a2a_turns(scope TEXT NOT NULL,message TEXT NOT NULL,fingerprint TEXT NOT NULL,root TEXT NOT NULL REFERENCES a2a_tasks(id),previous TEXT NOT NULL UNIQUE, turn TEXT NOT NULL UNIQUE,PRIMARY KEY(scope,message));
        CREATE INDEX IF NOT EXISTS a2a_turn_root ON a2a_turns(root);
        CREATE TABLE IF NOT EXISTS a2a_status_times(
            subject TEXT NOT NULL, failure INTEGER NOT NULL,
            recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
            PRIMARY KEY(subject,failure));
        CREATE TRIGGER IF NOT EXISTS a2a_record_return AFTER INSERT ON returns
        WHEN EXISTS(SELECT 1 FROM a2a_tasks WHERE id=NEW.request)
          OR EXISTS(SELECT 1 FROM a2a_turns WHERE turn=NEW.request)
        BEGIN INSERT INTO a2a_status_times(subject,failure) VALUES(NEW.request,0); END;
        CREATE TRIGGER IF NOT EXISTS a2a_record_failure AFTER UPDATE OF failed ON a2a_tasks
        WHEN OLD.failed=0 AND NEW.failed=1
        BEGIN INSERT INTO a2a_status_times(subject,failure) VALUES(NEW.id,1); END;
        COMMIT";

struct Gateway {
    reads: Readers,
    store: Mutex<Store>,
    peer: String,
    scope: String,
    credential: [u8; 32],
    read_credential: Option<[u8; 32]>,
    discovery: AgentCard,
    requests: Semaphore,
    waits: Semaphore,
    streams: Arc<Semaphore>,
    replies: Option<tokio::sync::watch::Receiver<()>>,
}

#[derive(Debug)]
struct Fault(i32, &'static str);
type Rpc<T> = std::result::Result<T, Fault>;
const INVALID: Fault = Fault(-32602, "Invalid parameters for this text handoff");
const INTERNAL: Fault = Fault(-32603, "Local handoff store unavailable");
const MISSING: Fault = Fault(-32001, "Task not found");
const UNSUPPORTED: Fault = Fault(-32004, "Operation not supported by this text handoff");
const MEDIA: Fault = Fault(
    -32005,
    "Expected one text/plain part, up to 16384 UTF-8 bytes",
);

fn field<'a>(obj: &'a Value, name: &str) -> Rpc<&'a str> {
    obj[name]
        .as_str()
        .filter(|s| !s.is_empty() && s.len() <= 512)
        .ok_or(INVALID)
}

impl Fault {
    fn envelope(self, id: &Value) -> Value {
        let mut error = json!({"code":self.0,"message":self.1});
        let reason = match self.0 {
            -32001 => "TASK_NOT_FOUND",
            -32002 => "TASK_NOT_CANCELABLE",
            -32003 => "PUSH_NOTIFICATION_NOT_SUPPORTED",
            -32004 => "UNSUPPORTED_OPERATION",
            -32005 => "CONTENT_TYPE_NOT_SUPPORTED",
            -32007 => "EXTENDED_AGENT_CARD_NOT_CONFIGURED",
            -32009 => "VERSION_NOT_SUPPORTED",
            _ => return json!({"jsonrpc":"2.0","id":id,"error":error}),
        };
        error["data"] = json!([{
            "@type":"type.googleapis.com/google.rpc.ErrorInfo",
            "domain":"a2a-protocol.org","reason":reason
        }]);
        json!({"jsonrpc":"2.0","id":id,"error":error})
    }
}

fn rpc_error(id: &Value, fault: Fault) -> Response {
    Json(fault.envelope(id)).into_response()
}

const QUESTION_BINDING: &str =
    "https://github.com/AvichalDwivedi2205/handoff/blob/main/extensions/question-binding-v1.md";
const EXTENSION_HEADER: &str = "a2a-extensions";

fn question_binding(msg: &Value, active: bool) -> Rpc<()> {
    let guard = msg["metadata"].get(QUESTION_BINDING);
    if let Some(extensions) = msg.get("extensions").filter(|v| !v.is_null()) {
        let items = extensions.as_array().ok_or(INVALID)?;
        if items.iter().any(|uri| uri != QUESTION_BINDING) {
            return Err(UNSUPPORTED);
        }
        if !items.is_empty() && !active {
            return Err(Fault(
                -32602,
                "Question binding requires A2A-Extensions activation",
            ));
        }
    }
    if !active && guard.is_none() {
        return Ok(());
    }
    if !active {
        return Err(Fault(
            -32602,
            "Question binding requires A2A-Extensions activation",
        ));
    }
    if field(msg, "taskId")?.trim().is_empty() {
        return Err(INVALID);
    }
    let object = guard
        .and_then(Value::as_object)
        .filter(|g| g.len() == 1)
        .ok_or(Fault(-32602, "Expected one question binding"))?;
    object
        .get("expectedQuestionMessageId")
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty() && s.len() <= 512)
        .ok_or(Fault(-32602, "Expected a question message ID"))?;
    Ok(())
}

struct AgentCard {
    body: Bytes,
    etag: HeaderValue,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct AgentSkill {
    id: String,
    name: String,
    description: String,
    tags: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    examples: Vec<String>,
}

fn load_skills(path: Option<&Path>) -> Result<Value> {
    let Some(path) = path else {
        return Ok(
            json!([{"id":"text-handoff","name":"Text handoff","description":"Submit one text part and read the paired recipient's reply.","tags":["handoff"]}]),
        );
    };
    ensure!(path.is_file(), "skills file must be a local regular file");
    let contents = crate::store::read_bounded(path, 64 * 1024)
        .context("cannot read skills file (64 KiB maximum)")?;
    let skills: Vec<AgentSkill> =
        serde_json::from_slice(&contents).context("invalid skills JSON")?;
    ensure!((1..=32).contains(&skills.len()), "expected 1–32 skills");
    let text = |s: &str, max: usize| !s.trim().is_empty() && s.len() <= max;
    let mut ids = HashSet::new();
    for (index, skill) in skills.iter().enumerate() {
        let pos = index + 1;
        ensure!(
            text(&skill.id, 128),
            "skill {pos} requires an id of 1–128 bytes"
        );
        ensure!(ids.insert(&skill.id), "skill {pos} has a duplicate id");
        ensure!(
            text(&skill.name, 256),
            "skill {pos} requires a name of 1–256 bytes"
        );
        ensure!(
            text(&skill.description, 4096),
            "skill {pos} requires a description of 1–4096 bytes"
        );
        for (field, entries, max) in [
            ("tags", &skill.tags, 128),
            ("examples", &skill.examples, 4096),
        ] {
            ensure!(
                entries.len() <= 16 && entries.iter().all(|s| text(s, max)),
                "skill {pos} {field} must contain at most 16 nonblank strings of at most {max} bytes"
            );
        }
    }
    Ok(serde_json::to_value(skills)?)
}

impl AgentCard {
    fn new(endpoint: &str, skills: Value) -> Self {
        let card = json!({
            "name":"Handoff", "description":"Send a text task to the paired workspace, answer requests for input, and retrieve its result.",
            "version":env!("CARGO_PKG_VERSION"),
            "supportedInterfaces":[{"url":endpoint,"protocolBinding":"JSONRPC","protocolVersion":"1.0"}],
            "defaultInputModes":["text/plain"],"defaultOutputModes":["text/plain"],
            "capabilities":{"streaming":true,"pushNotifications":false,"extensions":[{
                "uri":QUESTION_BINDING,"required":false,"description":"Condition a follow-up on the open question message ID."
            }]},
            "securitySchemes":{"access":{"httpAuthSecurityScheme":{"scheme":"Bearer"}}},
            "securityRequirements":[{"schemes":{"access":{"list":[]}}}],
            "skills":skills
        });
        let body = Bytes::from(card.to_string());
        let etag = format!("\"{}\"", wire::hash(&body))
            .parse()
            .expect("SHA-256 is a valid entity tag");
        Self { body, etag }
    }
}

async fn card(State(g): State<Arc<Gateway>>, request: HeaderMap) -> Response {
    let card = &g.discovery;
    // GET and HEAD use weak comparison. A wildcard is valid only as the whole condition.
    let unchanged = request.get_all(header::IF_NONE_MATCH).iter().any(|value| {
        let list = value.as_bytes().trim_ascii();
        list == b"*"
            || list
                .split(|&c| c == b',')
                .map(<[u8]>::trim_ascii)
                .any(|tag| tag.strip_prefix(b"W/").unwrap_or(tag) == card.etag.as_bytes())
    });
    let mut response = if unchanged {
        StatusCode::NOT_MODIFIED.into_response()
    } else {
        (
            [(header::CONTENT_TYPE, "application/json")],
            card.body.clone(),
        )
            .into_response()
    };
    let headers = response.headers_mut();
    headers.insert(header::ETAG, card.etag.clone());
    headers.insert(
        header::CACHE_CONTROL,
        HeaderValue::from_static("public, max-age=300"),
    );
    response
}

const MAX_HISTORY: usize = 32;

fn history_limit(value: &Value) -> Rpc<usize> {
    if value.is_null() {
        return Ok(0);
    }
    value
        .as_u64()
        .filter(|n| *n <= i32::MAX as u64)
        .map(|n| (n as usize).min(MAX_HISTORY))
        .ok_or(INVALID)
}

fn task(
    st: &Store,
    scope: &str,
    id: &str,
    turn: Option<&str>,
    history: usize,
) -> Rpc<TaskSnapshot> {
    let read = || read_snapshot(&st.db, scope, id, turn, history);
    let tx = st.db.unchecked_transaction().map_err(|_| INTERNAL)?;
    let snapshot = read()?;
    tx.commit().map_err(|_| INTERNAL)?;
    if !snapshot.needs_expiry_pin {
        return Ok(snapshot);
    }
    // Only expiration needs a writer. Re-read after acquiring it, since a
    // response or valid continuation may have committed during the first read.
    let tx = rusqlite::Transaction::new_unchecked(&st.db, TransactionBehavior::Immediate)
        .map_err(|_| INTERNAL)?;
    let mut snapshot = read()?;
    if snapshot.needs_expiry_pin {
        pin_failure(&tx, id)?;
        snapshot = read()?;
    }
    tx.commit().map_err(|_| INTERNAL)?;
    Ok(snapshot)
}

fn read_snapshot(
    db: &Connection,
    scope: &str,
    id: &str,
    turn: Option<&str>,
    history: usize,
) -> Rpc<TaskSnapshot> {
    let mut snapshot = task_snapshot(db, scope, id, turn)?;
    if history > 0 {
        snapshot.view["history"] = Value::Array(task_history(db, scope, id, &snapshot, history)?);
    }
    Ok(snapshot)
}

fn pin_failure(tx: &rusqlite::Transaction<'_>, id: &str) -> Rpc<()> {
    tx.execute("UPDATE a2a_tasks SET failed=1 WHERE id=?", [id])
        .map_err(|_| INTERNAL)?;
    Ok(())
}

#[derive(Debug)]
struct TaskSnapshot {
    expires_at: Option<i64>,
    view: Value,
    current: String,
    needs_expiry_pin: bool,
}

// Follow the linked turns backwards within the already-authorized snapshot. Each
// turn contributes at least its user message, so at most 'limit' turns are needed.
fn task_history(
    db: &Connection,
    scope: &str,
    root: &str,
    snapshot: &TaskSnapshot,
    limit: usize,
) -> Rpc<Vec<Value>> {
    let mut statement = db.prepare_cached(
        "WITH RECURSIVE recent(turn, depth) AS (
            VALUES (?2, 0)
            UNION ALL
            SELECT t.previous, r.depth + 1 FROM recent r
            JOIN a2a_turns t ON t.turn=r.turn AND t.root=?1 AND t.scope=?3
            WHERE r.depth + 1 < ?4
         )
         SELECT r.depth, COALESCE(t.message, a.message), json_extract(o.body, '$.goal'),
                i.id, json_extract(i.body, '$.text')
         FROM recent r
         JOIN outgoing o ON o.id=r.turn
         JOIN outgoing origin ON origin.id=?1 AND origin.peer=o.peer
         LEFT JOIN a2a_turns t ON t.turn=r.turn AND t.root=?1 AND t.scope=?3
         LEFT JOIN a2a_tasks a ON a.id=r.turn AND a.id=?1 AND a.scope=?3
         LEFT JOIN returns ret ON ret.request=r.turn AND ret.peer=o.peer
         LEFT JOIN incoming i ON i.id=ret.reply AND i.peer=ret.peer AND json_extract(i.body,'$.kind')='turn_status'
         ORDER BY r.depth"
    ).map_err(|_| INTERNAL)?;
    let message = |id: String, role: &str, text: String| {
        json!({
            "messageId":id,"taskId":root,"contextId":snapshot.view["contextId"],"role":role,"parts":[{"text":text}]
        })
    };
    let mut result = Vec::with_capacity(limit);
    let mut rows = statement
        .query(params![root, snapshot.current, scope, limit])
        .map_err(|_| INTERNAL)?;
    while let Some(row) = rows.next().map_err(|_| INTERNAL)? {
        let depth: usize = row.get(0).map_err(|_| INTERNAL)?;
        // A final failure can be pinned before a late question arrives. Include a
        // current agent message only if this same snapshot actually exposes it.
        if (depth != 0 || snapshot.view["status"]["message"].is_object())
            && let Some(reply) = row.get::<_, Option<String>>(3).map_err(|_| INTERNAL)?
        {
            result.push(message(
                reply,
                "ROLE_AGENT",
                row.get(4).map_err(|_| INTERNAL)?,
            ));
        }
        if result.len() < limit {
            result.push(message(
                row.get(1).map_err(|_| INTERNAL)?,
                "ROLE_USER",
                row.get(2).map_err(|_| INTERNAL)?,
            ));
        }
        if result.len() == limit {
            break;
        }
    }
    result.reverse();
    Ok(result)
}

struct StoredTurn {
    context: String,
    failed: bool,
    latest: String,
    response_id: Option<String>,
    recorded_at: Option<String>,
    custody: String,
    issued: i64,
    reply: Option<String>,
}

// Caller holds a SQLite transaction so scope, current turn and its result agree.
fn task_snapshot(db: &Connection, scope: &str, id: &str, turn: Option<&str>) -> Rpc<TaskSnapshot> {
    // Scope the root first. Submitted times are the origin's durable outbox times.
    // Every other time comes from the origin transaction that accepted the return
    // or pinned the failure. Pre-upgrade returns may have no such observation.
    let mut lookup = db.prepare_cached(
        "WITH scoped AS MATERIALIZED (
            SELECT a.context,a.failed,o.peer,COALESCE(
                (SELECT turn FROM a2a_turns WHERE root=a.id ORDER BY rowid DESC LIMIT 1),a.id
            ) AS latest
            FROM a2a_tasks a JOIN outgoing o ON o.id=a.id JOIN peers p ON p.pk=o.peer AND p.enabled=1
            WHERE a.scope=?1 AND a.id=?2
         )
         SELECT s.context,s.failed,s.latest,r.reply,
                CASE WHEN r.reply IS NULL AND NOT(s.failed AND o.id=s.latest)
                     THEN strftime('%Y-%m-%dT%H:%M:%SZ',o.issued,'unixepoch') ELSE c.recorded_at END,
                o.state,o.issued,i.body
         FROM scoped s JOIN outgoing o ON o.id=COALESCE(?3,s.latest) AND o.peer=s.peer
         LEFT JOIN returns r ON r.request=o.id AND r.peer=o.peer
         LEFT JOIN incoming i ON i.id=r.reply AND i.peer=r.peer
         LEFT JOIN a2a_status_times c ON c.failure=(s.failed AND o.id=s.latest)
              AND c.subject=CASE WHEN s.failed AND o.id=s.latest THEN ?2 ELSE o.id END"
    ).map_err(|_| INTERNAL)?;
    let stored = lookup
        .query_row(params![scope, id, turn], |r| {
            Ok(StoredTurn {
                context: r.get(0)?,
                failed: r.get(1)?,
                latest: r.get(2)?,
                response_id: r.get(3)?,
                recorded_at: r.get(4)?,
                custody: r.get(5)?,
                issued: r.get(6)?,
                reply: r.get(7)?,
            })
        })
        .optional()
        .map_err(|_| INTERNAL)?
        .ok_or(MISSING)?;
    let current = turn.unwrap_or(&stored.latest);
    let is_latest = current == stored.latest;
    if !is_latest {
        // A continuation can commit before a subscriber wakes. The previous
        // turn's reply is immutable and still belongs to that stream.
        let belongs: bool = db
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM a2a_turns WHERE root=? AND previous=?)",
                params![id, current],
                |row| row.get(0),
            )
            .map_err(|_| INTERNAL)?;
        if !belongs {
            return Err(MISSING);
        }
    }
    let reply: Value = stored
        .reply
        .as_deref()
        .map(serde_json::from_str)
        .transpose()
        .map_err(|_| INTERNAL)?
        .unwrap_or(Value::Null);
    let needs_expiry_pin = is_latest
        && !stored.failed
        && wire::expired(stored.issued)
        && (reply.is_null() || reply["state"] == "input_required");
    let expired_failure = (is_latest && stored.failed) || needs_expiry_pin;
    let reported_state = match (reply["kind"].as_str(), reply["state"].as_str()) {
        (Some("turn_status"), Some("input_required")) => Some("TASK_STATE_INPUT_REQUIRED"),
        (Some("turn_status"), Some("canceled")) => Some("TASK_STATE_CANCELED"),
        (Some("turn_status"), Some("failed")) => Some("TASK_STATE_FAILED"),
        _ => None,
    };
    let state = if expired_failure {
        "TASK_STATE_FAILED"
    } else if let Some(state) = reported_state {
        state
    } else if reply["answer"].is_string() {
        "TASK_STATE_COMPLETED"
    } else {
        // A custody receipt says nothing about whether a human or agent has started work.
        "TASK_STATE_SUBMITTED"
    };
    let mut task = json!({"id":id,"contextId":stored.context,"status":{"state":state},"metadata":{"handoffCustody":stored.custody}});
    if let Some(timestamp) = stored.recorded_at.filter(|_| !needs_expiry_pin) {
        task["status"]["timestamp"] = timestamp.into();
    }
    if state == "TASK_STATE_COMPLETED" {
        task["artifacts"] =
            json!([{"artifactId":id,"name":"Reply","parts":[{"text":reply["answer"]}]}]);
    }
    if !expired_failure && reported_state.is_some() {
        let response_id = stored.response_id.ok_or(INTERNAL)?;
        task["status"]["message"] = json!({"messageId":response_id,"taskId":id,"contextId":stored.context,
            "role":"ROLE_AGENT","parts":[{"text":reply["text"]}]});
    }
    Ok(TaskSnapshot {
        view: task,
        expires_at: (is_latest
            && !expired_failure
            && (reply.is_null() || reported_state == Some("TASK_STATE_INPUT_REQUIRED")))
        .then(|| stored.issued.saturating_add(wire::TTL)),
        current: current.to_owned(),
        needs_expiry_pin,
    })
}

fn submit(st: &Store, g: &Gateway, pk: &str, p: &Value, pin_new_turn: bool) -> Rpc<TaskSnapshot> {
    let msg = &p["message"];
    let msg_id = field(msg, "messageId")?;
    if msg["role"] != "ROLE_USER" || !msg.is_object() {
        return Err(INVALID);
    }
    let target = match msg.get("taskId").filter(|v| !v.is_null()) {
        None => None,
        Some(v) if v.as_str() == Some("") => None,
        Some(_) => Some(field(msg, "taskId")?),
    };
    let parts = msg["parts"].as_array().ok_or(MEDIA)?;
    let [part] = parts.as_slice() else {
        return Err(MEDIA);
    };
    if !part["raw"].is_null()
        || !part["url"].is_null()
        || !part["data"].is_null()
        || part["mediaType"]
            .as_str()
            .is_some_and(|v| !v.is_empty() && v != "text/plain")
    {
        return Err(MEDIA);
    }
    let goal = part["text"]
        .as_str()
        .filter(|t| !t.trim().is_empty() && t.len() <= 16384)
        .ok_or(MEDIA)?;
    let cfg = &p["configuration"];
    if (!cfg.is_null() && !cfg.is_object())
        || cfg
            .get("returnImmediately")
            .is_some_and(|v| !v.is_boolean())
        || cfg
            .get("acceptedOutputModes")
            .is_some_and(|v| !v.is_array())
    {
        return Err(INVALID);
    }
    if !cfg["taskPushNotificationConfig"].is_null() {
        return Err(Fault(-32003, "Push notifications unavailable"));
    }
    if let Some(modes) = cfg["acceptedOutputModes"].as_array()
        && !modes.is_empty()
        && !modes
            .iter()
            .any(|m| m == "text/plain" || m == "text/*" || m == "*/*")
    {
        return Err(MEDIA);
    }
    if msg["referenceTaskIds"]
        .as_array()
        .is_some_and(|v| !v.is_empty())
    {
        return Err(UNSUPPORTED);
    }
    let context = match msg.get("contextId") {
        None => None,
        Some(v) if v.as_str() == Some("") => None,
        Some(_) => Some(field(msg, "contextId")?),
    };
    let fingerprint = wire::hash(&serde_json::to_vec(msg).map_err(|_| INTERNAL)?);
    let tx = rusqlite::Transaction::new_unchecked(&st.db, TransactionBehavior::Immediate)
        .map_err(|_| INTERNAL)?;
    let old: Option<(String, String)> = tx
        .query_row(
            "SELECT id,fingerprint FROM a2a_tasks WHERE scope=?1 AND message=?2
             UNION ALL SELECT root,fingerprint FROM a2a_turns WHERE scope=?1 AND message=?2",
            params![g.scope, msg_id],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()
        .map_err(|_| INTERNAL)?;
    let (id, turn) = if let Some((id, original)) = old {
        if original != fingerprint {
            return Err(Fault(-32602, "Message ID already has different content"));
        }
        (id, None)
    } else {
        let turn = Uuid::new_v4().to_string();
        let continuation = if let Some(root) = target {
            let snapshot = task_snapshot(&st.db, &g.scope, root, None)?;
            if context.is_some_and(|cid| snapshot.view["contextId"] != cid) {
                return Err(Fault(-32602, "Context does not match the task"));
            }
            if snapshot.view["status"]["state"] != "TASK_STATE_INPUT_REQUIRED" {
                if snapshot.needs_expiry_pin {
                    pin_failure(&tx, root)?;
                    tx.commit().map_err(|_| INTERNAL)?;
                }
                return Err(Fault(-32004, "This task is not waiting for input"));
            }
            if let Some(expected) =
                msg["metadata"][QUESTION_BINDING].get("expectedQuestionMessageId")
                && snapshot.view["status"]["message"]["messageId"] != *expected
            {
                return Err(Fault(
                    -32004,
                    "The observed question is no longer open; retrieve the task",
                ));
            }
            let previous = snapshot.current;
            tx.execute("INSERT INTO a2a_turns(scope,message,fingerprint,root,previous,turn) VALUES(?,?,?,?,?,?)",
                params![g.scope,msg_id,fingerprint,root,previous,turn]).map_err(|_|INTERNAL)?;
            Some(wire::Continuation {
                task: root.into(),
                previous,
            })
        } else {
            let context = context
                .map(str::to_owned)
                .unwrap_or_else(|| Uuid::new_v4().to_string());
            tx.execute(
                "INSERT INTO a2a_tasks(scope,message,fingerprint,id,context) VALUES(?,?,?,?,?)",
                params![g.scope, msg_id, fingerprint, turn, context],
            )
            .map_err(|_| INTERNAL)?;
            None
        };
        let route: String = tx
            .query_row(
                "SELECT route FROM peers WHERE pk=? AND enabled=1",
                [pk],
                |r| r.get(0),
            )
            .map_err(|_| INTERNAL)?;
        if route == "return-only" {
            return Err(UNSUPPORTED);
        }
        st.queue(
            &tx,
            pk,
            &turn,
            &Body::Ask {
                continuation,
                goal: goal.into(),
                request_check: false,
                revision: None,
                artifact: None,
            },
        )
        .map_err(|_| INTERNAL)?;
        (
            target.unwrap_or(&turn).to_owned(),
            pin_new_turn.then_some(turn),
        )
    };
    tx.commit().map_err(|_| INTERNAL)?;
    crate::phase_timing::record("ask_queued", &id);
    crate::pulse::Topic::Outbox.signal(&st.home);
    task(st, &g.scope, &id, turn.as_deref(), 0)
}

enum Operation {
    Send {
        params: Value,
        pin_new_turn: bool,
    },
    Read {
        id: String,
        turn: Option<String>,
        history: usize,
    },
}

type TaskJson = Arc<serde_json::value::RawValue>;

struct CachedTask {
    json: TaskJson,
    expires_at: Option<i64>,
}

struct Reader {
    db: Connection,
    version: i64,
    entries: HashMap<(String, usize), CachedTask>,
    bytes: usize,
}

impl Reader {
    fn new(home: &Path) -> Rpc<Self> {
        let db =
            Connection::open_with_flags(home.join("state.db"), OpenFlags::SQLITE_OPEN_READ_ONLY)
                .map_err(|_| INTERNAL)?;
        Ok(Self {
            db,
            version: -1,
            entries: HashMap::new(),
            bytes: 0,
        })
    }

    fn clear(&mut self) {
        self.entries.clear();
        self.bytes = 0;
    }

    fn get(&mut self, g: &Gateway, id: String, history: usize) -> Rpc<TaskJson> {
        // SQLite data_version is local to a connection. This connection never
        // writes, so all committed changes (including revocations) invalidate it.
        let version = self
            .db
            .prepare_cached("PRAGMA data_version")
            .map_err(|_| INTERNAL)?
            .query_row([], |row| row.get(0))
            .map_err(|_| INTERNAL)?;
        if self.version != version {
            self.clear();
            self.version = version;
        }
        let key = (id, history);
        if let Some(entry) = self.entries.get(&key)
            && entry
                .expires_at
                .is_none_or(|deadline| wire::now() <= deadline)
        {
            return Ok(Arc::clone(&entry.json));
        }

        let tx = self.db.transaction().map_err(|_| INTERNAL)?;
        tx.prepare_cached("SELECT 1 FROM peers WHERE name=? AND enabled=1")
            .map_err(|_| INTERNAL)?
            .query_row([&g.peer], |_| Ok(()))
            .optional()
            .map_err(|_| INTERNAL)?
            .ok_or(MISSING)?;
        let mut snapshot = read_snapshot(&tx, &g.scope, &key.0, None, history)?;
        tx.commit().map_err(|_| INTERNAL)?;
        if snapshot.needs_expiry_pin {
            let st = g.store.lock().map_err(|_| INTERNAL)?;
            st.pk(&g.peer).map_err(|_| MISSING)?;
            snapshot = task(&st, &g.scope, &key.0, None, history)?;
        }
        let json: TaskJson = serde_json::value::to_raw_value(&snapshot.view)
            .map_err(|_| INTERNAL)?
            .into();
        let size = json.get().len();
        if size <= 64 * 1024 {
            if self.entries.len() >= 512 || self.bytes + size > 1024 * 1024 {
                self.clear();
            }
            let old = self.entries.insert(
                key,
                CachedTask {
                    json: Arc::clone(&json),
                    expires_at: snapshot.expires_at,
                },
            );
            self.bytes += size;
            if let Some(old) = old {
                self.bytes -= old.json.get().len();
            }
        }
        Ok(json)
    }
}

struct Readers {
    home: PathBuf,
    idle: Mutex<Vec<Reader>>,
}
impl Readers {
    fn new(home: &Path) -> Self {
        Self {
            home: home.to_owned(),
            idle: Mutex::new(Vec::new()),
        }
    }

    fn get(&self, g: &Gateway, id: String, history: usize) -> Rpc<TaskJson> {
        crate::store::private_dir(&self.home).map_err(|_| INTERNAL)?;
        let available = self.idle.lock().map_err(|_| INTERNAL)?.pop();
        let mut reader = match available {
            Some(reader) => reader,
            None => Reader::new(&self.home)?,
        };
        let result = reader.get(g, id, history);
        let mut idle = self.idle.lock().map_err(|_| INTERNAL)?;
        if idle.len() < 8 {
            idle.push(reader);
        }
        result
    }
}

async fn get_task(g: &Arc<Gateway>, params: &Value, id: &Value, history: usize) -> Response {
    let task_id = match field(params, "id") {
        Ok(value) => value.to_owned(),
        Err(e) => return rpc_error(id, e),
    };
    let g = g.clone();
    let result = tokio::task::spawn_blocking(move || g.reads.get(&g, task_id, history))
        .await
        .unwrap_or(Err(INTERNAL));
    #[derive(Serialize)]
    struct Envelope<'a> {
        jsonrpc: &'a str,
        id: &'a Value,
        result: &'a serde_json::value::RawValue,
    }
    match result {
        Ok(task) => Json(Envelope {
            jsonrpc: "2.0",
            id,
            result: &task,
        })
        .into_response(),
        Err(e) => rpc_error(id, e),
    }
}

async fn database(g: &Arc<Gateway>, op: Operation) -> Rpc<TaskSnapshot> {
    let g = Arc::clone(g);
    tokio::task::spawn_blocking(move || {
        let st = g.store.lock().map_err(|_| INTERNAL)?;
        crate::store::private_dir(&st.home).map_err(|_| INTERNAL)?;
        let pk = st.pk(&g.peer).map_err(|_| MISSING)?;
        match op {
            Operation::Send {
                params,
                pin_new_turn,
            } => submit(&st, &g, &pk, &params, pin_new_turn),
            Operation::Read { id, turn, history } => {
                task(&st, &g.scope, &id, turn.as_deref(), history)
            }
        }
    })
    .await
    .map_err(|_| INTERNAL)?
}

async fn read(g: &Arc<Gateway>, p: &Value, history: usize) -> Rpc<TaskSnapshot> {
    database(
        g,
        Operation::Read {
            id: field(p, "id")?.into(),
            turn: None,
            history,
        },
    )
    .await
}

// Only materialize history when returning a task to a client, and bind it to
// the exact turn that satisfied the send even if a continuation has since arrived.
async fn send_result(
    g: &Arc<Gateway>,
    state: Rpc<TaskSnapshot>,
    history: usize,
) -> Rpc<TaskSnapshot> {
    let snapshot = state?;
    if history == 0 {
        return Ok(snapshot);
    }
    database(
        g,
        Operation::Read {
            id: snapshot.view["id"].as_str().ok_or(INTERNAL)?.into(),
            turn: Some(snapshot.current),
            history,
        },
    )
    .await
}

async fn wait_for_reply(replies: &mut Option<tokio::sync::watch::Receiver<()>>, poll: Duration) {
    if let Some(rx) = replies {
        let _ = tokio::time::timeout(poll, rx.changed()).await;
    } else {
        tokio::time::sleep(poll).await;
    }
}

fn reply_notifications(g: &Gateway) -> Option<tokio::sync::watch::Receiver<()>> {
    let mut replies = g.replies.clone();
    if let Some(rx) = &mut replies {
        rx.mark_unchanged();
    }
    replies
}

fn rpc_event(id: &Value, result: Rpc<Value>) -> Event {
    let data = match result {
        Ok(value) => json!({"jsonrpc":"2.0","id":id,"result":value}),
        Err(fault) => fault.envelope(id),
    };
    Event::default().data(data.to_string())
}

async fn stream_task(
    g: &Arc<Gateway>,
    method: &str,
    p: &Value,
    id: &Value,
    binding: bool,
    history: usize,
) -> Response {
    let Ok(slot) = g.streams.clone().try_acquire_owned() else {
        return (
            StatusCode::TOO_MANY_REQUESTS,
            rpc_error(id, Fault(-32000, "Streaming capacity reached")),
        )
            .into_response();
    };
    let mut replies = reply_notifications(g);
    let initial = if method == "SendStreamingMessage" {
        if let Err(e) = question_binding(&p["message"], binding) {
            return rpc_error(id, e);
        }
        let state = database(
            g,
            Operation::Send {
                params: p.clone(),
                pin_new_turn: true,
            },
        )
        .await;
        send_result(g, state, history).await
    } else {
        read(g, p, 0).await
    };
    let initial = match initial {
        Ok(task) => task,
        Err(e) => return rpc_error(id, e),
    };
    let state = &initial.view["status"]["state"];
    if method == "SubscribeToTask"
        && state != "TASK_STATE_SUBMITTED"
        && state != "TASK_STATE_INPUT_REQUIRED"
    {
        return rpc_error(id, UNSUPPORTED);
    }
    let pending = state == "TASK_STATE_SUBMITTED";
    let root = initial.view["id"]
        .as_str()
        .expect("server task ID")
        .to_owned();
    let g = Arc::clone(g);
    let id = id.clone();
    let events = async_stream::stream! {
        // The HTTP response body owns the slot. Dropping a disconnected body
        // also drops its pending notification wait and releases the slot.
        let _slot = slot;
        yield Ok::<_, std::convert::Infallible>(rpc_event(&id, Ok(json!({"task":initial.view}))));
        if !pending { return; }
        let mut poll = Duration::from_millis(50);
        loop {
            let lookup = Operation::Read { id: root.clone(), turn: Some(initial.current.clone()), history: 0 };
            let view = match database(&g, lookup).await {
                Ok(snapshot) => snapshot.view,
                Err(e) => {
                    yield Ok(rpc_event(&id, Err(e)));
                    return;
                }
            };
            if view["status"]["state"] == "TASK_STATE_SUBMITTED" {
                wait_for_reply(&mut replies, poll).await;
                poll = (poll * 2).min(Duration::from_millis(500));
                continue;
            }
            let context = &view["contextId"];
            if let Some(artifact) = view["artifacts"].get(0) {
                yield Ok(rpc_event(&id, Ok(json!({"artifactUpdate":{
                    "taskId":root,"contextId":context,"artifact":artifact,"lastChunk":true
                }}))));
            }
            yield Ok(rpc_event(&id, Ok(json!({"statusUpdate":{
                "taskId":root,"contextId":context,"status":view["status"]
            }}))));
            return;
        }
    };
    Sse::new(events)
        .keep_alive(KeepAlive::default())
        .into_response()
}

async fn rpc(State(g): State<Arc<Gateway>>, headers: HeaderMap, body: Bytes) -> Response {
    let token = headers
        .get("authorization")
        .and_then(|h| h.to_str().ok())
        .and_then(|h| h.split_once(' '))
        .filter(|(scheme, _)| scheme.eq_ignore_ascii_case("bearer"))
        .map(|(_, t)| t)
        .unwrap_or("");
    let digest = Sha256::digest(token.as_bytes());
    let writer = bool::from(digest.as_slice().ct_eq(&g.credential));
    let reader = g
        .read_credential
        .is_some_and(|key| bool::from(digest.as_slice().ct_eq(&key)));
    if !writer && !reader {
        return (StatusCode::UNAUTHORIZED, [("www-authenticate", "Bearer")]).into_response();
    }
    let Ok(q) = serde_json::from_slice::<Value>(&body) else {
        return rpc_error(&Value::Null, Fault(-32700, "Parse error"));
    };
    let id = &q["id"];
    if q["jsonrpc"] != "2.0" || !q["method"].is_string() || !(id.is_number() || id.is_string()) {
        return rpc_error(&Value::Null, Fault(-32600, "Invalid JSON-RPC request"));
    }
    let version = headers
        .get("a2a-version")
        .and_then(|h| h.to_str().ok())
        .unwrap_or("0.3");
    let mut numbers = version.split('.');
    let supported = numbers.next() == Some("1")
        && numbers.next() == Some("0")
        && numbers
            .next()
            .is_none_or(|patch| !patch.is_empty() && patch.bytes().all(|b| b.is_ascii_digit()))
        && numbers.next().is_none();
    if !supported {
        return rpc_error(id, Fault(-32009, "Supported A2A version is 1.0"));
    }
    let p = &q["params"];
    if !p.is_object() || p["tenant"].as_str().is_some_and(|t| !t.is_empty()) {
        return rpc_error(id, INVALID);
    }
    let method = q["method"].as_str().expect("validated method");
    if reader && !matches!(method, "GetTask" | "SubscribeToTask") {
        return (
            StatusCode::FORBIDDEN,
            [("www-authenticate", r#"Bearer error="insufficient_scope""#)],
        )
            .into_response();
    }
    let binding = matches!(
        method,
        "GetTask" | "SendMessage" | "SubscribeToTask" | "SendStreamingMessage"
    ) && headers
        .get_all(EXTENSION_HEADER)
        .iter()
        .filter_map(|h| h.to_str().ok())
        .flat_map(|h| h.split(','))
        .any(|uri| uri.trim() == QUESTION_BINDING);
    let mut response = call(&g, method, p, id, binding).await;
    if binding {
        response.headers_mut().insert(
            EXTENSION_HEADER,
            axum::http::HeaderValue::from_static(QUESTION_BINDING),
        );
    }
    response
}

async fn call(g: &Arc<Gateway>, method: &str, p: &Value, id: &Value, binding: bool) -> Response {
    let Ok(_request) = g.requests.try_acquire() else {
        return StatusCode::TOO_MANY_REQUESTS.into_response();
    };
    let history = match method {
        "SendMessage" | "SendStreamingMessage" => {
            history_limit(&p["configuration"]["historyLength"])
        }
        "GetTask" => history_limit(&p["historyLength"]),
        _ => Ok(0),
    };
    let history = match history {
        Ok(n) => n,
        Err(fault) => return rpc_error(id, fault),
    };
    let result = match method {
        "SendMessage" => {
            if let Err(fault) = question_binding(&p["message"], binding) {
                return rpc_error(id, fault);
            }
            let wait = match p["configuration"].get("returnImmediately") {
                None => true,
                Some(v) if v.is_boolean() => v == false,
                _ => return rpc_error(id, INVALID),
            };
            let _wait = if wait {
                match g.waits.try_acquire() {
                    Ok(slot) => Some(slot),
                    Err(_) => return StatusCode::TOO_MANY_REQUESTS.into_response(),
                }
            } else {
                None
            };
            let mut replies = reply_notifications(g);
            let mut state = database(
                g,
                Operation::Send {
                    params: p.clone(),
                    pin_new_turn: wait,
                },
            )
            .await;
            let deadline = tokio::time::Instant::now() + Duration::from_secs(45);
            let mut poll = Duration::from_millis(50);
            while let Ok(pending) = &state {
                if !wait || pending.view["status"]["state"] != "TASK_STATE_SUBMITTED" {
                    break;
                }
                let root = pending.view["id"].as_str().expect("server task ID");
                if tokio::time::Instant::now() >= deadline {
                    return (StatusCode::GATEWAY_TIMEOUT,Json(json!({"jsonrpc":"2.0","id":id,
                        "error":{"code":-32000,"message":"Wait timed out. Retrieve the durable task with GetTask.","data":{"taskId":root}}}))).into_response();
                }
                let lookup = Operation::Read {
                    id: root.to_owned(),
                    turn: Some(pending.current.clone()),
                    history: 0,
                };
                wait_for_reply(&mut replies, poll).await;
                poll = (poll * 2).min(Duration::from_millis(500));
                state = database(g, lookup).await;
            }
            send_result(g, state, history).await.map(|t| {
                if let Some(id) = t.view["id"].as_str() {
                    crate::phase_timing::record("gateway_result", id);
                }
                json!({"task":t.view})
            })
        }
        "GetTask" => return get_task(g, p, id, history).await,
        "CancelTask" => read(g, p, 0).await.and(Err(Fault(
            -32002,
            "Dispatched handoffs cannot be cancelled",
        ))),
        "SendStreamingMessage" | "SubscribeToTask" => {
            return stream_task(g, method, p, id, binding, history).await;
        }
        "ListTasks" => Err(UNSUPPORTED),
        "GetExtendedAgentCard" => Err(Fault(-32007, "No extended agent card")),
        s if s.contains("PushNotificationConfig") => {
            Err(Fault(-32003, "Push notifications unavailable"))
        }
        _ => Err(Fault(-32601, "Method not found")),
    };
    match result {
        Ok(result) => Json(json!({"jsonrpc":"2.0","id":id,"result":result})).into_response(),
        Err(e) => rpc_error(id, e),
    }
}

fn bearer_digest(token: &str) -> Result<[u8; 32]> {
    ensure!(
        (32..=512).contains(&token.len()) && token.bytes().all(|c| c.is_ascii_graphic()),
        "invalid bearer token length or characters"
    );
    Ok(Sha256::digest(token.as_bytes()).into())
}

#[tokio::main(flavor = "multi_thread")]
pub async fn serve(
    st: Store,
    peer: String,
    listen: SocketAddr,
    public_url: Option<String>,
    skills_file: Option<PathBuf>,
) -> Result<()> {
    ensure!(
        listen.ip().is_loopback(),
        "bind a loopback address and use SSH forwarding or an HTTPS reverse proxy"
    );
    let token = std::env::var("HANDOFF_A2A_TOKEN")
        .context("set HANDOFF_A2A_TOKEN to a random secret of at least 32 ASCII characters")?;
    let credential = bearer_digest(&token)?;
    let read_credential = std::env::var_os("HANDOFF_A2A_READ_TOKEN")
        .map(|value| bearer_digest(value.to_str().context("invalid read-only bearer token")?))
        .transpose()?;
    ensure!(
        read_credential != Some(credential),
        "use different bearer tokens for the writer and reader"
    );
    let skills = load_skills(skills_file.as_deref())?;
    let scope = wire::hash(format!("{}:{}", hex::encode(credential), st.pk(&peer)?).as_bytes());
    st.db.execute_batch(TASK_SCHEMA)?;
    let listener = tokio::net::TcpListener::bind(listen).await?;
    let endpoint = match public_url {
        Some(url) => {
            let uri: Uri = url.parse()?;
            ensure!(
                uri.scheme_str() == Some("https")
                    && uri.host().is_some()
                    && uri.authority().is_some_and(|a| !a.as_str().contains('@'))
                    && uri.query().is_none(),
                "public-url must be an absolute HTTPS endpoint"
            );
            url
        }
        None => format!("http://{}/a2a", listener.local_addr()?),
    };
    let (tx, rx) = tokio::sync::watch::channel(());
    let watcher = crate::pulse::Topic::Reply.listen(&st.home, move || {
        tx.send_replace(());
    });
    let replies = watcher.as_ref().map(|_| rx);
    let app = Router::new()
        .route("/.well-known/agent-card.json", get(card))
        .route("/a2a", post(rpc))
        .layer(DefaultBodyLimit::max(80 * 1024))
        .with_state(Arc::new(Gateway {
            reads: Readers::new(&st.home),
            store: Mutex::new(st),
            peer,
            scope,
            credential,
            read_credential,
            discovery: AgentCard::new(&endpoint, skills),
            requests: Semaphore::new(64),
            waits: Semaphore::new(32),
            streams: Arc::new(Semaphore::new(32)),
            replies,
        }));
    eprintln!("Handoff A2A listening on {}", listener.local_addr()?);
    axum::serve(listener, app).await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> Result<(tempfile::TempDir, Store, wire::Identity, Gateway)> {
        let tmp = tempfile::tempdir()?;
        let home = tmp.path().join("origin");
        crate::store::init(&home, "manual", "origin", tmp.path(), None)?;
        let st = Store::load(&home)?;
        st.db.execute_batch(TASK_SCHEMA)?;
        let dest = wire::Identity::load(&wire::new_secret())?;
        st.pair("dest", &dest.public, "socket:/tmp/unused.sock")?;
        let gateway = Gateway {
            reads: Readers::new(&home),
            store: Mutex::new(Store::load(&home)?),
            peer: "dest".into(),
            scope: "scope".into(),
            credential: [0; 32],
            read_credential: None,
            discovery: AgentCard::new("http://127.0.0.1/a2a", load_skills(None)?),
            requests: Semaphore::new(1),
            waits: Semaphore::new(1),
            streams: Arc::new(Semaphore::new(1)),
            replies: None,
        };
        Ok((tmp, st, dest, gateway))
    }

    #[test]
    fn warm_reader_checks_external_commits_permissions_and_quiet_expiry() -> Result<()> {
        use std::os::unix::fs::PermissionsExt;
        let (_tmp, st, dest, gateway) = fixture()?;
        let msg = json!({"message":{"messageId":"first","role":"ROLE_USER","parts":[{"text":"confirm"}]}});
        let snapshot = submit(&st, &gateway, &dest.public, &msg, false).unwrap();
        let id = snapshot.view["id"].as_str().unwrap();
        let get = |limit| gateway.reads.get(&gateway, id.to_owned(), limit);
        let parse = |value: &TaskJson| serde_json::from_str::<Value>(value.get()).unwrap();
        let first = get(2).unwrap();
        assert!(Arc::ptr_eq(&first, &get(2).unwrap()));
        assert_eq!(parse(&first)["history"].as_array().unwrap().len(), 1);
        assert!(parse(&get(0).unwrap()).get("history").is_none());

        let change = st.db.unchecked_transaction()?;
        change.execute("UPDATE peers SET enabled=0 WHERE name='dest'", [])?;
        assert!(Arc::ptr_eq(&first, &get(2).unwrap()));
        change.rollback()?;
        assert!(Arc::ptr_eq(&first, &get(2).unwrap()));

        std::fs::set_permissions(&st.home, std::fs::Permissions::from_mode(0o750))?;
        assert_eq!(get(2).unwrap_err().0, INTERNAL.0);
        std::fs::set_permissions(&st.home, std::fs::Permissions::from_mode(0o700))?;
        st.db
            .execute("UPDATE peers SET enabled=0 WHERE name='dest'", [])?;
        assert_eq!(get(2).unwrap_err().0, MISSING.0);
        st.db
            .execute("UPDATE peers SET enabled=1 WHERE name='dest'", [])?;
        let deadline = wire::now() + 2;
        st.db.execute(
            "UPDATE outgoing SET issued=? WHERE id=?",
            params![deadline - wire::TTL, id],
        )?;
        let pending = get(2).unwrap();
        assert_eq!(parse(&pending)["status"]["state"], "TASK_STATE_SUBMITTED");
        assert!(Arc::ptr_eq(&pending, &get(2).unwrap()));
        while wire::now() <= deadline {
            std::thread::sleep(Duration::from_millis(25));
        }
        let expired = parse(&get(2).unwrap());
        assert_eq!(expired["status"]["state"], "TASK_STATE_FAILED");
        assert!(expired["status"]["timestamp"].is_string());
        assert!(
            st.db
                .query_row("SELECT failed FROM a2a_tasks WHERE id=?", [id], |r| r
                    .get::<_, bool>(0))?
        );
        Ok(())
    }

    #[test]
    fn expired_reads_and_refused_followups_persist_the_terminal_state() -> Result<()> {
        let (_tmp, st, dest, gateway) = fixture()?;
        let home = st.home.clone();
        let parameters = || {
            json!({"message":{"messageId":Uuid::new_v4().to_string(),"role":"ROLE_USER",
            "parts":[{"text":"request"}]}})
        };
        for reject_followup in [true, false] {
            let queued = submit(&st, &gateway, &dest.public, &parameters(), false)
                .unwrap()
                .view;
            let id = queued["id"].as_str().unwrap();
            st.db.execute(
                "UPDATE outgoing SET issued=? WHERE id=?",
                params![wire::now() - wire::TTL - 60, id],
            )?;
            if reject_followup {
                let mut msg = parameters();
                msg["message"]["taskId"] = id.into();
                assert_eq!(
                    submit(&st, &gateway, &dest.public, &msg, false)
                        .unwrap_err()
                        .0,
                    -32004
                );
            } else {
                // An independent daemon is writing while GetTask observes expiry.
                // The common read path stays read-only. Expiry must wait for the
                // writer, acquire its own write transaction and verify the state.
                let writer = Store::load(&home)?;
                writer
                    .db
                    .execute_batch("BEGIN IMMEDIATE; UPDATE outgoing SET next_attempt=1")?;
                let release = std::thread::spawn(move || {
                    std::thread::sleep(Duration::from_millis(50));
                    writer.db.execute_batch("COMMIT")
                });
                assert_eq!(
                    task(&st, "scope", id, None, 0).unwrap().view["status"]["state"],
                    "TASK_STATE_FAILED"
                );
                release.join().unwrap()?;
            }
            let failed = task(&st, "scope", id, None, 0).unwrap().view["status"].clone();
            assert!(failed["timestamp"].is_string());
            let late = wire::seal(
                &dest,
                &st.identity.public,
                &wire::Message {
                    id: Uuid::new_v4().to_string(),
                    issued: wire::now(),
                    body: Body::Reply {
                        request: id.into(),
                        answer: "late".into(),
                        evidence: None,
                    },
                },
            )?;
            st.receive(&late, false)?;
            assert_eq!(
                task(&st, "scope", id, None, 0).unwrap().view["status"],
                failed
            );
        }
        let submitted = submit(&st, &gateway, &dest.public, &parameters(), false)
            .unwrap()
            .view;
        let id = submitted["id"].as_str().unwrap();
        let before = wire::now();
        let reply = wire::seal(
            &dest,
            &st.identity.public,
            &wire::Message {
                id: Uuid::new_v4().to_string(),
                issued: before - 600,
                body: Body::Reply {
                    request: id.into(),
                    answer: "delivered offline".into(),
                    evidence: None,
                },
            },
        )?;
        st.receive(&reply, false)?;
        let after = wire::now();
        let completed = task(&st, "scope", id, None, 0).unwrap().view;
        let time = completed["status"]["timestamp"].as_str().unwrap();
        let recorded: i64 = st
            .db
            .query_row("SELECT unixepoch(?)", [time], |row| row.get(0))?;
        assert!((before..=after).contains(&recorded));
        st.receive(&reply, false)?;
        let reopened = Store::load(&home)?;
        assert_eq!(
            task(&reopened, "scope", id, None, 0).unwrap().view,
            completed
        );
        Ok(())
    }
}
