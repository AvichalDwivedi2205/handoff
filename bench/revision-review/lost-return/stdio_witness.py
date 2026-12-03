"""Transparent JSON-lines stdio witness. Record one code hash only on a full MCP tool response."""

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time


def pump(reader, writer):
    try:
        for line in reader:
            writer.write(line)
            writer.flush()
    except (BrokenPipeError, OSError, ValueError):
        pass
    finally:
        writer.close()


def main():
    proc = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    threading.Thread(
        target=pump, args=(sys.stdin.buffer, proc.stdin), daemon=True
    ).start()
    try:
        with open(os.environ["RETURN_LOG"], "a", buffering=1) as log:
            for line in proc.stdout:
                value = json.loads(line)
                codes = set(re.findall(rb"\bCHK-[a-f0-9]{16}\b", line))
                revisions = set(
                    re.findall(rb"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])", line)
                )
                complete = (
                    isinstance(value.get("result"), dict)
                    and "content" in value["result"]
                    and not value["result"].get("isError")
                    and len(codes) == 1
                    and os.environ["RETURN_REVISION"].encode() in revisions
                )
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
                if complete:
                    print(
                        json.dumps(
                            dict(
                                event="receipt_delivered",
                                at_ns=time.monotonic_ns(),
                                code_sha256=hashlib.sha256(codes.pop()).hexdigest(),
                            )
                        ),
                        file=log,
                    )
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait()


if __name__ == "__main__":
    main()
