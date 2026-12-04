"""Provision pinned, checksum-checked study inputs in the caller's private Linux scratch directory."""

import hashlib
import json
import shutil
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

base = Path(sys.argv[1])
(base / "bin").mkdir()
artifacts = (
    (
        "pyproject.toml",
        "https://raw.githubusercontent.com/pypa/build/60e8752f69178d2b2c3563e9c8fa17aa6e11b12c/pyproject.toml",
        "9fe741aa945d7a827ffcb413be6f046ec8a534f6ad4bc1db9121b2b516e7f904",
        None,
        None,
    ),
    (
        "opencode.tgz",
        "https://registry.npmjs.org/opencode-linux-x64/-/opencode-linux-x64-1.19.6.tgz",
        "378f7ba827c63e61390e35b9b26336c56b202bfe71a531cd10b488da771321ff",
        "package/bin/opencode",
        "opencode",
    ),
    (
        "serve.tgz",
        "https://github.com/a2aproject/a2a-serve/releases/download/v0.1.0/a2a-serve_0.1.0_linux_amd64.tar.gz",
        "b2a07326990f89027cb00337e8976e035e0b6c740c6e8557ece94a21ac1ebcb4",
        "a2a-serve",
        "a2a-serve",
    ),
)
rows = []
for name, url, expected, member, out in artifacts:
    path = base / name
    started = time.monotonic()
    with urllib.request.urlopen(url, timeout=90) as resp, path.open("wb") as f:
        shutil.copyfileobj(resp, f)
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != expected:
        raise ValueError("invalid checksum: " + name)
    if member:
        with tarfile.open(path, "r:gz") as tar:
            with tar.extractfile(member) as inp, (base / "bin" / out).open("wb") as f:
                shutil.copyfileobj(inp, f)
            (base / "bin" / out).chmod(0o700)
    rows.append(
        {
            "artifact": name,
            "sha256": expected,
            "bytes": path.stat().st_size,
            "download_verify_extract_ms": round((time.monotonic() - started) * 1000),
        }
    )
print(json.dumps(rows))
