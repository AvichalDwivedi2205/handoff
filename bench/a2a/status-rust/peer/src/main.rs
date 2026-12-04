use std::cell::RefCell;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::Arc;

use a2a::{A2AError, GetTaskRequest, ListTasksRequest, ListTasksResponse, StreamResponse, Task};
use a2a_server::task_store::TaskVersion;
use a2a_server::{AgentExecutor, DefaultRequestHandler, ExecutorContext, TaskStore};
use anyhow::{Context, Result, bail, ensure};
use async_trait::async_trait;
use axum::extract::{Request, State};
use axum::http::{StatusCode, header};
use axum::middleware::{Next, from_fn_with_state};
use axum::response::{IntoResponse, Response};
use axum::{Json, Router, routing::post};
use futures::stream::{self, BoxStream};
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use subtle::ConstantTimeEq;

#[derive(Deserialize)]
struct SeedTask {
    owner: String,
    task: Task,
}

fn seed(path: &Path) -> Result<()> {
    let rows: Vec<SeedTask> = serde_json::from_reader(io::stdin().lock())?;
    let mut db = Connection::open(path)?;
    let tx = db.transaction()?;
    tx.execute_batch(
        "CREATE TABLE tasks(owner TEXT NOT NULL, id TEXT NOT NULL, body BLOB NOT NULL,
                            PRIMARY KEY(owner, id)) WITHOUT ROWID",
    )?;
    {
        let mut insert = tx.prepare("INSERT INTO tasks(owner,id,body) VALUES (?1,?2,?3)")?;
        for row in rows {
            ensure!(
                matches!(row.owner.as_str(), "owner" | "other"),
                "unknown owner"
            );
            insert.execute(params![
                row.owner,
                row.task.id,
                serde_json::to_vec(&row.task)?
            ])?;
        }
    }
    tx.commit()?;
    Ok(())
}

// A serving process has one immutable database. Each Tokio worker opens its own
// read-only connection and caches its prepared statement on first use.
thread_local! {
    static READER: RefCell<Option<Connection>> = const { RefCell::new(None) };
}

#[derive(Clone)]
struct SqliteTasks(Arc<PathBuf>);

impl SqliteTasks {
    fn load(&self, id: &str) -> Result<Option<Task>> {
        let body: Option<Vec<u8>> = READER.with_borrow_mut(|reader| -> rusqlite::Result<_> {
            if reader.is_none() {
                *reader = Some(Connection::open_with_flags(
                    &*self.0,
                    OpenFlags::SQLITE_OPEN_READ_ONLY,
                )?);
            }
            let mut query = reader
                .as_ref()
                .expect("opened above")
                .prepare_cached("SELECT body FROM tasks WHERE owner = ?1 AND id = ?2")?;
            query
                .query_row(params!["owner", id], |row| row.get(0))
                .optional()
        })?;
        body.map(|body| serde_json::from_slice(&body))
            .transpose()
            .map_err(Into::into)
    }
}

fn read_only() -> A2AError {
    A2AError::unsupported_operation("this fixture serves GetTask")
}

#[async_trait]
impl TaskStore for SqliteTasks {
    async fn get(&self, id: &str) -> Result<Option<Task>, A2AError> {
        self.load(id)
            .map_err(|err| A2AError::internal(err.to_string()))
    }
    async fn create(&self, _: Task) -> Result<TaskVersion, A2AError> {
        Err(read_only())
    }
    async fn update(&self, _: Task) -> Result<TaskVersion, A2AError> {
        Err(read_only())
    }
    async fn list(&self, _: &ListTasksRequest) -> Result<ListTasksResponse, A2AError> {
        Err(read_only())
    }
    async fn begin_cancel(&self, _: &str) -> Result<Task, A2AError> {
        Err(read_only())
    }
}

struct UnusedExecutor;
impl AgentExecutor for UnusedExecutor {
    fn execute(&self, _: ExecutorContext) -> BoxStream<'static, Result<StreamResponse, A2AError>> {
        Box::pin(stream::once(async { Err(read_only()) }))
    }
    fn cancel(&self, ctx: ExecutorContext) -> BoxStream<'static, Result<StreamResponse, A2AError>> {
        self.execute(ctx)
    }
}

async fn authenticate(State(expected): State<Arc<[u8]>>, request: Request, next: Next) -> Response {
    if request
        .headers()
        .get(header::AUTHORIZATION)
        .is_some_and(|h| h.as_bytes().ct_eq(&expected).into())
    {
        return next.run(request).await;
    }
    StatusCode::UNAUTHORIZED.into_response()
}

#[derive(Deserialize)]
struct RpcRequest {
    jsonrpc: String,
    method: String,
    id: Value,
    params: GetTaskRequest,
}

#[derive(Serialize)]
struct RpcResult {
    jsonrpc: &'static str,
    id: Value,
    result: Task,
}

fn rpc_error(id: Value, error: A2AError) -> Response {
    Json(json!({"jsonrpc":"2.0","id":id,"error":{"code":error.code,"message":error.message}}))
        .into_response()
}

async fn minimal(State(store): State<SqliteTasks>, Json(req): Json<RpcRequest>) -> Response {
    if req.jsonrpc != "2.0" || req.method != "GetTask" {
        return rpc_error(req.id, A2AError::new(-32601, "expected GetTask"));
    }
    let mut task = match store.get(&req.params.id).await {
        Ok(Some(task)) => task,
        Ok(None) => return rpc_error(req.id, A2AError::task_not_found(&req.params.id)),
        Err(err) => return rpc_error(req.id, err),
    };
    if let (Some(history), Some(limit)) = (&mut task.history, req.params.history_length) {
        let skip = history.len().saturating_sub(limit.max(0) as usize);
        history.drain(..skip);
        if history.is_empty() {
            task.history = None;
        }
    }
    Json(RpcResult {
        jsonrpc: "2.0",
        id: req.id,
        result: task,
    })
    .into_response()
}

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    ensure!(
        args.len() == 3,
        "usage: status-rust-peer seed|sdk|minimal DB"
    );
    let db = Path::new(&args[2]);
    if args[1] == "seed" {
        return seed(db);
    }
    let store = SqliteTasks(Arc::new(db.canonicalize()?));
    let router = match args[1].as_str() {
        "sdk" => {
            let handler = DefaultRequestHandler::new(UnusedExecutor, store);
            Router::new().nest(
                "/a2a",
                a2a_server::jsonrpc::jsonrpc_router(Arc::new(handler)),
            )
        }
        "minimal" => Router::new().route("/a2a", post(minimal)).with_state(store),
        _ => bail!("expected seed, sdk or minimal"),
    };
    let token = std::env::var("STATUS_BEARER").context("set STATUS_BEARER")?;
    ensure!(!token.is_empty(), "empty STATUS_BEARER");
    let expected: Arc<[u8]> = format!("Bearer {token}").into_bytes().into();
    let router = router.layer(from_fn_with_state(expected, authenticate));
    let socket = tokio::net::TcpListener::bind(("127.0.0.1", 0)).await?;
    println!("{}", socket.local_addr()?.port());
    io::stdout().flush()?;
    axum::serve(socket, router).await?;
    Ok(())
}
