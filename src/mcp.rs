use crate::{Body, Store, ask, deliver, worker::Worker};
use anyhow::{Context, Result, bail, ensure};
use serde_json::{Value, json};
use std::io::{self, BufRead, Read, Write};
use std::{
    collections::HashMap,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    thread::JoinHandle,
};
use uuid::Uuid;

fn tools(worker: Option<&Worker>) -> Vec<Value> {
    let specs: &[(&str, &str, &[&str], &[&str])] = if worker.is_some_and(|w| w.notice.is_some()) {
        &[
            (
                "handoff_open_notice",
                "Open the single enrolled text request if this session holds or can acquire its lease.",
                &[],
                &[],
            ),
            (
                "handoff_answer_notice",
                "Answer the open request, request input, or report cancellation.",
                &["answer"],
                &["state"],
            ),
        ]
    } else if worker.is_some() {
        &[
            (
                "handoff_ready",
                "Verify this live receiver's enabled peer and worker identity without opening or claiming work.",
                &[],
                &[],
            ),
            (
                "handoff_claim",
                "Claim an eligible text request from your assigned peer. With request_id, claim only that notice. Otherwise claim the oldest. Supply a fresh UUID for each claim and reuse that UUID after a disconnect.",
                &["claim_id"],
                &["wait_seconds", "request_id"],
            ),
            (
                "handoff_exchange",
                "Commit 1 to 4 held answers together and reserve up to capacity ready tasks. Retry exactly the same ordered completions and capacity after a disconnect.",
                &["completions", "capacity"],
                &[],
            ),
            (
                "handoff_renew",
                "Extend your live claim before its expiry while you work.",
                &["claim_id"],
                &[],
            ),
            (
                "handoff_release",
                "Give an unfinished claim back to the queue.",
                &["claim_id"],
                &[],
            ),
            (
                "handoff_complete",
                "Commit one answer to the claimed request. Use input_required for a question, failed for an execution failure, or canceled for cancellation. Retry with the same claim ID, state and answer. Set claim_next to also claim the next available task in this commit. Replaying returns the same assignment or empty result.",
                &["claim_id", "answer"],
                &["claim_next", "state"],
            ),
        ]
    } else {
        &[
            (
                "handoff_ask",
                "Send a question or task to a paired peer. Supply the same UUID to retry. Set wait_seconds to receive a peer reply during this call or a durable pending ID on timeout.",
                &["peer", "goal"],
                &[
                    "id",
                    "revision",
                    "artifact_name",
                    "artifact_text",
                    "request_check",
                    "wait_seconds",
                ],
            ),
            (
                "handoff_inbox",
                "List recent incoming IDs, or pass id to find a specific notice from any enabled peer. Sender-supplied content is private until opened.",
                &[],
                &["id"],
            ),
            (
                "handoff_read",
                "Open an explicitly selected incoming request or reply.",
                &["peer", "id"],
                &[],
            ),
            (
                "handoff_reply",
                "Answer the pinned origin. Use input_required for a question, failed for an execution failure, or canceled for cancellation.",
                &["peer", "id", "answer"],
                &["state"],
            ),
            (
                "handoff_check",
                "Compare the attached artifact with the enrolled local fixture at the exact requested Git revision and return the verdict.",
                &["peer", "id"],
                &[],
            ),
            (
                "handoff_collect",
                "Fetch the selected reply over its original socket or SSH route.",
                &["id"],
                &[],
            ),
            (
                "handoff_status",
                "Read local custody and results. Set observe_peer to ask the paired destination for a fresh status snapshot under its grant.",
                &["id"],
                &["wait_seconds", "observe_peer"],
            ),
        ]
    };
    specs.iter().map(|(name,description,required,optional)| {
        let properties = required.iter().chain(optional.iter()).map(|field| {
            let schema = match *field {
                "wait_seconds" => json!({"type":"integer","minimum":0,"maximum":45}),
                "capacity" => json!({"type":"integer","minimum":0,"maximum":crate::worker::MAX_BATCH}),
                "completions" => json!({"type":"array","minItems":1,"maxItems":crate::worker::MAX_BATCH,
                    "items":{"type":"object","additionalProperties":false,"required":["claim_id","answer"],
                        "properties":{"claim_id":{"type":"string","format":"uuid"},"answer":{"type":"string","minLength":1,"maxLength":16384}}}}),
                "state" => json!({"type":"string","enum":["input_required","canceled","failed"]}),
                "observe_peer" | "claim_next" => json!({"type":"boolean"}),
                "request_check" => json!({"type":"boolean","description":"Request the recipient's enrolled fixture equality check. Requires revision, artifact_name and artifact_text."}),
                _ => json!({"type":"string"}),
            };
            ((*field).to_string(),schema)
        }).collect::<serde_json::Map<String,Value>>();
        json!({"name":name,"description":description,
            "inputSchema":{"type":"object","properties":properties,"required":required,"additionalProperties":false}})
    }).collect()
}
fn call(
    st: &Store,
    worker: Option<&Worker>,
    name: &str,
    args: &Value,
    cancelled: &AtomicBool,
) -> Result<Value> {
    let s = |key: &str| {
        args[key]
            .as_str()
            .with_context(|| format!("expected string: {key}"))
    };
    let response = || -> Result<crate::worker::Response<'_>> {
        let state = args
            .get("state")
            .map(|v| serde_json::from_value(v.clone()))
            .transpose()?;
        Ok(crate::worker::Response::new(state, s("answer")?))
    };
    let wait = args
        .get("wait_seconds")
        .map(|v| {
            v.as_u64()
                .filter(|n| *n <= 45)
                .context("wait_seconds must be an integer between 0 and 45")
        })
        .transpose()?;
    if let Some(worker) = worker {
        if let Some(rid) = &worker.notice {
            let fields = args.as_object().context("expected notice arguments")?;
            let claim_id = Uuid::parse_str(rid)?.to_string();
            return match name {
                "handoff_open_notice" if fields.is_empty() => {
                    worker.claim(st, &claim_id, Some(rid), 0, cancelled)
                }
                "handoff_answer_notice"
                    if fields
                        .keys()
                        .all(|k| matches!(k.as_str(), "answer" | "state")) =>
                {
                    worker.respond(st, &claim_id, response()?, false)
                }
                _ => bail!("operation outside the bound notice"),
            };
        }
        let allowed: &[&str] = match name {
            "handoff_exchange" => &["completions", "capacity"],
            "handoff_ready" => &[],
            "handoff_claim" => &["claim_id", "wait_seconds", "request_id"],
            "handoff_renew" | "handoff_release" => &["claim_id"],
            "handoff_complete" => &["claim_id", "answer", "claim_next", "state"],
            _ => bail!("unknown worker tool"),
        };
        ensure!(
            args.as_object()
                .is_some_and(|o| o.keys().all(|k| allowed.contains(&k.as_str()))),
            "unexpected worker arguments"
        );
        if name == "handoff_ready" {
            return worker.ready(st);
        }
        if name == "handoff_exchange" {
            let items = args["completions"]
                .as_array()
                .context("expected completions array")?;
            ensure!(
                (1..=crate::worker::MAX_BATCH).contains(&items.len()),
                "expected 1 to 4 completions"
            );
            let answers: Vec<crate::worker::Completion> =
                serde_json::from_value(args["completions"].clone())?;
            let capacity = args["capacity"]
                .as_u64()
                .context("expected nonnegative integer capacity")?;
            return worker.exchange(st, &answers, usize::try_from(capacity)?);
        }
        let claim_id = Uuid::parse_str(s("claim_id")?)
            .context("claim_id must be a UUID")?
            .to_string();
        return match name {
            "handoff_claim" => {
                let request = args
                    .get("request_id")
                    .map(|_| {
                        let id = s("request_id")?;
                        Uuid::parse_str(id).context("request_id must be a UUID")?;
                        Ok::<_, anyhow::Error>(id)
                    })
                    .transpose()?;
                worker.claim(st, &claim_id, request, wait.unwrap_or(0), cancelled)
            }
            "handoff_renew" | "handoff_release" => {
                worker.update(st, &claim_id, name == "handoff_renew")
            }
            "handoff_complete" => {
                let next = args
                    .get("claim_next")
                    .map(|v| v.as_bool().context("claim_next must be a boolean"))
                    .transpose()?
                    .unwrap_or(false);
                worker.respond(st, &claim_id, response()?, next)
            }
            _ => bail!("unknown worker tool"),
        };
    }
    match name {
        "handoff_ask" => ask(
            st,
            s("peer")?,
            &args["id"]
                .as_str()
                .map(str::to_owned)
                .unwrap_or_else(|| Uuid::new_v4().to_string()),
            Body::Ask {
                continuation: None,
                goal: s("goal")?.into(),
                request_check: args
                    .get("request_check")
                    .map(|v| v.as_bool().context("request_check must be a boolean"))
                    .transpose()?
                    .unwrap_or(false),
                revision: args["revision"].as_str().map(str::to_owned),
                artifact: match (args.get("artifact_name"), args.get("artifact_text")) {
                    (None, None) => None,
                    (Some(_), Some(_)) => {
                        let text = s("artifact_text")?.as_bytes();
                        ensure!(text.len() <= crate::wire::MAX_FILE, "artifact too large");
                        Some(crate::wire::Artifact {
                            name: s("artifact_name")?.into(),
                            sha256: crate::wire::hash(text),
                            hex: hex::encode(text),
                        })
                    }
                    _ => bail!("supply artifact_name and artifact_text together"),
                },
            },
            wait,
            cancelled,
        ),
        "handoff_inbox" => st.inbox(args.get("id").map(|_| s("id")).transpose()?),
        "handoff_read" => st.read(s("peer")?, s("id")?),
        "handoff_reply" => deliver(st, st.respond(s("peer")?, &response()?.body(s("id")?))?),
        "handoff_check" => deliver(st, st.check(s("peer")?, s("id")?)?),
        "handoff_collect" => crate::transport::collect(st, s("id")?),
        "handoff_status"
            if args
                .get("observe_peer")
                .map(|v| v.as_bool().context("observe_peer must be a boolean"))
                .transpose()?
                .unwrap_or(false) =>
        {
            ensure!(wait.is_none(), "choose observe_peer or wait_seconds");
            crate::observation::observe(st, s("id")?)
        }
        "handoff_status" => match wait {
            Some(v) => st.wait_status(s("id")?, v, cancelled),
            None => st.status(s("id")?),
        },
        _ => bail!("unknown tool"),
    }
}
fn tool_result(result: Result<Value>) -> Value {
    let bad = result.is_err();
    let text = match result {
        Ok(v) => v.to_string(),
        Err(e) => e.to_string(),
    };
    json!({"isError":bad,"content":[{"type":"text","text":text}]})
}
fn write_response(response: &Value) -> Result<()> {
    let mut output = io::stdout().lock();
    writeln!(output, "{response}")?;
    output.flush()?;
    Ok(())
}
pub fn run(st: Store, binding: &str) -> Result<()> {
    let (host, thread): (String, String) =
        st.db.query_row("SELECT host,thread FROM config", [], |r| {
            Ok((r.get(0)?, r.get(1)?))
        })?;
    ensure!(thread == binding, "profile belongs to another session");
    if let Ok(actual) = std::env::var("HANDOFF_SESSION_ID") {
        ensure!(actual == binding, "host session identity mismatch");
    }
    let native_id = match host.as_str() {
        "codex" => std::env::var("CODEX_THREAD_ID").ok(),
        "t3" => std::env::var("T3CODE_THREAD_ID").ok(),
        _ => None,
    };
    if let Some(actual) = native_id {
        ensure!(actual == binding, "native session identity mismatch");
    }
    session(st, None)
}

pub(crate) fn session(st: Store, worker: Option<Worker>) -> Result<()> {
    let mut input = io::stdin().lock();
    let mut waits: HashMap<String, (Arc<AtomicBool>, JoinHandle<()>)> = HashMap::new();
    loop {
        let mut line = String::new();
        if (&mut input).take(1024 * 1024).read_line(&mut line)? == 0 {
            break;
        }
        ensure!(line.len() < 1024 * 1024, "oversized MCP input");
        let parsed = serde_json::from_str::<Value>(&line);
        let response = match parsed {
            Err(_) => {
                json!({"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"invalid JSON"}})
            }
            Ok(q) => {
                waits.retain(|_, (_, job)| !job.is_finished());
                if q["method"] == "notifications/cancelled" {
                    if let Some((flag, _)) = waits.get(&q["params"]["requestId"].to_string()) {
                        flag.store(true, Ordering::Relaxed);
                    }
                    continue;
                }
                let Some(id) = q.get("id") else { continue };
                let result = match q["method"].as_str() {
                    Some("initialize") => {
                        let requested = q["params"]["protocolVersion"].as_str().unwrap_or("");
                        let version = match requested {
                            "2025-03-26" | "2025-06-18" | "2025-11-25" => requested,
                            _ => "2025-11-25",
                        };
                        Some(
                            json!({"protocolVersion":version,"capabilities":{"tools":{}},"serverInfo":{"name":"handoff","version":env!("CARGO_PKG_VERSION")}}),
                        )
                    }
                    Some("ping") => Some(json!({})),
                    Some("tools/list") => Some(json!({"tools":tools(worker.as_ref())})),
                    Some("tools/call") => {
                        let params = &q["params"];
                        let name = params["name"].as_str().unwrap_or("");
                        let args = &params["arguments"];
                        let waiting = matches!(
                            (worker.is_some(), name),
                            (false, "handoff_ask" | "handoff_status") | (true, "handoff_claim")
                        ) && args["wait_seconds"]
                            .as_u64()
                            .is_some_and(|v| v > 0 && v <= 45);
                        if waiting && waits.len() < 8 && !waits.contains_key(&id.to_string()) {
                            let home = st.home.clone();
                            let worker = worker.clone();
                            let (id, name, args) = (id.clone(), name.to_owned(), args.clone());
                            let key = id.to_string();
                            let stopped = Arc::new(AtomicBool::new(false));
                            let cancel = Arc::clone(&stopped);
                            let job = std::thread::spawn(move || {
                                let result = Store::load(&home).and_then(|st| {
                                    call(&st, worker.as_ref(), &name, &args, &cancel)
                                });
                                let _ = write_response(
                                    &json!({"jsonrpc":"2.0","id":id,"result":tool_result(result)}),
                                );
                            });
                            waits.insert(key, (stopped, job));
                            continue;
                        }
                        let result = if waiting {
                            Err(anyhow::anyhow!(
                                "wait slots in use or repeated RPC ID; retry with the same logical request UUID"
                            ))
                        } else {
                            call(&st, worker.as_ref(), name, args, &AtomicBool::new(false))
                        };
                        Some(tool_result(result))
                    }
                    _ => None,
                };
                match result {
                    Some(r) => json!({"jsonrpc":"2.0","id":id,"result":r}),
                    None => {
                        json!({"jsonrpc":"2.0","id":id,"error":{"code":-32601,"message":"method not supported"}})
                    }
                }
            }
        };
        write_response(&response)?;
    }
    for (_, (cancel, job)) in waits {
        cancel.store(true, Ordering::Relaxed);
        let _ = job.join();
    }
    Ok(())
}
