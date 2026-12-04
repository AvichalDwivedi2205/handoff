"""Start the shipped reader and capture a private native trace for independent scoring."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

root = Path(sys.argv[1])
params = json.loads((root / "params").read_text())
work = Path(params["work"])
if sys.argv[2] == "worker":
    spy = root / "trace-opencode"
    spy.write_text(
        "#!/usr/bin/env python3\nimport runpy,sys\n"
        f"sys.argv=[__file__,{str(root)!r},'trace',*sys.argv[1:]]\n"
        f"runpy.run_path({str(root / 'operation.py')!r},run_name='__main__')\n"
    )
    spy.chmod(0o700)
    home = work.parent / "home"
    home.mkdir(exist_ok=True)
    os.environ.update(
        HOME=str(home),
        OPENCODE_CONFIG=str(work / "opencode.json"),
        OPENCODE_DISABLE_AUTOUPDATE="1",
        OPENCODE_DISABLE_MODELS_FETCH="1",
        XDG_DATA_HOME=str(home / "data"),
        XDG_CONFIG_HOME=str(home / "config"),
        XDG_STATE_HOME=str(home / "state"),
        XDG_CACHE_HOME=str(home / "cache"),
    )
    (root / "review-ready").touch()
    os.execv(
        sys.executable,
        [
            sys.executable,
            str(root / "reader.py"),
            "--bin",
            (root / "binary").read_text(),
            "--peer",
            "peer",
            "--worker",
            "review",
            "--home",
            str(root / "profile"),
            "--workspace",
            str(work),
            "--opencode",
            str(spy),
            "--model",
            params["model"],
            "--require-read",
            "receipt.txt",
        ],
    )
elif sys.argv[2] == "trace":
    trace = subprocess.run(
        [params["opencode"], *sys.argv[3:]], stdout=subprocess.PIPE, check=False
    )
    (root / "trace.jsonl").write_bytes(trace.stdout)
    sys.stdout.buffer.write(trace.stdout)
    sys.exit(trace.returncode)
elif sys.argv[2] == "observe":
    events = [
        json.loads(x)
        for x in (root / "trace.jsonl").read_bytes().splitlines()
        if x.startswith(b"{")
    ]
    reads = []
    for event in events:
        part = event.get("part", {})
        if event["type"] == "tool_use" and part["tool"] == "read":
            state = part["state"]
            reads.append(
                {
                    "file": Path(state["input"]["filePath"]).name,
                    "status": state["status"],
                }
            )
    log = work.parent / "home/data/opencode/log/opencode.log"
    instances = (
        [
            line.split('message="creating instance" directory=', 1)[1].strip()
            for line in log.read_text(errors="replace").splitlines()
            if 'message="creating instance" directory=' in line
        ]
        if log.exists()
        else []
    )
    receipt = (work / "receipt.txt").read_text().strip()
    texts = [e["part"]["text"] for e in events if e["type"] == "text"]
    print(
        json.dumps(
            {
                "receipt": receipt,
                "reads": reads,
                "event_types": [e["type"] for e in events],
                "session_hashes": sorted(
                    {
                        hashlib.sha256(e["sessionID"].encode()).hexdigest()
                        for e in events
                        if e.get("sessionID")
                    }
                ),
                "instance_used_workspace": bool(instances)
                and all(path == str(work) for path in instances),
                "old_rule_state": "COMPLETED",
                "old_rule_has_receipt": any(receipt in s for s in texts),
            }
        )
    )
