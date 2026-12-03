# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk==1.4.0", "mcp==2.3.0", "httpx==0.29.0"]
# ///
"""Compare hidden, discovered, and equivalent static skill documentation in native clients."""
import argparse
import ast
import asyncio
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import secrets
import statistics
import subprocess as sp
import sys
import tempfile
from types import SimpleNamespace

import httpx
from mcp import Client, StdioServerParameters

import native_stream as native
from single_call import endpoints, relay, sha

HERE = Path(__file__).resolve().parent
ORDER = [("claude", "generic"), ("cursor", "static"), ("claude", "selected"),
         ("cursor", "selected"), ("claude", "static"), ("cursor", "generic")]
PREFIX = "\n\nSelected A2A skill (application-supplied input documentation): "


def sha_text(text):
    return hashlib.sha256(text.encode()).hexdigest()


def wrapped_sources(root, source, skill):
    common = root / "candidate.py"
    common.write_bytes(source.read_bytes())
    original = common.read_text()
    tree = ast.parse(original)
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "a2a_ask")
    doc_literal = fn.body[0]
    plain = ast.get_docstring(fn, clean=True)
    old_literal = ast.get_source_segment(original, doc_literal)
    assert plain and old_literal and original.count(old_literal) == 1
    data = {k: skill[k] for k in ("id", "description", "examples")}
    expected = plain + PREFIX + json.dumps(data, ensure_ascii=True, separators=(",", ":"))
    # Only the original a2a_ask docstring is replaced in the static comparator.
    static = root / "operator_static.py"
    static.write_text(original.replace(old_literal, repr(expected)))
    programs = {}
    for name in ("generic", "static", "selected"):
        file = root / (name + ".py")
        setting = "os.environ['HANDOFF_A2A_SKILL_ID'] = " + repr(skill["id"]) if name == "selected" else "os.environ.pop('HANDOFF_A2A_SKILL_ID', None)"
        module = static if name == "static" else common
        file.write_text("import os, runpy\n" + setting + "\n" +
                        "from pathlib import Path\n" +
                        f"runpy.run_path(str(Path(__file__).with_name({module.name!r})), run_name='__main__')\n")
        programs[name] = file
    return common, static, programs, plain, expected


def gateway_program(root, binary, card):
    # paired_devices runs the supplied binary for several management commands.
    # Add the owner skill file only to our benchmark's 'handoff a2a' subprocess.
    program = root / "gateway"
    program.write_text(
        "#!" + sys.executable + "\nimport os, sys\n"
        + "from pathlib import Path\n"
        + f"binary = {str(binary.resolve())!r}\n"
        + "arguments = sys.argv[1:]\n"
        + "if 'a2a' in arguments:\n"
        + f"    arguments += ['--skills-file', str(Path(__file__).with_name({card.name!r}))]\n"
        + "os.execv(binary, [binary, *arguments])\n"
    )
    program.chmod(0o700)
    return program


async def preflight(base, token, programs, skill, plain, expected):
    async with httpx.AsyncClient(trust_env=False, headers={"Authorization": "Bearer " + token}, timeout=4) as http:
        response = await http.get(base + "/.well-known/agent-card.json")
        response.raise_for_status()
        if response.json()["skills"] != [skill]:
            raise ValueError("live gateway skill differs from owner registration")
    sets = {}
    for name, script in programs.items():
        server = StdioServerParameters(command=sys.executable, args=[str(script)],
                                       env={"HANDOFF_AGENT_URL": base, "HANDOFF_A2A_TOKEN": token, "HANDOFF_A2A_STREAM_SEND": "0"})
        async with Client(server) as host:
            reply = await host.list_tools()
            sets[name] = {t.name: t.model_dump(exclude_none=True) for t in reply.tools}
    generic = sets["generic"]
    if set(generic) != {"a2a_ask", "a2a_status"} or generic["a2a_ask"]["description"] != plain:
        raise ValueError("generic tool manifest changed unexpectedly")
    target = {**generic, "a2a_ask": {**generic["a2a_ask"], "description": expected}}
    if not (sets["selected"] == sets["static"] == target):
        raise ValueError("selected and static tools must match exactly except the registered change from generic")
    return {"advertised_card_matches": True, "selected_static_equal": True, "generic_differs_only_in_ask_description": True,
            "ask_description_sha256": {name: sha_text(v["a2a_ask"]["description"]) for name,v in sets.items()},
            "tools_sha256": {name: sha_text(json.dumps(v, sort_keys=True, separators=(",", ":"))) for name,v in sets.items()}}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--bridge", type=Path, required=True)
    p.add_argument("--remote-binary")
    p.add_argument("--output", type=Path, required=True)
    opts = p.parse_args()
    rows = [{"block": block, "choice": color, "host": host, "mode": mode, "passed": False}
            for block, (color, order) in enumerate([("amber", ORDER), ("teal", reversed(ORDER))], 1) for host, mode in order]
    info = {"assignments": rows, "sha256": {k: sha(v) for k,v in {
        "driver": Path(__file__), "native_driver": Path(native.__file__), "gateway": opts.binary,
        "plan": HERE/"native_skill_plan.md", "card": HERE/"native_skill_card.json",
        "worker": HERE/"clarification_worker.py", "relay": Path(native.single_call.__file__),
        "cursor_helper": Path(native.cursor_continuation.__file__), "claude_collector": Path(native.claude_turn.__file__)}.items()},
        "packages": {p: native.version(p) for p in ("a2a-sdk","mcp","httpx")}}
    def save():
        tmp = opts.output.with_suffix(opts.output.suffix + ".partial")
        tmp.write_text(json.dumps(info, indent=2) + "\n")
        os.replace(tmp, opts.output)
    with opts.output.open("x"):
        pass
    save()
    try:
        token = secrets.token_hex(32)
        info["host_versions"] = {p: sp.check_output([p, "--version"], text=True, timeout=12, stderr=sp.DEVNULL).strip()
                                 for p in ("claude", "cursor-agent")}
        with tempfile.TemporaryDirectory(prefix="native-skill-", dir="/tmp") as temp:
            root = Path(temp)
            card = root/"owner-skill.json"
            card.write_bytes((HERE/"native_skill_card.json").read_bytes())
            skill, = json.loads(card.read_bytes())
            common, static, programs, plain, expected = wrapped_sources(root, opts.bridge, skill)
            gateway = gateway_program(root, opts.binary, card)
            info["sha256"].update(candidate=sha(common), operator_static=sha(static), gateway_launcher=sha(gateway))
            info["launcher_sha256"] = {k:sha(v) for k,v in programs.items()}
            save()
            conf = SimpleNamespace(binary=gateway, host=opts.host, remote_binary=opts.remote_binary)
            with endpoints(conf, token) as (base, audit, linux), relay(base) as (observable, methods):
                info["sha256"]["linux_binary"] = linux
                if linux != native.LINUX:
                    raise ValueError("unexpected Linux binary")
                info["preflight"] = asyncio.run(preflight(observable, token, programs, skill, plain, expected))
                info["preflight"]["methods_excluded"] = methods.copy()
                save()
                for row in rows:
                    try:
                        native.run(row, root, programs[row["mode"]], base, observable, token, methods, audit)
                    except Exception as exc:
                        row["assignment_exception"] = type(exc).__name__
                    save()
                    print(row["block"], row["host"], row["mode"], row["passed"], row.get("methods", []), flush=True)
    except Exception as exc:
        info["setup_error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    summary = info["summary"] = {}
    for host in ("claude", "cursor"):
        for arm in ("generic", "static", "selected"):
            group=[r for r in rows if (r["host"],r["mode"])==(host,arm)]
            times=[r["native"]["seconds"] for r in group if "seconds" in r.get("native",{})]
            summary[host+"_"+arm] = {"passed":sum(r["passed"] for r in group),"assigned":len(group),
                                      "methods":dict(Counter(m for r in group for m in r.get("methods", []))),
                                      "median_s":statistics.median(times) if times else None,
                                      "effects":sum(r.get("effects",0) for r in group)}
    totals={a:sum(r["passed"] for r in rows if r["mode"]==a) for a in programs} if "preflight" in info else {}
    info["gate"] = bool(totals and totals["selected"] >= 3 and totals["selected"] > totals["generic"]
                        and all(summary[h+"_selected"]["passed"] for h in ("claude","cursor")))
    save()
    return int(not info["gate"])


if __name__ == "__main__":
    raise SystemExit(main())
