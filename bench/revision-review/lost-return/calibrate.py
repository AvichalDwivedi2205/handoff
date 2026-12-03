"""Local calibration without a network or model. Exercise the real fixture, return gate and pipe."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from operation import init, perform, register, state


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        init(root)
        for case in ("pass", "fail"):
            oid = str(uuid.uuid4())
            fixture = register(root, {"case": case, "id": oid, "fault": True})
            req = dict(fixture, id=oid, test="subtotal")
            assert perform(root, dict(req, lookup=True)) == {"pending": True}
            with ThreadPoolExecutor() as pool:
                first = pool.submit(perform, root, req)
                until = time.monotonic() + 8
                while time.monotonic() < until:
                    if state(root, {"id": oid})["response"]:
                        break
                    time.sleep(0.02)
                original = state(root, {"id": oid})
                assert (
                    original["starts"] == original["exits"] == 1
                    and not original["released"]
                    and not first.done()
                )
                again = pool.submit(perform, root, dict(req, lookup=True))
                (root / (oid + ".released")).touch()
                assert original["response"] == first.result(2) == again.result(2)
            assert perform(root, req) == original["response"]
            assert original["response"]["exit_code"] == (0 if case == "pass" else 1)
            assert (
                state(root, {"id": oid})["starts"]
                == state(root, {"id": oid})["exits"]
                == 1
            )
            try:
                perform(root, dict(req, id=str(uuid.uuid4())))
            except ValueError:
                pass
            else:
                raise AssertionError("wrong operation ID accepted")
            out = root / "log"
            out.write_text("")

            def reply(value, error=False):
                return {
                    "id": 1,
                    "result": {
                        "isError": error,
                        "content": [{"text": json.dumps(value)}],
                    },
                }

            frames = [
                reply({"pending": True}),
                reply(original["response"], True),
                reply(dict(original["response"], actual_commit="bad")),
                reply(original["response"]),
            ]
            data = "".join(json.dumps(f) + "\n" for f in frames).encode()
            witness = subprocess.run(
                [sys.executable, str(HERE / "stdio_witness.py"), "/bin/cat"],
                input=data,
                capture_output=True,
                check=True,
                timeout=10,
                env=dict(
                    os.environ, RETURN_LOG=str(out), RETURN_REVISION=fixture["revision"]
                ),
            )
            assert data == witness.stdout
            (entry,) = [json.loads(l) for l in out.read_text().splitlines()]
            assert entry["event"] == "receipt_delivered"
            assert (
                entry["code_sha256"]
                == hashlib.sha256(
                    original["response"]["verification_code"].encode()
                ).hexdigest()
            )
    print(
        "PASS: 2 real Git checkouts, gated commit and replay, bound operation, 8 observed stdio frames"
    )


if __name__ == "__main__":
    main()
