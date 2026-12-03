"""Exercise replay, rollback and concurrent claims against a real file database."""

import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapters"))
from sqlite_effect import apply_sqlite_once


class EffectTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "app.db"
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("CREATE TABLE ticket(title TEXT)")
        self.item = {
            "state": "held",
            "idempotency_key": "a" * 64,
            "message": {"goal": "fix"},
        }

    def run_effect(self, apply, **changes):
        return apply_sqlite_once(self.database, self.item | changes, "issue", apply)

    @staticmethod
    def ticket(db, msg):
        return str(db.execute("INSERT INTO ticket VALUES(?)", (msg["goal"],)).lastrowid)

    def test_takeover_and_isolation(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(
                list(
                    pool.map(
                        lambda i: self.run_effect(self.ticket, claim_id=str(i)),
                        range(16),
                    )
                ),
                ["1"] * 16,
            )
        with self.assertRaises(ValueError):
            self.run_effect(self.ticket, message={"goal": "another intent"})
        with self.assertRaises(ValueError):
            self.run_effect(self.ticket, idempotency_key=None)
        self.assertEqual(self.run_effect(self.ticket, idempotency_key="b" * 64), "2")

    def test_failed_callbacks_and_invalid_answers_roll_back(self):
        def failure(db, msg):
            self.ticket(db, msg)
            raise RuntimeError("callback failed")

        def accidental_commit(db, msg):
            self.ticket(db, msg)
            db.commit()

        def invalid(db, msg):
            self.ticket(db, msg)
            return " "

        for handler, error in [
            (failure, RuntimeError),
            (accidental_commit, sqlite3.DatabaseError),
            (invalid, ValueError),
        ]:
            with self.assertRaises(error):
                self.run_effect(handler)
        self.assertEqual(self.run_effect(self.ticket), "1")


if __name__ == "__main__":
    unittest.main()
