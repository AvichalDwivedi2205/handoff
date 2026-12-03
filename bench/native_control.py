"""Positive control for one warm native Codex → T3 → Codex text round trip."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import time
import uuid


def serve_tool(invoke, pattern):
    # Bind the only operation to one owner-selected test thread.
    for line in sys.stdin:
        q = json.loads(line)
        if "id" not in q:
            continue
        if q["method"] == "initialize":
            result = {"protocolVersion":"2025-11-25","capabilities":{"tools":{}},
                      "serverInfo":{"name":"native-control","version":"1"}}
        elif q["method"] == "tools/list":
            result = {"tools":[{"name":"native_echo","description":"Ask the selected T3 test thread to echo a token.",
                                "inputSchema":{"type":"object","required":["token"],"properties":{"token":{"type":"string"}}}}]}
        elif q["method"] == "tools/call":
            token = q["params"]["arguments"]["token"]
            if q["params"]["name"] != "native_echo" or not re.fullmatch(pattern,token):
                raise ValueError("invalid test input")
            result = invoke(token)
        else:
            result = {}
        print(json.dumps({"jsonrpc":"2.0","id":q["id"],"result":result}),flush=True)


def serve(t3, base, thread, lookup=False):
    def invoke(token):
        out = sp.run([t3,"thread","send","--base-dir",base,"--wait","--json",thread,
                      ("Return the registered answer for " + token + "." if lookup else "Reply with exactly " + token)],capture_output=True,text=True,timeout=100)
        result = {"isError":out.returncode!=0,"content":[{"type":"text","text":out.stdout or out.stderr}]}
        return result
    serve_tool(invoke, r"pilot-[a-f0-9]{12}")


def claude_lookup(project, session, model, observation):
    def invoke(token):
        proc = sp.run(["claude","-p","--resume",session,"--model",model,"--tools","","--strict-mcp-config",
                       "--permission-mode","dontAsk","--output-format","json",
                       f"Look up {token} in your registered table for the enrolled origin. Return only the answer."],
                      cwd=project,stdin=sp.DEVNULL,capture_output=True,text=True,timeout=110)
        reply = json.loads(proc.stdout) if proc.returncode == 0 else {}
        ok = reply.get("session_id") == session and reply.get("is_error") is False
        answer = reply.get("result","").strip() if ok else ""
        Path(observation).write_text(json.dumps({"session_confirmed":ok,
            "answer_digest":hashlib.sha256(answer.encode()).hexdigest()}))
        return {"isError":not ok,"content":[{"type":"text","text":answer if ok else "native lookup failed"}]}
    serve_tool(invoke,r"[a-f0-9]{16}")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--codex-thread",required=True)
    p.add_argument("--t3-thread",required=True)
    p.add_argument("--t3-base",type=Path,required=True)
    p.add_argument("--project",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    o=p.parse_args()
    t3=shutil.which("t3")
    if not t3: p.error("t3 must be installed")
    cfg={"mcp_servers.control.command":sys.executable,
         "mcp_servers.control.args":[str(Path(__file__).resolve()),"serve",t3,str(o.t3_base.resolve()),o.t3_thread],
         "mcp_servers.control.tools.native_echo.approval_mode":"approve","model_reasoning_effort":"low"}
    args=[s for k,v in cfg.items() for s in ("-c",k+"="+json.dumps(v))]
    env={k:v for k,v in os.environ.items() if k not in ("CODEX_THREAD_ID","CODEX_SESSION_ID","T3CODE_THREAD_ID")}
    token="pilot-"+uuid.uuid4().hex[:12]
    start=time.monotonic()
    proc=sp.run(["codex","exec","resume","--ignore-user-config",*args,"--json",o.codex_thread,
                 f"Use the native_echo tool once with token {token}. Return only the exact reply from the peer."],
                env=env,cwd=o.project,capture_output=True,text=True,timeout=150,check=True)
    elapsed=time.monotonic()-start
    items=[v["item"] for v in map(json.loads,proc.stdout.splitlines()) if v["type"]=="item.completed"]
    assert any(i.get("tool")=="native_echo" and i.get("status")=="completed" and token in json.dumps(i.get("result")) for i in items)
    assert any(i["type"]=="agent_message" and i["text"].strip()==token for i in items)
    history=json.loads(sp.check_output([t3,"thread","show","--base-dir",o.t3_base,"--messages","8","--json",o.t3_thread],text=True))
    assert any(m["role"]=="assistant" and m["text"].strip()==token for m in history["messages"])
    result={"trial":"one warm native text echo via synchronous t3 thread send --wait and scoped MCP wrapper",
            "exact_answer_in_t3_and_codex":True,"seconds_to_origin_observation":round(elapsed,3)}
    o.output.write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(result))


if __name__=="__main__":
    if sys.argv[1:2] == ["claude-lookup"]:
        claude_lookup(*sys.argv[2:])
    elif sys.argv[1:2] in (["serve"], ["lookup"]):
        serve(*sys.argv[2:], lookup=sys.argv[1]=="lookup")
    else:
        main()
