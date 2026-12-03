"""Opt-in smoke test using two operator-selected disposable native sessions and live model turns."""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess as sp
import tempfile
import time
import uuid
from contextlib import ExitStack

ROOT = Path(__file__).resolve().parents[1]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--codex-thread", required=True)
    p.add_argument("--t3-thread", required=True)
    p.add_argument("--t3-base", type=Path, required=True)
    p.add_argument("--project", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    o = p.parse_args()
    binary = ROOT / "target/release/handoff"
    env = dict(os.environ, T3CODE_HOME=str(o.t3_base.resolve()))
    for key in ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "T3CODE_THREAD_ID"):
        env.pop(key, None)
    cwd = o.project.resolve()
    t3, codex = (shutil.which(k) for k in ("t3", "codex"))
    if not t3 or not codex:
        p.error("t3 and codex must be on PATH")

    def run(argv, timeout=150):
        ret = sp.run(argv, env=env, cwd=cwd, timeout=timeout, capture_output=True, text=True)
        if ret.returncode:
            raise RuntimeError(ret.stderr[-800:] or ret.stdout[-800:])
        return ret.stdout

    def cli(profile, *args):
        return json.loads(run([binary, "--home", profile, *args]))

    generic = [t3, "thread"]
    with tempfile.TemporaryDirectory(prefix="native-", dir="/tmp") as tmp, ExitStack() as stack:
        a, b = Path(tmp)/"origin", Path(tmp)/"dest"
        ak = cli(a, "init", "--host", "codex", "--thread", o.codex_thread, "--project", cwd)["public_key"]
        bk = cli(b, "init", "--host", "t3", "--thread", o.t3_thread, "--project", cwd)["public_key"]
        cli(a, "pair", "--name", "dest", "--key", bk, "--via", "socket:" + str(b/"peer.sock"))
        cli(b, "pair", "--name", "origin", "--key", ak, "--via", "socket:" + str(a/"peer.sock"))
        bootstrap = ("For the next synthetic connector test in this disposable thread, use " +
                     shlex.join([str(binary), "--home", str(b)]) +
                     " as your local handoff CLI. On a neutral notification, run inbox, then read origin ID. "
                     "When the peer asks for a short echo, run reply origin ID ANSWER. Confirm setup with READY.")
        run([*generic, "send", "--wait", o.t3_thread, bootstrap])
        for profile in (a, b):
            proc = sp.Popen([binary, "--home", profile, "serve", "--notify-incoming"],
                            env=env, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
            stack.callback(lambda pr=proc: (pr.terminate(), pr.wait()))
            for _ in range(150):
                if (profile/"peer.sock").exists():
                    break
                time.sleep(.02)
        mid, nonce = str(uuid.uuid4()), "pilot-" + uuid.uuid4().hex[:12]

        def turn(prompt):
            cfg = {"mcp_servers.handoff.command":str(binary),
                   "mcp_servers.handoff.args":["--home", str(a), "mcp", "--thread",o.codex_thread],
                   "model_reasoning_effort":"low"}
            # Applies only to these local, synthetic-test tools in this subprocess.
            for tool in ("handoff_ask", "handoff_status", "handoff_inbox", "handoff_read"):
                cfg[f"mcp_servers.handoff.tools.{tool}.approval_mode"] = "approve"
            flags = [k for name, value in cfg.items() for k in ("-c", name+"="+json.dumps(value))]
            out = run([codex, "exec", "resume", "--ignore-user-config", *flags, "--json",o.codex_thread, prompt])
            rows = [json.loads(line) for line in out.splitlines() if line.strip()]
            return [row["item"] for row in rows if row["type"]=="item.completed"]

        def timing(start):
            return round(time.monotonic()-start, 3)

        start = time.monotonic()
        sender = turn(f'Use handoff_ask with peer dest, id {mid}, and goal "Reply with exactly {nonce}". End after sending.')
        assert any(i.get("tool")=="handoff_ask" and i.get("status")=="completed" for i in sender)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            result = cli(a, "status", mid)["result_at_origin_connector"]
            if result:
                break
            time.sleep(.25)
        assert result and result["answer"] == nonce
        returned = timing(start)
        view = json.loads(run([*generic, "show", "--messages","8","--json",o.t3_thread]))
        assert any(mid in msg.get("text","") and msg["role"] == "user" for msg in view["messages"])
        for _ in range(50):
            notes = cli(a, "inbox")
            if notes and notes[0]["notification"] not in (None,"dispatch_pending"):
                break
            time.sleep(.1)
        origin = turn(f'Read handoff_status for {mid} and reply only with the exact peer answer.')
        assert any(i.get("tool") == "handoff_status" and i.get("status")=="completed" and nonce in json.dumps(i.get("result")) for i in origin)
        assert any(i["type"]=="agent_message" and i["text"].strip()==nonce for i in origin)
        report = {"trial":"smoke test, explicit origin pull", "codex":run([codex,"--version"]).strip(),
                  "t3":run([t3,"--version"]).strip(), "request_sent_by_native_mcp":True,
                  "request_id_visible_in_t3_history":True, "peer_answer_exact":True,
                  "origin_dispatch":notes[0]["notification"],"explicit_origin_read_matched":True,
                  "seconds_to_observe_connector_reply":returned,"seconds_to_explicit_origin_observation":timing(start)}
        o.output.write_text(json.dumps(report,indent=2)+"\n")
        print(json.dumps(report))


if __name__ == "__main__":
    main()
