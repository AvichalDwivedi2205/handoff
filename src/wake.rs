use anyhow::{Result, ensure};
use serde_json::Value;
use std::{
    env,
    io::{self, Write},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::{Duration, Instant},
};

pub fn adapter(host: &str) -> Result<Option<PathBuf>> {
    if let Some(raw) = env::var_os("HANDOFF_WAKE_ADAPTER") {
        let path = PathBuf::from(raw);
        ensure!(
            path.is_absolute() && path.is_file(),
            "HANDOFF_WAKE_ADAPTER must name an absolute executable file"
        );
        return Ok(Some(path));
    }
    ensure!(
        matches!(host, "codex" | "t3"),
        "set HANDOFF_WAKE_ADAPTER to a local executable for this host or use inbox polling"
    );
    Ok(None)
}

pub fn dispatch(path: &Path, event: &Value) -> io::Result<(bool, bool)> {
    let mut child = Command::new(path)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()?;
    let input = writeln!(child.stdin.take().expect("piped stdin"), "{event}");
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        if let Some(status) = child.try_wait()? {
            return Ok((input.is_ok() && status.success(), false));
        }
        if input.is_err() || Instant::now() >= deadline {
            let _ = child.kill();
            child.wait()?;
            return Ok((false, false));
        }
        std::thread::sleep(Duration::from_millis(20));
    }
}
