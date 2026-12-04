// Warm-read ceiling for the same scoped SQLite fixture as the official Rust SDK.
// Each worker checks other connections' commits before serving serialized JSON.
use std::cell::RefCell;
use std::collections::HashMap;
use std::io::Write;
use std::path::PathBuf;
use std::sync::Arc;

use anyhow::Result;
use axum::extract::{Request, State};
use axum::http::{StatusCode, header};
use axum::middleware::{Next, from_fn_with_state};
use axum::response::{IntoResponse, Response};
use axum::{Json, Router, routing::post};
use rusqlite::{Connection, OpenFlags, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json, value::RawValue};
use subtle::ConstantTimeEq;

thread_local! {
    static READER: RefCell<Option<Reader>> = const { RefCell::new(None) };
}
struct Reader {
    db: Connection,
    version: i64,
    entries: HashMap<(String, usize), Arc<RawValue>>,
    bytes: usize,
}

impl Reader {
    fn get(&mut self, key: (String, usize)) -> Result<Option<Arc<RawValue>>> {
        let version: i64 = self
            .db
            .prepare_cached("PRAGMA data_version")?
            .query_row([], |r| r.get(0))?;
        if self.version != version {
            self.entries.clear();
            self.bytes = 0;
            self.version = version;
        }
        if let Some(task) = self.entries.get(&key) {
            return Ok(Some(task.clone()));
        }
        let bytes: Option<Vec<u8>> = self
            .db
            .prepare_cached("SELECT body FROM tasks WHERE owner='owner' AND id=?")?
            .query_row([&key.0], |r| r.get(0))
            .optional()?;
        let Some(bytes) = bytes else { return Ok(None) };
        let mut value: Value = serde_json::from_slice(&bytes)?;
        if let Some(history) = value["history"].as_array_mut() {
            history.drain(..history.len().saturating_sub(key.1));
            if history.is_empty() {
                value.as_object_mut().unwrap().remove("history");
            }
        }
        let task: Arc<RawValue> = serde_json::value::to_raw_value(&value)?.into();
        let size = task.get().len();
        if size <= 64 * 1024 {
            if self.entries.len() >= 512 || self.bytes + size > 1024 * 1024 {
                self.entries.clear();
                self.bytes = 0;
            }
            self.bytes += size;
            self.entries.insert(key, task.clone());
        }
        Ok(Some(task))
    }
}

#[derive(Deserialize)]
struct Params {
    id: String,
    #[serde(default, rename = "historyLength")]
    history: usize,
}
#[derive(Deserialize)]
struct Query {
    id: Value,
    method: String,
    jsonrpc: String,
    params: Params,
}
#[derive(Serialize)]
struct Answer<'a> {
    id: Value,
    jsonrpc: &'static str,
    result: &'a RawValue,
}

async fn auth(State(token): State<Arc<[u8]>>, req: Request, next: Next) -> Response {
    if req
        .headers()
        .get(header::AUTHORIZATION)
        .is_some_and(|v| v.as_bytes().ct_eq(&token).into())
    {
        return next.run(req).await;
    }
    StatusCode::UNAUTHORIZED.into_response()
}

async fn get_task(State(path): State<Arc<PathBuf>>, Json(q): Json<Query>) -> Response {
    if q.method != "GetTask" || q.jsonrpc != "2.0" {
        return StatusCode::BAD_REQUEST.into_response();
    }
    let result = READER.with_borrow_mut(|reader| -> Result<_> {
        if reader.is_none() {
            *reader = Some(Reader {
                db: Connection::open_with_flags(&*path, OpenFlags::SQLITE_OPEN_READ_ONLY)?,
                version: -1,
                entries: HashMap::new(),
                bytes: 0,
            });
        }
        reader
            .as_mut()
            .unwrap()
            .get((q.params.id, q.params.history))
    });
    match result {
        Ok(Some(task)) => Json(Answer {
            id: q.id,
            jsonrpc: "2.0",
            result: &task,
        })
        .into_response(),
        Ok(None) => Json(
            json!({"id":q.id,"jsonrpc":"2.0","error":{"code":-32001,"message":"Task not found"}}),
        )
        .into_response(),
        Err(_) => StatusCode::INTERNAL_SERVER_ERROR.into_response(),
    }
}

#[tokio::main]
async fn main() -> Result<()> {
    let path = PathBuf::from(
        std::env::args_os()
            .nth(2)
            .expect("usage: cached-axum-control serve DB"),
    )
    .canonicalize()?;
    let token: Arc<[u8]> = format!("Bearer {}", std::env::var("STATUS_BEARER")?)
        .into_bytes()
        .into();
    let app = Router::new()
        .route("/a2a", post(get_task))
        .with_state(Arc::new(path))
        .layer(from_fn_with_state(token, auth));
    let listener = tokio::net::TcpListener::bind(("127.0.0.1", 0)).await?;
    println!("{}", listener.local_addr()?.port());
    std::io::stdout().flush()?;
    axum::serve(listener, app).await?;
    Ok(())
}
