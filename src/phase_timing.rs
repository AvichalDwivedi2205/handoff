//! Opt-in diagnostic markers for the two-host handoff benchmark.
use std::{
    fs::{File, OpenOptions},
    io::Write,
    os::unix::fs::OpenOptionsExt,
    sync::OnceLock,
    time::{SystemTime, UNIX_EPOCH},
};

fn trace() -> Option<&'static File> {
    static TRACE: OnceLock<Option<File>> = OnceLock::new();
    TRACE
        .get_or_init(|| {
            let path = std::env::var_os("HANDOFF_PHASE_TRACE")?;
            OpenOptions::new()
                .create(true)
                .append(true)
                .mode(0o600)
                .open(path)
                .ok()
        })
        .as_ref()
}

pub fn now() -> Option<u128> {
    trace()?;
    Some(
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .ok()?
            .as_nanos(),
    )
}

pub fn record_at(phase: &str, id: &str, time: Option<u128>) {
    if let Some(time) = time
        && let Some(mut file) = trace()
    {
        let _ = file.write_all(format!("{time} {phase} {id}\n").as_bytes());
    }
}

pub fn record(phase: &str, id: &str) {
    record_at(phase, id, now());
}
