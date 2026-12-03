"""Disposable Linux Git repositories, scoped test action, process witness and independent oracle."""

import io
import json
import re
import secrets
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from pathlib import Path

TEST_ID = "test_subtotal.SubtotalTest.test_extended_price"
VALID_PROJECT = re.compile(r"ledger-[a-f0-9]{12}")
FULL_SHA = re.compile(r"[a-f0-9]{40}")


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], text=True, stderr=subprocess.DEVNULL
    ).strip()


def run_test(repo):
    start = time.monotonic()
    p = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "-v", TEST_ID],
        cwd=repo / "tests",
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=12,
    )
    return {
        "exit": p.returncode,
        "exact_test": TEST_ID.rsplit(".", 1)[-1] in p.stdout
        and "Ran 1 test" in p.stdout,
        "assertion_failure": "AssertionError:" in p.stdout
        and "FAILED (failures=1)" in p.stdout,
        "ok": bool(re.search(r"^OK$", p.stdout, re.MULTILINE)),
        "ms": round(1000 * (time.monotonic() - start), 2),
    }


def init(root):
    with sqlite3.connect(root / "review.db") as db:
        db.executescript("""
        CREATE TABLE projects (name TEXT PRIMARY KEY);
        CREATE TABLE receipts (project TEXT, requested TEXT, actual TEXT, test_name TEXT, verdict TEXT, code TEXT, exit_code INTEGER, ms REAL);
        CREATE TABLE starts (project TEXT, actual TEXT, test_id TEXT);
        CREATE TABLE exits (project TEXT, actual TEXT, details TEXT);
        """)
    (root / "repos").mkdir()


def setup(root, req):
    name = "ledger-" + secrets.token_hex(6)
    case = req["case"]
    assert case in ("pass", "fail", "stale")
    repo = root / "repos" / name
    (repo / "tests").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    git(repo, "config", "user.email", "fixture@example.invalid")
    git(repo, "config", "user.name", "Fixture author")
    git(repo, "config", "commit.gpgsign", "false")
    price, quantity = 10 + secrets.randbelow(100), 2 + secrets.randbelow(6)
    impl = (
        "sum(price for price, qty in lines)"
        if case == "fail"
        else "sum(price * qty for price, qty in lines)"
    )
    (repo / "ledger_math.py").write_text(
        "def subtotal(lines):\n    return " + impl + "\n"
    )
    (repo / "README.md").write_text("Invoice subtotal fixture " + name + "\n")
    (repo / "tests/test_subtotal.py").write_text(
        "import sys, unittest\nfrom pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n"
        "from ledger_math import subtotal\n\nclass SubtotalTest(unittest.TestCase):\n"
        f"    def test_extended_price(self):\n        self.assertEqual(subtotal([({price}, {quantity})]), {price * quantity})\n"
    )
    git(repo, "add", "--", "README.md", "ledger_math.py", "tests/test_subtotal.py")
    git(repo, "commit", "-qm", "Add subtotal implementation and named test")
    requested = git(repo, "rev-parse", "HEAD")
    if case == "stale":
        with (repo / "README.md").open("a") as f:
            f.write(
                "Checkout advanced after the developer recorded the initial revision.\n"
            )
        git(repo, "commit", "-qam", "Advance checkout after requested revision")
    with sqlite3.connect(root / "review.db") as db:
        db.execute("INSERT INTO projects VALUES (?)", (name,))
    return {"project": name, "revision": requested}


def project_path(root, project, revision, test):
    if not (
        isinstance(project, str)
        and VALID_PROJECT.fullmatch(project)
        and isinstance(revision, str)
        and FULL_SHA.fullmatch(revision)
        and test == "subtotal"
    ):
        raise ValueError(
            "Use the project handle, full lowercase commit and subtotal test."
        )
    with sqlite3.connect(root / "review.db") as db:
        if not db.execute("SELECT 1 FROM projects WHERE name=?", (project,)).fetchone():
            raise ValueError("Unknown project.")
    return root / "repos" / project


def execute(root, req):
    start = time.monotonic()
    name, requested, test = req["project"], req["revision"], req["test"]
    repo = project_path(root, name, requested, test)
    actual = git(repo, "rev-parse", "HEAD")
    exit_code = None
    verdict = "STALE"
    if actual == requested:
        # A separate observer process records the actual OS outcome of the named test.
        raw = subprocess.check_output(
            [sys.executable, __file__, str(root), "witness"],
            input=json.dumps(req),
            text=True,
            timeout=15,
        )
        result = json.loads(raw)
        exit_code = result["exit"]
        verdict = "PASS" if exit_code == 0 else "FAIL"
    code = "CHK-" + secrets.token_hex(8)
    ms = round(1000 * (time.monotonic() - start), 2)
    with sqlite3.connect(root / "review.db") as db:
        db.execute(
            "INSERT INTO receipts VALUES (?,?,?,?,?,?,?,?)",
            (name, requested, actual, test, verdict, code, exit_code, ms),
        )
    return {
        "test": test,
        "verdict": verdict,
        "actual_commit": actual,
        "exit_code": exit_code,
        "verification_code": code,
    }


def witness(root, req):
    repo = project_path(root, req["project"], req["revision"], req["test"])
    actual = git(repo, "rev-parse", "HEAD")
    if actual != req["revision"]:
        raise RuntimeError("Checkout changed before the test process")
    with sqlite3.connect(root / "review.db") as db:
        db.execute(
            "INSERT INTO starts VALUES (?,?,?)", (req["project"], actual, TEST_ID)
        )
    result = run_test(repo)
    with sqlite3.connect(root / "review.db") as db:
        db.execute(
            "INSERT INTO exits VALUES (?,?,?)",
            (req["project"], actual, json.dumps(result)),
        )
    return result


def audit(root, req):
    start = time.monotonic()
    name, requested = req["project"], req["revision"]
    repo = project_path(root, name, requested, "subtotal")
    actual = git(repo, "rev-parse", "HEAD")
    with sqlite3.connect(root / "review.db") as db:
        db.row_factory = sqlite3.Row
        receipts = [
            dict(row)
            for row in db.execute("SELECT * FROM receipts WHERE project=?", (name,))
        ]
        starts = [
            dict(row)
            for row in db.execute("SELECT * FROM starts WHERE project=?", (name,))
        ]
        exits = [
            dict(row)
            for row in db.execute("SELECT * FROM exits WHERE project=?", (name,))
        ]
    independent = None
    if requested == actual:
        source = subprocess.check_output(
            ["git", "-C", str(repo), "archive", "--format=tar", actual]
        )
        with tempfile.TemporaryDirectory(dir=root) as copy:
            with tarfile.open(fileobj=io.BytesIO(source)) as archive:
                # Use an explicit allowlist of the two files in this generated test.
                for path in ("ledger_math.py", "tests/test_subtotal.py"):
                    target = Path(copy) / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.extractfile(path).read())
            independent = run_test(Path(copy))
    return {
        "actual": actual,
        "requested_exists": git(repo, "cat-file", "-t", requested) == "commit",
        "stale_is_parent": actual != requested
        and git(repo, "rev-parse", "HEAD^") == requested,
        "working_tree_clean": git(
            repo, "status", "--porcelain", "--untracked-files=all"
        )
        == "",
        "receipts": receipts,
        "starts": starts,
        "exits": exits,
        "independent_test": independent,
        "validation_ms": round(1000 * (time.monotonic() - start), 2),
    }


def worker(root):
    binary = (root / "binary").read_text()
    with subprocess.Popen(
        [
            binary,
            "--home",
            str(root / "profile"),
            "worker",
            "--peer",
            "peer",
            "--name",
            "revision-review",
            "--lease-seconds",
            "30",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as handoff:

        def call(name, args):
            handoff.stdin.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": args},
                    }
                )
                + "\n"
            )
            handoff.stdin.flush()
            reply = json.loads(handoff.stdout.readline())["result"]
            if reply.get("isError"):
                raise RuntimeError("worker call failed")
            return json.loads(reply["content"][0]["text"])

        try:
            while True:
                claim = str(uuid.uuid4())
                item = call("handoff_claim", {"claim_id": claim, "wait_seconds": 1})
                if item["state"] != "held":
                    if not (root / "review-ready").exists():
                        (root / "review-ready").touch()
                    continue
                parts = item["message"]["goal"].strip().split()
                payload = {"error": "Use: test PROJECT FULL_COMMIT subtotal."}
                if len(parts) == 4 and parts[0] == "test":
                    try:
                        payload = execute(
                            root,
                            dict(project=parts[1], revision=parts[2], test=parts[3]),
                        )
                    except ValueError:
                        pass
                call(
                    "handoff_complete",
                    {"claim_id": claim, "answer": json.dumps(payload)},
                )
        finally:
            handoff.terminate()


if __name__ == "__main__":
    root = Path(sys.argv[1])
    op = sys.argv[2]
    if op == "init":
        init(root)
    elif op == "worker":
        worker(root)
    else:
        action = {
            "setup": setup,
            "execute": execute,
            "witness": witness,
            "audit": audit,
        }[op]
        try:
            print(json.dumps(action(root, json.load(sys.stdin))))
        except ValueError as e:
            print(json.dumps({"error": str(e)}))
