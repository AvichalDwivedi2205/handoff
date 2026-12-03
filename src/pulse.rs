//! Best-effort cross-process wakeups. A notification carries no message or
//! authority: consumers always check SQLite and retain their periodic retry.
use notify::{Event, EventKind, RecommendedWatcher, RecursiveMode, Watcher};
use std::{
    fs::OpenOptions,
    io::Write,
    os::unix::fs::OpenOptionsExt,
    path::Path,
    sync::{Arc, Condvar, Mutex},
    time::Duration,
};

#[derive(Clone, Copy)]
pub enum Topic {
    Outbox,
    Work,
    Reply,
}

impl Topic {
    fn file(self) -> &'static str {
        match self {
            Self::Outbox => ".outbox-signal",
            Self::Work => ".work-signal",
            Self::Reply => ".reply-signal",
        }
    }
    pub fn signal(self, home: &Path) {
        // Open the existing marker only when a listener has created it. Never
        // block on an unexpected FIFO or follow symlinks at the marker path.
        if let Ok(mut f) = OpenOptions::new()
            .write(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(home.join(self.file()))
            && f.metadata().is_ok_and(|m| m.is_file())
        {
            let _ = f.write_all(b".");
        }
    }

    pub fn listen(
        self,
        home: &Path,
        mut wake: impl FnMut() + Send + 'static,
    ) -> Option<RecommendedWatcher> {
        let path = home.join(self.file());
        let setup = || -> anyhow::Result<RecommendedWatcher> {
            let file = OpenOptions::new()
                .write(true)
                .create(true)
                .truncate(false)
                .mode(0o600)
                .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
                .open(&path)?;
            anyhow::ensure!(
                file.metadata()?.is_file(),
                "expected a regular signal marker"
            );
            let mut watcher = notify::recommended_watcher(move |event: notify::Result<Event>| {
                if event.is_ok_and(|e| matches!(e.kind, EventKind::Modify(_) | EventKind::Any)) {
                    wake();
                }
            })?;
            watcher.watch(&path, RecursiveMode::NonRecursive)?;
            Ok(watcher)
        };
        match setup() {
            Ok(w) => Some(w),
            Err(err) => {
                eprintln!("{} unavailable, using periodic checks: {err}", self.file());
                None
            }
        }
    }
}

#[derive(Default)]
struct Epoch {
    count: Mutex<u64>,
    changed: Condvar,
}

pub struct Pulse {
    epoch: Arc<Epoch>,
    _watcher: Option<RecommendedWatcher>,
}

impl Pulse {
    pub fn new(home: &Path, topic: Topic) -> Self {
        let epoch = Arc::new(Epoch::default());
        let notify = Arc::clone(&epoch);
        let watcher = topic.listen(home, move || {
            let mut count = notify.count.lock().unwrap();
            *count = count.wrapping_add(1);
            notify.changed.notify_all();
        });
        Self {
            epoch,
            _watcher: watcher,
        }
    }
    pub fn version(&self) -> u64 {
        *self.epoch.count.lock().unwrap()
    }
    pub fn wait(&self, seen: u64, timeout: Duration) {
        let count = self.epoch.count.lock().unwrap();
        let _result = self
            .epoch
            .changed
            .wait_timeout_while(count, timeout, |n| *n == seen)
            .unwrap();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc;

    #[test]
    fn a_committed_work_hint_reaches_the_native_watcher() {
        let directory = tempfile::tempdir().unwrap();
        let (tx, rx) = mpsc::channel();
        let _watch = Topic::Work
            .listen(directory.path(), move || {
                let _ = tx.send(());
            })
            .unwrap();
        Topic::Work.signal(directory.path());
        rx.recv_timeout(Duration::from_secs(5)).unwrap();
    }
}
