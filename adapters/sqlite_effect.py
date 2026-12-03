"""Commit one held assignment's application writes and replayable answer together."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing


def _transaction_owned(action, _a, _b, _database, _trigger):
    # In particular, sqlite3.executescript can implicitly commit a transaction.
    if action in (
        sqlite3.SQLITE_TRANSACTION,
        sqlite3.SQLITE_ATTACH,
        sqlite3.SQLITE_DETACH,
    ):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def apply_sqlite_once(database, assignment, operation, apply):
    """Run apply(connection, message) in the application database, or replay its answer.

    operation identifies the logical handler. Keep it stable across retries. All
    effects of the trusted callback must be writes on the supplied connection.
    The caller owns lease management and submits the returned answer to Handoff.
    """
    if assignment.get("state") != "held":
        raise ValueError("expected a held Handoff assignment")
    key = assignment.get("idempotency_key")
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("receiver did not supply a valid idempotency key")
    if not isinstance(operation, str) or not operation.strip():
        raise ValueError("expected a stable operation name")
    message = assignment["message"]
    encoded = json.dumps(
        [operation, message], sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode()
    intent = hashlib.sha256(encoded).digest()
    with closing(sqlite3.connect(database, isolation_level=None)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("PRAGMA database_list").fetchone()[2] or db.execute(
            "PRAGMA journal_mode"
        ).fetchone()[0] in ("off", "memory"):
            raise ValueError(
                "expected an on-disk application database with crash recovery enabled"
            )
        db.execute("""CREATE TABLE IF NOT EXISTS handoff_effect_receipts (
                      idempotency_key TEXT PRIMARY KEY NOT NULL,
                      intent BLOB NOT NULL, answer TEXT NOT NULL)""")
        saved = db.execute(
            "SELECT intent, answer FROM handoff_effect_receipts WHERE idempotency_key=?",
            (key,),
        ).fetchone()
        if saved is not None:
            if saved[0] != intent:
                raise ValueError(
                    "idempotency key already used for a different operation or message"
                )
            return saved[1]
        db.set_authorizer(_transaction_owned)
        answer = apply(db, message)
        # Python 3.10 cannot clear a registered SQLite authorizer with None.
        # This private connection closes if the callback raises.
        db.set_authorizer(lambda *_: sqlite3.SQLITE_OK)
        if (
            not isinstance(answer, str)
            or not answer.strip()
            or len(answer.encode()) > 16384
        ):
            raise ValueError(
                "callback must return a nonempty Handoff answer of at most 16384 bytes"
            )
        db.execute(
            "INSERT INTO handoff_effect_receipts VALUES(?,?,?)", (key, intent, answer)
        )
        db.commit()
        return answer
