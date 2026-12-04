mod a2a;
mod mcp;
mod observation;
mod phase_timing;
mod pulse;
mod store;
mod transport;
mod wake;
mod wire;
mod worker;
use anyhow::{Context, Result, bail, ensure};
use clap::{Parser, Subcommand};
use rusqlite::{OptionalExtension, params};
use serde_json::{Value, json};
use std::sync::atomic::AtomicBool;
use std::{path::PathBuf, process::Command};
use store::Store;
use uuid::Uuid;
use wire::Body;

#[derive(Parser)]
#[command(
    version,
    about = "Deliver session-bound handoffs through private sockets or encrypted maildrops"
)]
struct Args {
    /// Private directory for one project/session binding.
    #[arg(long)]
    home: PathBuf,
    #[command(subcommand)]
    cmd: Cmd,
}
#[derive(Subcommand)]
enum Cmd {
    Init {
        #[arg(long)]
        host: String,
        #[arg(long)]
        thread: String,
        #[arg(long)]
        project: PathBuf,
        #[arg(long)]
        fixture: Option<PathBuf>,
    },
    Card,
    /// Serve an A2A 1.0 text-task endpoint forwarding to one paired peer.
    A2a {
        #[arg(long)]
        peer: String,
        /// Listen on loopback. Use an SSH tunnel for remote clients.
        #[arg(long, default_value = "127.0.0.1:8731")]
        listen: std::net::SocketAddr,
        /// Absolute endpoint for discovery through an HTTPS reverse proxy.
        #[arg(long)]
        public_url: Option<String>,
        /// Publish skills from a local JSON file instead of the default text handoff skill.
        ///
        /// Supply an array of 1–32 AgentSkill objects with id, name, description, tags
        /// and optional examples. The gateway reads up to 64 KiB at startup.
        #[arg(long, value_name = "FILE")]
        skills_file: Option<PathBuf>,
    },
    /// Accept one authenticated packet on stdin and return a durable receipt (SSH transport).
    Receive,
    Pair {
        #[arg(long)]
        name: String,
        #[arg(long)]
        key: String,
        #[arg(long)]
        via: String,
    },
    Revoke {
        peer: String,
    },
    Serve {
        /// Opt in to neutral notifications in this profile's bound native session.
        #[arg(long)]
        notify_incoming: bool,
        /// Periodically fetch pending replies over the outbound route to this peer.
        #[arg(long)]
        collect_from: Vec<String>,
        /// Allow this paired peer to request equality checks against the enrolled fixture.
        #[arg(long)]
        check_from: Vec<String>,
        #[arg(long)]
        socket: Option<PathBuf>,
        #[arg(long)]
        drop: Option<PathBuf>,
    },
    Sync {
        #[arg(long)]
        drop: Option<PathBuf>,
    },
    Ask {
        peer: String,
        goal: String,
        #[arg(long)]
        id: Option<String>,
        #[arg(long)]
        revision: Option<String>,
        #[arg(long)]
        attach: Option<PathBuf>,
        /// Request only the recipient's enrolled equality check on the supplied revision and artifact.
        #[arg(long)]
        request_check: bool,
        /// Return the peer answer in this call when it arrives within the local wait budget.
        #[arg(long, value_parser=clap::value_parser!(u64).range(0..=45))]
        wait_seconds: Option<u64>,
    },
    Inbox {
        /// Find a specific notice even when it has left the recent inbox.
        #[arg(long)]
        id: Option<String>,
    },
    Read {
        peer: String,
        id: String,
    },
    Reply {
        peer: String,
        id: String,
        answer: String,
        #[arg(long, value_enum)]
        state: Option<wire::TurnState>,
    },
    Check {
        peer: String,
        id: String,
    },
    /// Fetch an existing reply over the original outbound route.
    Collect {
        id: String,
    },
    /// Grant or withdraw access to status snapshots of this peer's own requests.
    ObservationAccess {
        peer: String,
        #[arg(value_enum)]
        access: Access,
    },
    Status {
        id: String,
        /// Ask the destination for a fresh, encrypted snapshot under its owner's grant.
        #[arg(long, conflicts_with = "wait_seconds")]
        observe_peer: bool,
        #[arg(long, value_parser=clap::value_parser!(u64).range(0..=45))]
        wait_seconds: Option<u64>,
    },
    /// Owner-triggered native notification. Sends only a local inbox pointer.
    Notify {
        peer: String,
        id: String,
    },
    /// Enable or disable a named worker for one paired peer.
    WorkerAccess {
        #[arg(long)]
        peer: String,
        #[arg(long)]
        name: String,
        #[arg(value_enum)]
        access: Access,
    },
    /// Scoped stdio MCP tools for a worker consuming one paired peer's text requests.
    Worker {
        #[arg(long)]
        peer: String,
        /// Stable identity fixed by the owner for this worker or SSH credential.
        #[arg(long)]
        name: String,
        /// Print an MCP client configuration for this receiver and exit.
        #[arg(long)]
        print_config: bool,
        /// Offer only the two MCP tools for opening and answering this request.
        #[arg(long, value_parser = request_uuid)]
        for_notice: Option<String>,
        /// Run one scoped action as JSON for a host with CLI access. Omit to serve MCP.
        #[command(subcommand)]
        action: Option<WorkerAction>,
        /// Initial and renewed lease duration on the profile computer.
        #[arg(long, default_value_t = 120, value_parser=clap::value_parser!(u32).range(1..=3600))]
        lease_seconds: u32,
    },
    /// Opt-in stdio MCP server, bound to this profile/session.
    Mcp {
        #[arg(long)]
        thread: String,
    },
}
#[derive(Subcommand)]
enum WorkerAction {
    /// Inspect the current grant without consuming any message.
    Ready,
    /// Reserve an unopened notification for a local launcher. Returns only routing metadata.
    NextNotice {
        #[arg(long)]
        host: String,
        #[arg(long, default_value_t=0, value_parser=clap::value_parser!(u64).range(0..=45))]
        wait_seconds: u64,
    },
    /// Record that a reserved native turn needs operator attention.
    Attention {
        #[arg(value_parser=request_uuid)]
        request_id: String,
    },
    /// After checking the previous native turn, park its reservation and allow the next notice.
    ParkNotice {
        #[arg(value_parser = request_uuid)]
        request_id: String,
    },
    /// Claim the next eligible text request, or recover the assignment for the same ID.
    Claim {
        claim_id: Uuid,
        #[arg(long, default_value_t=0, value_parser=clap::value_parser!(u64).range(0..=45))]
        wait_seconds: u64,
    },
    /// Inspect a claim without acquiring a lease or opening a message.
    ClaimStatus { claim_id: Uuid },
    /// Open only this notice under an exclusive text-request lease.
    Open {
        #[arg(value_parser = request_uuid)]
        request_id: String,
        #[arg(long)]
        claim_id: Uuid,
    },
    /// Return an answer under an existing claim.
    Complete {
        claim_id: Uuid,
        answer: String,
        #[arg(long, value_enum)]
        state: Option<wire::TurnState>,
    },
}

fn request_uuid(value: &str) -> Result<String, uuid::Error> {
    Uuid::parse_str(value)?;
    Ok(value.to_owned())
}

#[derive(Clone, clap::ValueEnum)]
enum Access {
    Enable,
    Disable,
}

fn notify(st: &Store, peer: &str, id: &str) -> Result<Value> {
    let pk = st.pk(peer)?;
    let (host, thread): (String, String) =
        st.db.query_row("SELECT host,thread FROM config", [], |r| {
            Ok((r.get(0)?, r.get(1)?))
        })?;
    let adapter = wake::adapter(&host)?;
    let request: Option<String> = st
        .db
        .query_row(
            "SELECT request FROM returns WHERE peer=? AND reply=?",
            params![pk, id],
            |r| r.get(0),
        )
        .optional()?;
    let note = if let Some(request) = &request {
        format!(
            "A paired peer returned a result for your local request {request}. Read it in the Handoff profile bound to this session using CLI `status {request}` or MCP `handoff_status` with this request ID, and report the answer in this conversation."
        )
    } else {
        format!(
            "A paired handoff is available in your local inbox (ID {id}). In the Handoff profile bound to this session, inspect its sender using CLI `inbox --id {id}` or MCP `handoff_inbox` with this ID. Use the returned peer and ID to open the request."
        )
    };
    let mut cmd = Command::new(if host == "codex" { "codex" } else { "t3" });
    if adapter.is_none() && host == "codex" {
        cmd.args(["queue", "--thread", &thread, "--message", &note, "--resume"]);
        if let Some(raw) = std::env::var_os("HANDOFF_CODEX_SOCKET") {
            let path = PathBuf::from(raw);
            ensure!(
                path.is_absolute(),
                "HANDOFF_CODEX_SOCKET must be an absolute local socket path"
            );
            cmd.args([
                "--remote",
                &format!("unix://{}", path.to_str().context("socket path encoding")?),
            ]);
        }
    } else if adapter.is_none() {
        cmd.args(["thread", "send", &thread, &note]);
    }
    let count=st.db.execute("UPDATE incoming SET notification='dispatch_pending' WHERE peer=? AND id=? AND issued>=? AND notification IS NULL",params![pk,id,wire::now()-wire::TTL])?;
    ensure!(
        count == 1,
        "missing, expired or previously dispatched; inspect native session before retry"
    );
    let attempt = if let Some(path) = adapter {
        let event = json!({"version":1,"kind":if request.is_some() {"reply"} else {"request"},
            "host":host,"session":thread,"peer":peer,"message_id":id,"request_id":request});
        wake::dispatch(&path, &event)
    } else {
        let output = cmd.output().or_else(|error| {
            // The desktop app installs this launcher even when a service's PATH
            // does not include it. Only retry a command that never started.
            if host == "t3"
                && error.kind() == std::io::ErrorKind::NotFound
                && let Some(home) = std::env::home_dir()
            {
                return Command::new(home.join(".t3/bin/t3"))
                    .args(cmd.get_args())
                    .output();
            }
            Err(error)
        });
        output.map(|out| (out.status.success(), !out.stderr.is_empty()))
    };
    let result = match attempt {
        Ok((true, warning)) => {
            if !warning {
                "submitted_visibility_unobserved"
            } else {
                "submitted_with_warning_check_host"
            }
        }
        Ok(_) => "uncertain_check_host",
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            st.db.execute(
                "UPDATE incoming SET notification=NULL WHERE peer=? AND id=?",
                params![pk, id],
            )?;
            bail!("native CLI missing; install it or read via MCP")
        }
        Err(_) => "uncertain_check_host",
    };
    st.db.execute(
        "UPDATE incoming SET notification=? WHERE peer=? AND id=?",
        params![result, pk, id],
    )?;
    Ok(json!({"native_dispatch":result,"native_visibility":"unobserved","id":id}))
}
fn deliver(st: &Store, mut result: Value) -> Result<Value> {
    let id = result["id"]
        .as_str()
        .context("missing queued id")?
        .to_owned();
    result["delivery"] = transport::flush(st, Some(&id))?;
    Ok(result)
}
fn ask(
    st: &Store,
    peer: &str,
    id: &str,
    body: Body,
    wait: Option<u64>,
    cancelled: &AtomicBool,
) -> Result<Value> {
    if let Some(seconds) = wait {
        ensure!(seconds <= 45, "wait_seconds must be between 0 and 45");
    }
    let mut accepted = deliver(st, st.ask(peer, id, body)?)?;
    if let Some(seconds) = wait {
        accepted["status"] = st.wait_status(id, seconds, cancelled)?;
    }
    Ok(accepted)
}
fn run() -> Result<()> {
    let a = Args::parse();
    if let Cmd::Init {
        host,
        thread,
        project,
        fixture,
    } = a.cmd
    {
        println!(
            "{}",
            store::init(&a.home, &host, &thread, &project, fixture.as_deref())?
        );
        return Ok(());
    }
    let st = Store::load(&a.home)?;
    let result = match a.cmd {
        Cmd::Init { .. } => unreachable!(),
        Cmd::Card => st.card()?,
        Cmd::A2a {
            peer,
            listen,
            public_url,
            skills_file,
        } => return a2a::serve(st, peer, listen, public_url, skills_file),
        Cmd::Receive => transport::accept_frame(&st, std::io::stdin().lock())?,
        Cmd::Pair { name, key, via } => {
            st.pair(&name, &key, &via)?;
            json!({"paired":name})
        }
        Cmd::Revoke { peer } => {
            ensure!(
                st.db
                    .execute("UPDATE peers SET enabled=0 WHERE name=?", [&peer])?
                    == 1,
                "unknown peer"
            );
            json!({"revoked":peer})
        }
        Cmd::Serve {
            socket,
            drop,
            notify_incoming,
            collect_from,
            check_from,
        } => {
            return transport::serve(
                st,
                &socket.unwrap_or_else(|| a.home.join("peer.sock")),
                drop.as_deref(),
                notify_incoming,
                collect_from,
                check_from,
            );
        }
        Cmd::Sync { drop } => transport::sync(&st, drop.as_deref())?,
        Cmd::Ask {
            peer,
            goal,
            id,
            revision,
            attach,
            request_check,
            wait_seconds,
        } => ask(
            &st,
            &peer,
            &id.unwrap_or_else(|| Uuid::new_v4().to_string()),
            Body::Ask {
                continuation: None,
                goal,
                request_check,
                revision,
                artifact: attach.as_deref().map(store::artifact).transpose()?,
            },
            wait_seconds,
            &AtomicBool::new(false),
        )?,
        Cmd::Inbox { id } => st.inbox(id.as_deref())?,
        Cmd::Read { peer, id } => st.read(&peer, &id)?,
        Cmd::Reply {
            peer,
            id,
            answer,
            state,
        } => deliver(
            &st,
            st.respond(&peer, &worker::Response::new(state, &answer).body(&id))?,
        )?,
        Cmd::Check { peer, id } => deliver(&st, st.check(&peer, &id)?)?,
        Cmd::ObservationAccess { peer, access } => {
            observation::set_access(&st, &peer, matches!(access, Access::Enable))?
        }
        Cmd::Status {
            id,
            observe_peer: true,
            ..
        } => observation::observe(&st, &id)?,
        Cmd::Status {
            id, wait_seconds, ..
        } => match wait_seconds {
            Some(s) => st.wait_status(&id, s, &AtomicBool::new(false))?,
            None => st.status(&id)?,
        },
        Cmd::Collect { id } => transport::collect(&st, &id)?,
        Cmd::Notify { peer, id } => notify(&st, &peer, &id)?,
        Cmd::WorkerAccess { peer, name, access } => {
            worker::set_access(&st, &peer, &name, matches!(access, Access::Enable))?
        }
        Cmd::Worker {
            peer,
            name,
            lease_seconds,
            print_config,
            for_notice,
            action,
        } => {
            ensure!(
                !(print_config && action.is_some()),
                "choose --print-config or one scoped action"
            );
            ensure!(
                for_notice.is_none() || action.is_none(),
                "--for-notice applies only to an MCP server"
            );
            let mut worker = worker::Worker::open(&st, peer.clone(), name.clone(), lease_seconds)?;
            worker.notice = for_notice;
            if let Some(action) = action {
                match action {
                    WorkerAction::Ready => worker.ready(&st)?,
                    WorkerAction::NextNotice { host, wait_seconds } => {
                        worker.next_notice(&st, &host, wait_seconds)?
                    }
                    WorkerAction::Attention { request_id } => {
                        worker.mark_notice(&st, &request_id, false)?
                    }
                    WorkerAction::ParkNotice { request_id } => {
                        worker.mark_notice(&st, &request_id, true)?
                    }
                    WorkerAction::Claim {
                        claim_id,
                        wait_seconds,
                    } => worker.claim(
                        &st,
                        &claim_id.to_string(),
                        None,
                        wait_seconds,
                        &AtomicBool::new(false),
                    )?,
                    WorkerAction::ClaimStatus { claim_id } => {
                        worker.claim_status(&st, &claim_id.to_string())?
                    }
                    WorkerAction::Open {
                        request_id,
                        claim_id,
                    } => worker.claim(
                        &st,
                        &claim_id.to_string(),
                        Some(&request_id),
                        0,
                        &AtomicBool::new(false),
                    )?,
                    WorkerAction::Complete {
                        claim_id,
                        answer,
                        state,
                    } => {
                        let response = worker::Response::new(state, &answer);
                        worker.respond(&st, &claim_id.to_string(), response, false)?
                    }
                }
            } else if print_config {
                let mut config = json!({"mcpServers":{"handoff_receiver":{
                    "command":std::env::current_exe()?,
                    "args":["--home",st.home.canonicalize()?,"worker","--peer",peer,"--name",name,
                            "--lease-seconds",lease_seconds.to_string()]
                }}});
                if let Some(rid) = worker.notice {
                    let args = config["mcpServers"]["handoff_receiver"]["args"]
                        .as_array_mut()
                        .unwrap();
                    args.extend([json!("--for-notice"), json!(rid)]);
                }
                config
            } else {
                return mcp::session(st, Some(worker));
            }
        }
        Cmd::Mcp { thread } => return mcp::run(st, &thread),
    };
    println!("{result}");
    Ok(())
}
fn main() {
    if let Err(e) = run() {
        eprintln!("{e:#}");
        std::process::exit(1)
    }
}
