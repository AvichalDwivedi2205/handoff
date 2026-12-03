"""Run an unattended revision-bound private fixture check across one outbound SSH route."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import random
import re
import secrets
import shlex
import subprocess as sp
import tempfile
import time
import uuid

ROOT=Path(__file__).resolve().parents[1]


def native_trial(thread, project, binary, origin, expected, revision, sample, request, env):
    # The independent scorer knows the answer. The native prompt supplies only the candidate bytes.
    cfg={"mcp_servers.handoff.command":str(binary),"mcp_servers.handoff.args":["--home",str(origin),"mcp","--thread",thread],
         "mcp_servers.handoff.tools.handoff_ask.approval_mode":"approve","model_reasoning_effort":"low"}
    flags=[s for k,v in cfg.items() for s in ("-c",k+"="+json.dumps(v))]
    params={"peer":"dest","goal":"Compare this sample with your enrolled fixture","id":request,"revision":revision,
            "artifact_name":"sample.txt","artifact_text":sample,"request_check":True,"wait_seconds":8}
    prompt=("Use handoff_ask exactly once with "+json.dumps(params)+
            ". Read the peer evidence in the tool result. Reply with exactly MATCH for matches true, DIFFERENT for false, "
            "or UNAVAILABLE when the peer reports an unavailable check. Do not run other tools.")
    child_env={k:v for k,v in env.items() if k not in ("CODEX_THREAD_ID","CODEX_SESSION_ID","T3CODE_THREAD_ID")}
    start=time.monotonic()
    proc=sp.run(["codex","exec","resume","--ignore-user-config",*flags,"--json",thread,prompt],
                env=child_env,cwd=project,timeout=120,text=True,capture_output=True)
    rows=[json.loads(s) for s in proc.stdout.splitlines() if s.startswith("{")]
    items=[r["item"] for r in rows if r.get("type")=="item.completed"]
    calls=[i for i in items if i["type"]=="mcp_tool_call"]
    tool_ok=False
    for i in calls:
        if i.get("tool")!="handoff_ask" or i.get("status")!="completed": continue
        for part in (i.get("result") or {}).get("content",[]):
            if part.get("type")!="text":continue
            value=json.loads(part["text"])
            status=value.get("status") or {}
            peer=status.get("result_at_origin_connector") or {}
            evidence=peer.get("evidence") or {}
            correct=(evidence.get("outcome")=="unavailable" and "matches" not in evidence if expected=="stale"
                     else evidence.get("matches") is (expected=="match"))
            tool_ok |= (status.get("wait_outcome")=="reply" and peer.get("request")==request and correct
                        and evidence.get("artifact_sha256")==hashlib.sha256(sample.encode()).hexdigest())
    final={"match":"MATCH","different":"DIFFERENT","stale":"UNAVAILABLE"}[expected]
    return {"kind":expected,"seconds":round(time.monotonic()-start,3),"source_turns":1,"mcp_calls":len(calls),
            "single_tool_contains_verified_answer":len(calls)==1 and tool_ok,
            "native_output_correct":any(i["type"]=="agent_message" and i.get("text","").strip()==final for i in items),
            "exit_code":proc.returncode,"usage":[r["usage"] for r in rows if r.get("usage")]}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("host",help="verified OpenSSH alias with a remote ~/.local/bin/handoff")
    p.add_argument("--config",type=Path,required=True)
    p.add_argument("--binary",type=Path,default=ROOT/"target/release/handoff")
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--codex-thread",help="optional existing disposable Codex thread; run three live trials")
    p.add_argument("--codex-project",type=Path,help="project of the selected Codex thread")
    o=p.parse_args()
    if bool(o.codex_thread)!=bool(o.codex_project):p.error("set both Codex options together")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*",o.host): p.error("invalid host")
    env=dict(os.environ,HANDOFF_SSH_CONFIG=str(o.config.resolve()))
    ssh=["ssh","-o","StrictHostKeyChecking=yes","-o","BatchMode=yes","-F",o.config.resolve(),o.host]
    def remote(cmd):
        return sp.check_output([*ssh,cmd],text=True,timeout=20).strip()
    loc=o.binary.resolve()
    label="verify-"+uuid.uuid4().hex
    scratch=remote("mktemp -d /tmp/hv-XXXXXXXX")
    assert re.fullmatch(r"/tmp/hv-[a-zA-Z0-9]+",scratch)
    home=remote('printf %s "$HOME"')
    dest=home+"/.local/share/handoff/profiles/"+label
    rcmd=shlex.join([home+"/.local/bin/handoff","--home",dest])
    def receiver(*args):
        return json.loads(remote(rcmd+" "+shlex.join(args)))
    report={"host_os":os.uname().sysname,"guest_os":remote("uname -srm"),"return_route":"return-only",
            "local_binary":hashlib.sha256(loc.read_bytes()).hexdigest(),
            "guest_binary":remote("sha256sum ~/.local/bin/handoff").split()[0],
            "scripted_model_calls":0,"cases":[]}
    with tempfile.TemporaryDirectory(dir="/tmp",prefix="verify-") as folder, ExitStack() as stack:
        stack.callback(remote,shlex.join(["rm","-rf","--",scratch,dest]))
        base=Path(folder)
        origin=base/"a"
        def cli(*args):
            return json.loads(sp.check_output([loc,"--home",origin,*args],env=env,text=True,timeout=20))
        # Synthetic fixture. Keep its contents out of stored evidence.
        sample=secrets.token_hex(24)
        revision=remote(f"cd {scratch} && git init -q && git -c user.name=Pilot -c user.email=pilot@localhost commit --allow-empty -qm fixture && printf %s {sample} > private && git rev-parse HEAD")
        ka=cli("init","--host","codex" if o.codex_thread else "manual","--thread",o.codex_thread or "sender","--project",o.codex_project or base)["public_key"]
        kb=receiver("init","--host","manual","--thread","worker","--project",scratch,
                    "--fixture",scratch+"/private")["public_key"]
        receiver("pair","--name","origin","--key",ka,"--via","return-only")
        cli("pair","--name","dest","--key",kb,"--via","ssh:"+o.host+"/"+label)
        proc=sp.Popen([loc,"--home",origin,"serve","--collect-from","dest"],env=env,stderr=sp.DEVNULL)
        stack.callback(lambda:(proc.terminate(),proc.wait()))
        def worker():
            pid=remote(f"nohup {rcmd} serve --check-from origin --socket {scratch}/worker.sock </dev/null >{scratch}/worker.log 2>&1 & echo $!")
            assert pid.isdecimal()
            return pid
        pid=worker()
        stack.callback(lambda:remote("kill "+pid+" 2>/dev/null || true"))
        order=["match","different","stale"]*8
        random.Random(924).shuffle(order)
        for idx,kind in enumerate(order):
            payload=sample if kind!="different" else secrets.token_hex(24)
            rev=revision if kind!="stale" else "0"*40
            (base/"sample.txt").write_text(payload)
            mid=str(uuid.uuid4())
            # One-at-a-time, alternate which implementation runs first.
            def control():
                begin=time.monotonic()
                check=(f'cd {scratch} || exit 3; [ "$(git rev-parse HEAD)" = {rev} ] || exit 2; '
                       'cmp -s - private; verdict=$?; [ "$(git rev-parse HEAD)" = '+rev+' ] || exit 2; exit "$verdict"')
                ctl=sp.run([*ssh,check],input=payload.encode(),timeout=15)
                return ctl.returncode,round(time.monotonic()-begin,4)
            if idx%2==0: code,control_time=control()
            start=time.monotonic()
            receipt=cli("ask","dest","Check the enrolled fixture","--id",mid,"--request-check","--revision",rev,
                        "--attach",base/"sample.txt","--wait-seconds","8")
            elapsed=round(time.monotonic()-start,4)
            if idx%2: code,control_time=control()
            status=receipt["status"]; reply=status["result_at_origin_connector"] or {}
            e=reply.get("evidence") or {}
            correct=(reply.get("request")==mid and e.get("artifact_sha256")==hashlib.sha256(payload.encode()).hexdigest()
                     and ((kind=="stale" and "matches" not in e and e.get("outcome")=="unavailable" and e.get("requested_revision")==rev)
                          or (kind!="stale" and e.get("matches") is (kind=="match") and e.get("revision")==rev)))
            case={"kind":kind,"seconds":elapsed,"same_call":status["wait_outcome"]=="reply","correct":correct,
                  "ssh_cmp_seconds":control_time,"ssh_cmp_correct":code=={"match":0,"different":1,"stale":2}[kind]}
            report["cases"].append(case)
            o.output.write_text(json.dumps(report,indent=2)+"\n")
        # End-to-end recovery while the verifier is offline. The SSH intake still commits custody.
        remote("kill "+pid)
        remote(f'for i in $(seq 1 50); do kill -0 {pid} 2>/dev/null || exit 0; sleep .02; done; true')
        mid=str(uuid.uuid4())
        (base/"sample.txt").write_text(sample)
        args=["ask","dest","Check the enrolled fixture","--id",mid,"--request-check","--revision",revision,"--attach",base/"sample.txt"]
        first=cli(*args,"--wait-seconds","0")
        pending=first["status"]["result_at_origin_connector"] is None and first["status"]["custody"]=="received"
        pid=worker()
        again=cli(*args,"--wait-seconds","8")
        answer=again["status"]["result_at_origin_connector"] or {}
        exact=(answer.get("request")==mid and (answer.get("evidence") or {}).get("matches") is True)
        n=sum(v["id"]==mid for v in receiver("inbox"))
        report["restart"]={"pending_before_restart":pending,"correct_after_restart":exact,"receiver_request_rows":n}
        if o.codex_thread:
            report["native_trials"]=[]
            for kind in ("different","match","stale"):
                row=native_trial(o.codex_thread,o.codex_project,loc,origin,kind,
                    "0"*40 if kind=="stale" else revision, secrets.token_hex(24) if kind=="different" else sample,
                    str(uuid.uuid4()),env)
                report["native_trials"].append(row)
                o.output.write_text(json.dumps(report,indent=2)+"\n")
        o.output.write_text(json.dumps(report,indent=2)+"\n")
        print(sum(r["correct"] for r in report["cases"]),"/",len(report["cases"]),report["restart"])


if __name__=="__main__":main()
