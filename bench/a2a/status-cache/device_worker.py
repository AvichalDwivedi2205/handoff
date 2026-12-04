"""Run in the disposable Linux profile. Record each actual claim independently."""

import asyncio
import hashlib
import json
import signal
import sys
from pathlib import Path


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


async def serve(root):
    from digest_worker import worker
    from ready_worker import drain_ready

    binary = (root / "binary").read_text().strip()
    proc = await asyncio.create_subprocess_exec(
        binary,
        "--home",
        str(root / "profile"),
        "worker",
        "--peer",
        "peer",
        "--name",
        "digest",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )

    def claimed(text):
        with (root / "claims").open("a") as f:
            print(digest(text), file=f)

    job = asyncio.create_task(
        worker(proc, claimed, mode="ready4", ready_policy=drain_ready)
    )
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, job.cancel)
    (root / "review-ready").touch()
    try:
        await job
    finally:
        if proc.returncode is None:
            proc.terminate()
        await proc.wait()


if __name__ == "__main__":
    root = Path(sys.argv[1])
    command = sys.argv[2]
    if command == "init":
        (root / "claims").touch()
    elif command == "worker":
        asyncio.run(serve(root))
    elif command == "audit":
        print(json.dumps((root / "claims").read_text().splitlines()))
    elif command == "phases":
        path = root / "phases"
        print(json.dumps(path.read_text().splitlines() if path.exists() else []))
    else:
        raise ValueError("unknown command")
