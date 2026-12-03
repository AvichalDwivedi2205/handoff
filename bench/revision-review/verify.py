"""Check the public synthetic Git fixtures locally with Git and Python."""

import hashlib
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEST = "test_subtotal.SubtotalTest.test_extended_price"


def require(value, message):
    if not value:
        raise ValueError(message)


def check(row, archive, root):
    project = row["project"]
    require(re.fullmatch(r"ledger-[0-9a-f]{12}", project), "unexpected project name")
    bundle = root / (project + ".bundle")
    member = archive.getmember(bundle.name)
    require(member.isfile(), "missing regular bundle")
    bundle.write_bytes(archive.extractfile(member).read())
    require(
        hashlib.sha256(bundle.read_bytes()).hexdigest() == row["git_bundle_sha256"],
        "bundle digest mismatch",
    )
    repo = root / project
    subprocess.run(
        ["git", "clone", "--quiet", str(bundle), str(repo)], check=True, timeout=15
    )
    actual = subprocess.check_output(
        ["git", "-C", repo, "rev-parse", "HEAD"], text=True
    ).strip()
    require(
        actual == row["actual_commit"], "recorded checkout differs from bundled HEAD"
    )
    audit = row["audit"]
    if row["case"] == "stale":
        parent = subprocess.check_output(
            ["git", "-C", repo, "rev-parse", "HEAD^"], text=True
        ).strip()
        require(
            parent == row["requested_commit"],
            "stale request did not address the parent",
        )
        require(
            audit["process_starts"] == 0 and audit["process_exits"] == [],
            "recorded stale test execution",
        )
        return "checkout moved, no test launched in original audit"
    require(row["requested_commit"] == actual, "request and checkout differ")
    result = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "-v", TEST],
        check=False,
        cwd=repo / "tests",
        capture_output=True,
        text=True,
        timeout=15,
    )
    exit_code = {"pass": 0, "fail": 1}[row["case"]]
    require(
        result.returncode == exit_code
        and "Ran 1 test" in result.stderr
        and TEST.split(".")[-1] in result.stderr,
        "named test did not reproduce its recorded outcome",
    )
    if exit_code:
        require(
            "AssertionError" in result.stderr and "failures=1" in result.stderr,
            "test failed for a different reason",
        )
    require(
        audit["independent_archive_test"]["exit"] == exit_code,
        "recorded independent verdict differs",
    )
    return f"named test exit {exit_code}"


def main():
    result = json.loads((HERE / "corrected-results.json").read_bytes())
    path = HERE / "corrected-results.checkouts.tar.gz"
    require(
        hashlib.sha256(path.read_bytes()).hexdigest() == result["checkouts_sha256"],
        "archive digest mismatch",
    )
    require(result["test"] == TEST, "unexpected registered test")
    rows = result["assignments"]
    expected = {
        (arm, case) for arm in ("handoff", "ssh") for case in ("pass", "fail", "stale")
    }
    require(
        len(rows) == 6 and {(r["arm"], r["case"]) for r in rows} == expected,
        "incomplete case matrix",
    )
    with (
        tempfile.TemporaryDirectory() as directory,
        tarfile.open(path, "r:gz") as archive,
    ):
        require(
            sorted(archive.getnames())
            == sorted(r["project"] + ".bundle" for r in rows),
            "unexpected archive members",
        )
        for row in rows:
            outcome = check(row, archive, Path(directory))
            print(f"{row['arm']:7} {row['case']:5}  {outcome}")
    print(
        "Verified 6 checkout fixtures. Native session visibility is recorded in the live study."
    )


if __name__ == "__main__":
    main()
