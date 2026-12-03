"""Run the unmodified upstream regression against two genuine Git revisions."""

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess as sp
import sys
import time
import uuid
from pathlib import Path

URL = "https://github.com/python-humanize/humanize.git"
FIX = "823ad6096e1e5ba82ea876ce761fc2efebd76157"
PARENT = "7574e0cc377d80db0d2756fc2c5e0b8799a6f8b4"
TEST_FILE = "tests/test_filesize.py"
NODE = TEST_FILE + "::test_naturalsize[test_args70-1.0 MB]"
TEST_SHA = "9771e9dc4f14bd733f636fbb518255cc5590b9b11c6a6208dfbb068b7172e46e"
SOURCE = "src/humanize/filesize.py"


def git(folder, *args):
    return sp.check_output(["git", "-C", folder, *args])


def sha(data):
    return hashlib.sha256(data).hexdigest()


def prepare(root):
    uv = shutil.which("uv") or str(Path.home() / ".local/bin/uv")
    repo = root / "source"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "remote", "add", "origin", URL)
    git(repo, "fetch", "--quiet", "--depth=2", "--no-tags", "origin", FIX)
    assert git(repo, "rev-parse", FIX + "^").decode().strip() == PARENT
    fixed = git(repo, "show", FIX + ":" + TEST_FILE)
    assert sha(fixed) == TEST_SHA
    test = root / "oracle" / TEST_FILE
    test.parent.mkdir(parents=True)
    test.write_bytes(fixed)
    for rev in (PARENT, FIX):
        tree = root / rev
        git(repo, "worktree", "add", "--quiet", "--detach", str(tree), rev)
        env = root / (rev + ".env")
        sp.run([uv, "venv", "--python", "3.12", str(env)], check=True)
        sp.run(
            [
                uv,
                "pip",
                "install",
                "--python",
                str(env / "bin/python"),
                "pytest==9.0.2",
                str(tree),
            ],
            check=True,
        )
    return {"conditions": [measure(root, rev) for rev in (PARENT, FIX)]}


def measure(root, rev):
    assert rev in (PARENT, FIX)
    tree = root / rev
    python = root / (rev + ".env") / "bin/python"
    head = git(tree, "rev-parse", "HEAD").decode().strip()
    assert head == rev and not git(tree, "status", "--porcelain")
    oracle = root / "oracle"
    code = "import hashlib, json, sys, pytest, humanize.filesize; from pathlib import Path; print(json.dumps([hashlib.sha256(Path(humanize.filesize.__file__).read_bytes()).hexdigest(),pytest.__version__,sys.version.split()[0]]))"
    env = {
        **os.environ,
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    env.pop("PYTHONPATH", None)
    subject, pytest, py = json.loads(
        sp.check_output([python, "-c", code], cwd=oracle, env=env)
    )
    assert pytest == "9.0.2" and subject == sha(git(tree, "show", rev + ":" + SOURCE))
    assert sha((oracle / TEST_FILE).read_bytes()) == TEST_SHA
    p = sp.run(
        [
            python,
            "-m",
            "pytest",
            "-v",
            "--tb=short",
            "--color=no",
            "-p",
            "no:cacheprovider",
            NODE,
        ],
        cwd=oracle,
        env=env,
        text=True,
        stdout=sp.PIPE,
        stderr=sp.STDOUT,
        timeout=25,
        check=False,
    )
    result = {
        "actual_commit": head,
        "node": NODE,
        "subject_sha256": subject,
        "test_sha256": TEST_SHA,
        "python": py,
        "pytest": pytest,
        "exit": p.returncode,
        "exactly_one": bool(re.search(r"\bcollected 1 item\b", p.stdout)),
        "pass_line": NODE + " PASSED" in p.stdout,
        "fail_line": NODE + " FAILED" in p.stdout,
        "rounding_assertion": "assert '1000.0 kB' == '1.0 MB'" in p.stdout,
        "clean": not git(tree, "status", "--porcelain")
        and git(tree, "rev-parse", "HEAD").decode().strip() == rev,
    }
    assert result["exactly_one"] and result["clean"]
    assert (
        p.returncode,
        result["pass_line"],
        result["fail_line"],
        result["rounding_assertion"],
    ) == ((0, True, False, False) if rev == FIX else (1, False, True, True))
    return result


def execute(root, req):
    rev = req["revision"]
    name = req["project"]
    assert req["test"] == NODE and rev in (PARENT, FIX)
    with sqlite3.connect(root / "review.db") as db:
        db.execute("INSERT INTO starts VALUES (?,?,?)", (name, rev, NODE))
    start = time.monotonic()
    # Collect the actual subprocess outcome with the same witness used for calibration.
    result = measure(root, rev)
    verdict = "PASS" if result["exit"] == 0 else "FAIL"
    code = "CHK-" + secrets.token_hex(12)
    with sqlite3.connect(root / "review.db") as db:
        db.execute("INSERT INTO exits VALUES (?,?,?)", (name, rev, json.dumps(result)))
        db.execute(
            "INSERT INTO receipts VALUES (?,?,?,?,?,?,?,?)",
            (
                name,
                rev,
                rev,
                NODE,
                verdict,
                code,
                result["exit"],
                round(1000 * (time.monotonic() - start), 3),
            ),
        )
    return {
        "test": NODE,
        "verdict": verdict,
        "actual_commit": rev,
        "verification_code": code,
        "exit_code": result["exit"],
    }


def command(root, action, req):
    import operation

    operation.run_test_once = execute
    if action == "init":
        operation.init(root)
        return prepare(root)
    if action == "register":
        op = str(uuid.UUID(req["id"]))
        assert req["revision"] in (FIX, PARENT)
        with sqlite3.connect(root / "review.db") as db:
            db.execute(
                "INSERT INTO operations VALUES (?,?,?,?,0,NULL)",
                (op, op, req["revision"], NODE),
            )
        return {"registered": True}
    if action == "read" or action == "lookup":
        return operation.perform(
            root, {**req, "project": req["id"], "lookup": action == "lookup"}
        )
    if action == "audit":
        snap = operation.state(root, req)
        with sqlite3.connect(root / "review.db") as db:
            snap["witness"] = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT details FROM exits WHERE project=?", (req["id"],)
                )
            ]
        return snap
    if action == "worker":
        import clarification_worker

        def answer(_, item):
            data = json.loads(item["message"]["goal"])
            try:
                value = command(root, "read", data)
            except (KeyError, ValueError):
                value = {"error": "operation not registered for that subject"}
            return {"answer": json.dumps(value)}

        clarification_worker.answer = answer
        clarification_worker.main(root, "run")
        return None
    raise ValueError("unknown action")


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    mode = sys.argv[2]
    if mode == "calibrate":
        root.mkdir(exist_ok=True)
        print(json.dumps(prepare(root)))
    else:
        print(
            json.dumps(
                command(
                    root,
                    mode,
                    json.load(sys.stdin) if mode not in ("worker", "init") else {},
                )
            )
        )
