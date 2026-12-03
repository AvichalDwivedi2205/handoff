"""Check public application skills through the real CLI and HTTP discovery endpoint."""

import argparse
import hashlib
import json
import os
import secrets
import select
import socket
import subprocess
import tempfile
from contextlib import ExitStack, closing, contextmanager
from http.client import HTTPConnection
from pathlib import Path

from a2a_turns import local_pair, stop

PUBLIC_URL = "https://fixture.example/a2a"
DEFAULT = [
    {
        "id": "text-handoff",
        "name": "Text handoff",
        "description": "Submit one text part and read the paired recipient's reply.",
        "tags": ["handoff"],
    }
]
SKILLS = [
    {
        "id": "lookup",
        "name": "Lookup",
        "description": "Use LOOKUP followed by a city.",
        "tags": ["weather"],
        "examples": ["LOOKUP München", "LOOKUP Pune"],
    },
    {
        "id": "forecast",
        "name": "Forecast",
        "description": "Use a city and date.",
        "tags": [],
    },
]


def command(binary, home, path=None, port=0):
    args = [
        binary,
        "--home",
        home,
        "a2a",
        "--peer",
        "dest",
        "--listen",
        f"127.0.0.1:{port}",
        "--public-url",
        PUBLIC_URL,
    ]
    return args if path is None else [*args, "--skills-file", path]


@contextmanager
def gateway(args, env):
    with subprocess.Popen(args, stderr=subprocess.PIPE, text=True, env=env) as proc:
        try:
            assert select.select([proc.stderr], [], [], 8)[0], (
                "gateway startup timed out"
            )
            line = proc.stderr.readline().strip()
            prefix = "Handoff A2A listening on "
            assert line.startswith(prefix), line
            yield line.removeprefix(prefix)
        finally:
            stop(proc)


def card(address, tag=None, method="GET"):
    with closing(HTTPConnection(address, timeout=5)) as conn:
        headers = {"If-None-Match": tag} if tag else {}
        conn.request(method, "/.well-known/agent-card.json", headers=headers)
        with conn.getresponse() as response:
            return response.status, response.read(), response.getheader("ETag")


def run(binary, previous, tmp, cleanup):
    local_pair(binary, previous, tmp, cleanup)
    origin, path = tmp / "origin", tmp / "skills.json"
    env = {**os.environ, "HANDOFF_A2A_TOKEN": secrets.token_hex(32)}

    with gateway(command(binary, origin), env) as address:
        default = card(address)
    assert default[0] == 200 and json.loads(default[1])["skills"] == DEFAULT
    assert default[2] == f'"{hashlib.sha256(default[1]).hexdigest()}"'
    if previous:
        with gateway(command(previous, origin), env) as address:
            assert card(address) == default, "default bytes or ETag changed"

    path.write_text(json.dumps(SKILLS), encoding="utf-8")
    with gateway(command(binary, origin, path), env) as address:
        status, body, tag = card(address, default[2])
        assert status == 200 and tag != default[2]
        assert json.loads(body) == {**json.loads(default[1]), "skills": SKILLS}
        assert tag == f'"{hashlib.sha256(body).hexdigest()}"'
        assert card(address, "W/" + tag) == (304, b"", tag)
        assert card(address, method="HEAD") == (200, b"", tag)
        same_as_default = json.dumps(DEFAULT).encode().ljust(64 * 1024, b" ")
        path.write_bytes(same_as_default)
        assert card(address) == (status, body, tag), "running card changed with file"
    with gateway(command(binary, origin, path), env) as address:
        assert card(address, tag) == default
    print(
        "PASS public skill syntax, unchanged default, content ETags and startup-only load"
    )

    invalid = [b"not JSON", b"\xff", b"{}", b"[]", same_as_default + b" "]
    skill = SKILLS[0]
    invalid_objects = [
        [skill, skill],
        [{k: v for k, v in skill.items() if k != "tags"}],
        [{**skill, "id": str(i)} for i in range(33)],
    ]
    for field, value in [
        ("id", "   "),
        ("id", "é" * 65),
        ("name", ""),
        ("name", "a" * 257),
        ("description", "\n"),
        ("description", "a" * 4097),
        ("tags", "single"),
        ("tags", [" "]),
        ("tags", ["a" * 129]),
        ("tags", ["x"] * 17),
        ("examples", None),
        ("examples", [42]),
        ("examples", [""]),
        ("examples", ["a" * 4097]),
        ("examples", ["x"] * 17),
        ("inputModes", ["text/plain"]),
        ("outputModes", ["image/png"]),
        ("securityRequirements", []),
        ("capabilities", {}),
    ]:
        invalid_objects.append([{**skill, field: value}])
    invalid.extend(json.dumps(obj).encode() for obj in invalid_objects)
    # Occupy the intended port. A bind error would hide the expected validation diagnostic.
    with closing(socket.socket()) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]

        def rejected(file):
            proc = subprocess.run(
                command(binary, origin, file, port),
                env=env,
                check=False,
                capture_output=True,
                text=True,
                timeout=4,
            )
            assert proc.returncode and "skill" in proc.stderr.lower(), proc.stderr
            assert "listening on" not in proc.stderr, proc.stderr

        for bad in invalid:
            path.write_bytes(bad)
            rejected(path)
        rejected(tmp / "missing")
        rejected(tmp)
        path.unlink()
        os.mkfifo(path)
        rejected(path)
    print(
        f"PASS {len(invalid) + 3} invalid skills configurations rejected before binding"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, default=Path("target/release/handoff"))
    parser.add_argument(
        "--previous-bin",
        type=Path,
        help="compare the unchanged default card byte-for-byte",
    )
    opts = parser.parse_args()
    with (
        tempfile.TemporaryDirectory(dir="/tmp", prefix="hs-") as tmp,
        ExitStack() as cleanup,
    ):
        run(
            opts.bin.resolve(),
            opts.previous_bin and opts.previous_bin.resolve(),
            Path(tmp),
            cleanup,
        )
