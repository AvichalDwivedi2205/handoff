"""Read-only observations of one lookup from a single monotonic clock."""

import sqlite3
import threading
import time
from contextlib import closing


class LookupTrace:
    def __init__(self, origin, dest, mid, start):
        self.profiles = [origin, dest]
        self.mid = mid
        self.start = start
        self.observed = {}
        self.stop = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self.observe)

    def observe(self):
        def mark(key):
            self.observed.setdefault(key, round(time.monotonic() - self.start, 3))

        try:
            with (
                closing(self.connect(self.profiles[0])) as origin,
                closing(self.connect(self.profiles[1])) as dest,
            ):
                while True:
                    if origin.execute(
                        "SELECT 1 FROM outgoing WHERE id=?", (self.mid,)
                    ).fetchone():
                        mark("origin_accepted")
                    row = dest.execute(
                        "SELECT notification,seen,reply FROM incoming WHERE id=?",
                        (self.mid,),
                    ).fetchone()
                    if row:
                        mark("recipient_stored")
                        notice, seen, reply = row
                        if notice:
                            mark("notification_" + notice)
                        if seen:
                            mark("recipient_opened")
                        if reply:
                            mark("recipient_committed_reply")
                    if origin.execute(
                        "SELECT 1 FROM returns WHERE request=?", (self.mid,)
                    ).fetchone():
                        mark("origin_stored_reply")
                    if self.stop.wait(0.1):
                        break
        except sqlite3.Error as error:
            self.error = type(error).__name__

    @staticmethod
    def connect(profile):
        return sqlite3.connect((profile / "state.db").as_uri() + "?mode=ro", uri=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join()
