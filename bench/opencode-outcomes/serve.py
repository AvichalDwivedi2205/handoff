"""Run the two registered comparison tasks using the stock A2A Serve ACP launcher."""

import argparse
import importlib.util
import json
import shlex
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
SUITE = HERE.parent / "a2a-serve"
sys.path.insert(0, str(SUITE))
spec = importlib.util.spec_from_file_location("native_serve", SUITE / "run.py")
suite = importlib.util.module_from_spec(spec)
spec.loader.exec_module(suite)
from rpc import ask, exchange


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", required=True)
    p.add_argument("--remote-root", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    args.out.touch(exist_ok=False)
    root = args.remote_root

    def remote(*argv):
        return subprocess.check_output(
            ["ssh", "-T", "-o", "BatchMode=yes", args.host, shlex.join(map(str, argv))],
            text=True,
        )

    rows = []
    for case, filename in (("present", "receipt.txt"), ("missing", "absent.txt")):
        label = "serve-" + uuid.uuid4().hex
        work = root / label / "workspace"

        def action(name, label=label):
            return remote("python3", root / "destination.py", root, name, label)

        link = None
        row = {"case": case}
        rows.append(row)
        try:
            action("setup")
            # These private fixtures use OpenCode's non-Git project rooted at /.
            cfg = work / "opencode.json"
            remote(
                "python3",
                "-c",
                "import json,sys;from pathlib import Path;p=Path(sys.argv[1]);c=json.loads(p.read_text());c['permission']={'*':'deny','read':{'*':'deny',sys.argv[2]:'allow'},'external_directory':'deny'};p.write_text(json.dumps(c))",
                cfg,
                (work / "receipt.txt").relative_to("/"),
            )
            conf = json.loads(action("serve"))
            link = suite.Forward(args.host, conf["port"])
            link.start()

            def cut(link=link, row=row):
                link.stop()
                with socket.socket() as s:
                    s.settimeout(1)
                    row["disconnected"] = s.connect_ex(("127.0.0.1", link.local)) != 0
                link.start()

            prompt = f"Use the read tool on {filename} in this workspace and return the exact contents. Read only that file."
            url = f"http://127.0.0.1:{link.local}/"
            ask(url, conf["token"], prompt, cut, row, time.monotonic() + 180)
            task = exchange(
                url,
                conf["token"],
                "GetTask",
                {"id": row["task_id"], "historyLength": 0},
            )
            row["artifacts"] = [
                p["text"]
                for a in task.get("artifacts", [])
                for p in a.get("parts", [])
                if "text" in p
            ]
            row["observer"] = json.loads(action("observe"))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
            row["error"] = type(e).__name__
        finally:
            if link:
                link.stop()
            action("stop")
            args.out.write_text(json.dumps(rows, indent=2) + "\n")
            print(case, row.get("observed_state"), row.get("error"), flush=True)


if __name__ == "__main__":
    main()
