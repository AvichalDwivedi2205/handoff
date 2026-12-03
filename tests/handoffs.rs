//! Exercise the installed CLI and its on-disk queues as two independently bound profiles.
use serde_json::{Value, json};
use std::{
    fs,
    path::{Path, PathBuf},
    process::{Command, Output},
};
use tempfile::{TempDir, tempdir};
use uuid::Uuid;

fn path(p: &Path) -> &str {
    p.to_str().unwrap()
}
fn invoke(home: &Path, args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_handoff"))
        .arg("--home")
        .arg(home)
        .args(args)
        .output()
        .unwrap()
}
fn cmd(home: &Path, args: &[&str]) -> Value {
    let out = invoke(home, args);
    assert!(
        out.status.success(),
        "{args:?} {}",
        String::from_utf8_lossy(&out.stderr)
    );
    serde_json::from_slice(&out.stdout).unwrap()
}
fn fails(home: &Path, args: &[&str]) {
    assert!(!invoke(home, args).status.success(), "{args:?}");
}
fn git(repo: &Path, args: &[&str]) -> String {
    let x = Command::new("git")
        .arg("-C")
        .arg(repo)
        .args(args)
        .output()
        .unwrap();
    assert!(x.status.success(), "{}", String::from_utf8_lossy(&x.stderr));
    String::from_utf8(x.stdout).unwrap().trim().into()
}
struct Pair {
    root: TempDir,
    a: PathBuf,
    b: PathBuf,
    da: PathBuf,
    db: PathBuf,
    rev: String,
    key: String,
}
impl Pair {
    fn new() -> Self {
        let root = tempdir().unwrap();
        let r = root.path();
        let a = r.join("alice");
        let b = r.join("bob");
        let da = r.join("in-a");
        let db = r.join("in-b");
        fs::create_dir(&da).unwrap();
        fs::create_dir(&db).unwrap();
        git(r, &["init", "-q"]);
        git(
            r,
            &[
                "-c",
                "user.name=test",
                "-c",
                "user.email=test@localhost",
                "commit",
                "--allow-empty",
                "-qm",
                "fixture",
            ],
        );
        let rev = git(r, &["rev-parse", "HEAD"]);
        let fixture = r.join("private");
        fs::write(&fixture, b"private-equality-fixture").unwrap();
        let ka = cmd(
            &a,
            &[
                "init",
                "--host",
                "manual",
                "--thread",
                "s1",
                "--project",
                path(r),
            ],
        )["public_key"]
            .as_str()
            .unwrap()
            .to_owned();
        let kb = cmd(
            &b,
            &[
                "init",
                "--host",
                "manual",
                "--thread",
                "s2",
                "--project",
                path(r),
                "--fixture",
                path(&fixture),
            ],
        )["public_key"]
            .as_str()
            .unwrap()
            .to_owned();
        cmd(
            &a,
            &[
                "pair",
                "--name",
                "bob",
                "--key",
                &kb,
                "--via",
                &format!("drop:{}", path(&db)),
            ],
        );
        cmd(
            &b,
            &[
                "pair",
                "--name",
                "alice",
                "--key",
                &ka,
                "--via",
                &format!("drop:{}", path(&da)),
            ],
        );
        Self {
            root,
            a,
            b,
            da,
            db,
            rev,
            key: ka,
        }
    }
    fn drain_b(&self) -> Value {
        cmd(&self.b, &["sync", "--drop", path(&self.db)])
    }
    fn drain_a(&self) -> Value {
        cmd(&self.a, &["sync", "--drop", path(&self.da)])
    }
}
fn packet(dir: &Path) -> PathBuf {
    fs::read_dir(dir)
        .unwrap()
        .map(|f| f.unwrap().path())
        .find(|f| f.extension().is_some_and(|x| x == "handoff"))
        .unwrap()
}

#[test]
fn offline_restart_lost_receipt_replay_and_idempotent_reply() {
    let pair = Pair::new();
    let id = Uuid::new_v4().to_string();
    let ask = [
        "ask",
        "bob",
        "private question with unique text",
        "--id",
        &id,
    ];
    cmd(&pair.a, &ask);
    assert_eq!(cmd(&pair.a, &["status", &id])["custody"], "staged");
    let queued = packet(&pair.db);
    let ciphertext = fs::read_to_string(&queued).unwrap();
    assert!(!ciphertext.contains(ask[2]));
    pair.drain_b();
    fs::remove_file(packet(&pair.da)).unwrap(); // drop the first receipt
    cmd(&pair.a, &ask);
    pair.drain_b();
    pair.drain_a();
    assert_eq!(cmd(&pair.a, &["status", &id])["custody"], "received");
    assert_eq!(cmd(&pair.b, &["inbox"]).as_array().unwrap().len(), 1);
    fails(&pair.a, &["ask", "bob", "changed goal", "--id", &id]);
    let rid = cmd(&pair.b, &["reply", "alice", &id, "the answer"])["id"].clone();
    assert_eq!(
        cmd(&pair.b, &["reply", "alice", &id, "the answer"])["id"],
        rid
    );
    fails(&pair.b, &["reply", "alice", &id, "a second answer"]);
    pair.drain_a();
    pair.drain_b();
    let status = cmd(&pair.a, &["status", &id]);
    assert_eq!(status["result_at_origin_connector"]["answer"], "the answer");
    assert_eq!(status["native_visibility"], "unobserved");
}

#[test]
fn correct_negative_positive_and_stale_revision() {
    let p = Pair::new();
    let sample = p.root.path().join("artifact");
    let mut results = Vec::new();
    for (content, revision) in [
        ("other", p.rev.as_str()),
        ("private-equality-fixture", &p.rev),
        ("x", "0000000000000000000000000000000000000000"),
    ] {
        fs::write(&sample, content).unwrap();
        let req = cmd(
            &p.a,
            &[
                "ask",
                "bob",
                "compare",
                "--attach",
                path(&sample),
                "--revision",
                revision,
            ],
        );
        let id = req["id"].as_str().unwrap();
        p.drain_b();
        if revision != p.rev {
            fails(&p.b, &["check", "alice", id]);
            assert!(cmd(&p.a, &["status", id])["result_at_origin_connector"].is_null());
            continue;
        }
        cmd(&p.b, &["check", "alice", id]);
        p.drain_a();
        let result = cmd(&p.a, &["status", id])["result_at_origin_connector"].clone();
        assert_eq!(result["evidence"]["revision"], p.rev);
        assert!(!result.to_string().contains("private-equality-fixture"));
        results.push(result["evidence"]["matches"].clone());
    }
    assert_eq!(results, vec![json!(false), json!(true)]);
}

#[test]
fn tamper_wrong_recipient_revocation_and_session_binding() {
    let p = Pair::new();
    cmd(&p.a, &["ask", "bob", "question"]);
    let file = packet(&p.db);
    let clean = fs::read(&file).unwrap();
    let mut wire: Value = serde_json::from_slice(&clean).unwrap();
    let mut sealed = wire["sealed"].as_str().unwrap().to_owned();
    let changed = if &sealed[..2] == "ff" { "00" } else { "ff" };
    sealed.replace_range(..2, changed);
    wire["sealed"] = json!(sealed);
    fs::write(&file, wire.to_string()).unwrap();
    assert_eq!(p.drain_b()["rejected"], 1);
    fs::write(p.da.join("wrong.handoff"), &clean).unwrap();
    assert_eq!(p.drain_a()["rejected"], 1);
    cmd(&p.b, &["revoke", "alice"]);
    fs::write(file, &clean).unwrap();
    assert_eq!(p.drain_b()["rejected"], 1);
    assert!(cmd(&p.b, &["inbox"]).as_array().unwrap().is_empty());
    fails(
        &p.b,
        &[
            "pair",
            "--name",
            "alice",
            "--key",
            &p.key,
            "--via",
            "drop:/tmp",
        ],
    );
    fails(&p.a, &["mcp", "--thread", "s2"]);
    fails(
        &p.a,
        &[
            "pair",
            "--name",
            "bad",
            "--key",
            &"00".repeat(32),
            "--via",
            "drop:/tmp",
        ],
    );
}

#[test]
fn simultaneous_retry_commits_one_request_and_one_response() {
    let p = Pair::new();
    let id = Uuid::new_v4().to_string();
    let parallel = |home: &Path, args: &[&str]| {
        std::thread::scope(|s| {
            let jobs: Vec<_> = (0..8).map(|_| s.spawn(|| cmd(home, args))).collect();
            let ids: Vec<_> = jobs
                .into_iter()
                .map(|j| j.join().unwrap()["id"].clone())
                .collect();
            assert!(ids.iter().all(|v| v == &ids[0]));
        });
    };
    parallel(&p.a, &["ask", "bob", "one logical job", "--id", &id]);
    p.drain_b();
    parallel(&p.b, &["reply", "alice", &id, "one logical answer"]);
    p.drain_a();
    assert_eq!(cmd(&p.a, &["inbox"]).as_array().unwrap().len(), 1);
    assert_eq!(cmd(&p.b, &["inbox"]).as_array().unwrap().len(), 1);
}

#[test]
fn outstanding_mcp_wait_allows_ping_and_cancellation_without_losing_request() {
    use std::io::{BufRead, BufReader, Write};
    use std::process::Stdio;
    let p = Pair::new();
    let mid = Uuid::new_v4().to_string();
    let mut child = Command::new(env!("CARGO_BIN_EXE_handoff"))
        .arg("--home")
        .arg(&p.a)
        .args(["mcp", "--thread", "s1"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut input = child.stdin.take().unwrap();
    let mut output = BufReader::new(child.stdout.take().unwrap()).lines();
    let req = json!({"jsonrpc":"2.0","method":"tools/call","id":1,"params":{"name":"handoff_ask",
        "arguments":{"peer":"bob","goal":"test cancellation","id":mid,"wait_seconds":3}}});
    writeln!(input, "{req}").unwrap();
    writeln!(input, "{}", json!({"jsonrpc":"2.0","method":"ping","id":2})).unwrap();
    input.flush().unwrap();
    let pong: Value = serde_json::from_str(&output.next().unwrap().unwrap()).unwrap();
    assert_eq!(pong["id"], 2);
    writeln!(
        input,
        "{}",
        json!({"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":1}})
    )
    .unwrap();
    input.flush().unwrap();
    let msg: Value = serde_json::from_str(&output.next().unwrap().unwrap()).unwrap();
    let result: Value =
        serde_json::from_str(msg["result"]["content"][0]["text"].as_str().unwrap()).unwrap();
    assert_eq!(result["status"]["wait_outcome"], "cancelled");
    p.drain_b();
    cmd(&p.b, &["reply", "alice", &mid, "late"]);
    p.drain_a();
    assert_eq!(
        cmd(&p.a, &["status", &mid, "--wait-seconds", "0"])["result_at_origin_connector"]["answer"],
        "late"
    );
    drop(input);
    assert!(child.wait().unwrap().success());
}

#[test]
fn only_a_typed_request_from_the_enrolled_peer_runs_automatically() {
    let p = Pair::new();
    let sample = p.root.path().join("sample");
    fs::write(&sample, "private-equality-fixture").unwrap();
    let key = cmd(&p.b, &["card"])["public_key"]
        .as_str()
        .unwrap()
        .to_string();
    let other = p.root.path().join("other");
    let other_key = cmd(
        &other,
        &[
            "init",
            "--host",
            "manual",
            "--thread",
            "other",
            "--project",
            path(p.root.path()),
        ],
    )["public_key"]
        .as_str()
        .unwrap()
        .to_string();
    cmd(
        &other,
        &[
            "pair",
            "--name",
            "bob",
            "--key",
            &key,
            "--via",
            &format!("drop:{}", path(&p.db)),
        ],
    );
    cmd(
        &p.b,
        &[
            "pair",
            "--name",
            "other",
            "--key",
            &other_key,
            "--via",
            "return-only",
        ],
    );
    fails(&p.b, &["ask", "other", "no outbound route"]);
    fails(&p.a, &["ask", "bob", "missing artifact", "--request-check"]);
    for (sender, typed) in [(&p.a, false), (&other, true), (&p.a, true)] {
        let mut args = vec![
            "ask",
            "bob",
            "please check this fixture",
            "--attach",
            path(&sample),
            "--revision",
            &p.rev,
        ];
        if typed {
            args.push("--request-check");
        }
        cmd(sender, &args);
    }
    p.drain_b();
    let sock = p.b.join("test.sock");
    let mut daemon = Command::new(env!("CARGO_BIN_EXE_handoff"))
        .arg("--home")
        .arg(&p.b)
        .args(["serve", "--check-from", "alice", "--socket", path(&sock)])
        .spawn()
        .unwrap();
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
    let inbox = loop {
        let inbox = cmd(&p.b, &["inbox"]);
        if inbox
            .as_array()
            .unwrap()
            .iter()
            .any(|r| !r["reply_id"].is_null())
            || std::time::Instant::now() >= deadline
        {
            break inbox;
        }
        std::thread::sleep(std::time::Duration::from_millis(20));
    };
    daemon.kill().unwrap();
    daemon.wait().unwrap();
    let rows = inbox.as_array().unwrap();
    assert_eq!(rows.len(), 3);
    for r in rows {
        let body = cmd(
            &p.b,
            &[
                "read",
                r["peer"].as_str().unwrap(),
                r["id"].as_str().unwrap(),
            ],
        );
        let authorized = r["peer"] == "alice" && body["message"]["request_check"] == true;
        assert_eq!(r["reply_id"].is_string(), authorized);
    }
}

#[test]
fn failed_custom_wake_is_not_redispatched_and_inbox_remains_readable() {
    use std::os::unix::fs::PermissionsExt;
    let pair = Pair::new();
    let id = cmd(&pair.a, &["ask", "bob", "a local test"])["id"]
        .as_str()
        .unwrap()
        .to_owned();
    pair.drain_b();
    let adapter = pair.root.path().join("custom-wake");
    fs::write(&adapter, "#!/bin/sh\nexit 1\n").unwrap();
    fs::set_permissions(&adapter, fs::Permissions::from_mode(0o700)).unwrap();
    let notify = || {
        Command::new(env!("CARGO_BIN_EXE_handoff"))
            .arg("--home")
            .arg(&pair.b)
            .args(["notify", "alice", &id])
            .env("HANDOFF_WAKE_ADAPTER", &adapter)
            .output()
            .unwrap()
    };
    let first = notify();
    assert!(first.status.success());
    let result: Value = serde_json::from_slice(&first.stdout).unwrap();
    assert_eq!(result["native_dispatch"], "uncertain_check_host");
    assert!(!notify().status.success());
    assert_eq!(
        cmd(&pair.b, &["read", "alice", &id])["message"]["goal"],
        "a local test"
    );
}

#[test]
fn t3_wakes_from_its_desktop_launcher_when_missing_from_path() {
    use std::os::unix::fs::PermissionsExt;
    let pair = Pair::new();
    let db = rusqlite::Connection::open(pair.b.join("state.db")).unwrap();
    db.execute("UPDATE config SET host='t3'", []).unwrap();
    let fake_home = pair.root.path();
    let dir = fake_home.join(".t3/bin");
    fs::create_dir_all(&dir).unwrap();
    let launcher = dir.join("t3");
    fs::write(
        &launcher,
        "#!/bin/sh\nprintf '%s\\n' \"$@\" >> \"$HOME/wakes\"\n",
    )
    .unwrap();
    fs::set_permissions(&launcher, fs::Permissions::from_mode(0o700)).unwrap();
    let id = cmd(&pair.a, &["ask", "bob", "private test task"])["id"]
        .as_str()
        .unwrap()
        .to_owned();
    pair.drain_b();
    let notify = || {
        Command::new(env!("CARGO_BIN_EXE_handoff"))
            .arg("--home")
            .arg(&pair.b)
            .args(["notify", "alice", &id])
            .env_remove("HANDOFF_WAKE_ADAPTER")
            .env("HOME", fake_home)
            .env("PATH", fake_home)
            .output()
            .unwrap()
    };
    assert!(notify().status.success());
    assert!(!notify().status.success());
    let wakes = fs::read_to_string(fake_home.join("wakes")).unwrap();
    assert_eq!(
        wakes.lines().take(3).collect::<Vec<_>>(),
        ["thread", "send", "s2"]
    );
    assert_eq!(wakes.lines().count(), 4);
    assert!(wakes.contains(&format!("inbox --id {id}")));
    assert!(!wakes.contains("private test task"));
}

#[test]
fn old_notice_can_be_inspected_without_opening_it() {
    let p = Pair::new();
    let id = cmd(&p.a, &["ask", "bob", "private original goal"])["id"]
        .as_str()
        .unwrap()
        .to_owned();
    p.drain_b();
    for _ in 0..100 {
        cmd(&p.a, &["ask", "bob", "later"]);
    }
    p.drain_b();
    let recent = cmd(&p.b, &["inbox"]);
    assert_eq!(recent.as_array().unwrap().len(), 100);
    assert!(!recent.as_array().unwrap().iter().any(|r| r["id"] == id));
    let inspect = || cmd(&p.b, &["inbox", "--id", &id]);
    let result = inspect();
    assert_eq!(result.as_array().unwrap().len(), 1);
    assert_eq!(result[0]["peer"], "alice");
    assert_eq!(result[0]["opened_locally"], false);
    assert!(!result.to_string().contains("private original goal"));
    assert_eq!(inspect(), result);
    cmd(&p.b, &["revoke", "alice"]);
    assert_eq!(inspect(), json!([]));
}
