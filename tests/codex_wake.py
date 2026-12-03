"""Verify that a late reply wakes a disposable Codex session via an owner-selected local app server."""
import argparse
from contextlib import ExitStack
import json
import hashlib
import re
import shlex
import os
from pathlib import Path
import secrets
import subprocess as sp
import tempfile
import time
import uuid

ROOT=Path(__file__).resolve().parents[1]


class SSHFixture:
    """One disposable guest profile. SSH intake can persist requests while its verifier is offline."""
    def __init__(self, stack, host, config, key, env):
        assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*",host)
        env["HANDOFF_SSH_CONFIG"]=str(config.resolve())
        self.ssh=["ssh","-T","-F",config.resolve(),"-o","BatchMode=yes","-o","StrictHostKeyChecking=yes",host]
        self.work=self.remote("mktemp -d /tmp/hw-XXXXXXXX")
        assert re.fullmatch(r"/tmp/hw-[A-Za-z0-9]+",self.work)
        home=self.remote('printf %s "$HOME"')
        label="wake-"+uuid.uuid4().hex
        profile=home+"/.local/share/handoff/profiles/"+label
        self.route="ssh:"+host+"/"+label
        self.cmd=shlex.join([home+"/.local/bin/handoff","--home",profile])
        self.pid=None
        stack.callback(self.remote,shlex.join(["rm","-rf","--",self.work,profile]))
        stack.callback(self.stop)
        self.revision=self.remote(f"cd {self.work} && git init -q && git -c user.name=Pilot -c user.email=pilot@localhost commit --allow-empty -qm fixture && touch private && git rev-parse HEAD")
        self.key=self.cli("init","--host","manual","--thread","linux","--project",self.work,
                          "--fixture",self.work+"/private")["public_key"]
        self.cli("pair","--name","origin","--key",key,"--via","return-only")
    def remote(self,cmd):
        return sp.check_output([*self.ssh,cmd],text=True,timeout=15).strip()
    def cli(self,*args):
        return json.loads(self.remote(self.cmd+" "+shlex.join(args)))
    def start(self,contents):
        assert re.fullmatch(r"[a-f0-9]+",contents)
        self.remote("printf %s "+contents+" >"+self.work+"/private")
        self.pid=self.remote(f"nohup {self.cmd} serve --check-from origin --socket {self.work}/checker.sock </dev/null >{self.work}/log 2>&1 & echo $!")
        assert self.pid.isdecimal()
    def stop(self):
        if self.pid:
            self.remote("kill "+self.pid+" 2>/dev/null || true")
            self.pid=None


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--thread",required=True,help="existing disposable Codex session")
    p.add_argument("--project",required=True,type=Path)
    p.add_argument("--binary",type=Path,default=ROOT/"target/release/handoff")
    p.add_argument("--output",required=True,type=Path)
    p.add_argument("--trials",type=int,default=3)
    p.add_argument("--ssh-host",help="optional disposable Linux endpoint for an offline private-fixture check")
    p.add_argument("--ssh-config",type=Path)
    o=p.parse_args()
    if bool(o.ssh_host)!=bool(o.ssh_config):p.error("set both SSH options together")
    env={k:v for k,v in os.environ.items() if k not in ("CODEX_THREAD_ID","CODEX_SESSION_ID","T3CODE_THREAD_ID")}
    sessions=Path(env.get("CODEX_HOME",str(Path.home()/".codex")))/"sessions"
    rollout=next(sessions.rglob("*"+str(uuid.UUID(o.thread))+"*.jsonl"))
    binary=o.binary.resolve()
    def run(cmd,timeout=120):
        res=sp.run(cmd,text=True,env=env,cwd=o.project,timeout=timeout,capture_output=True)
        if res.returncode:raise RuntimeError((res.stderr or res.stdout)[-600:])
        return res.stdout
    def cli(profile,*args):
        return json.loads(run([binary,"--home",profile,*args]))
    report={"case":"reply authored after originating Codex turn exits","codex":run(["codex","--version"]).strip(),"trials":[]}
    with tempfile.TemporaryDirectory(dir="/tmp",prefix="wake-") as folder,ExitStack() as stack:
        base=Path(folder);a,b=base/"origin",base/"dest"
        ka=cli(a,"init","--host","codex","--thread",o.thread,"--project",o.project)["public_key"]
        guest=None
        if o.ssh_host:
            guest=SSHFixture(stack,o.ssh_host,o.ssh_config,ka,env)
            cli(a,"pair","--name","dest","--key",guest.key,"--via",guest.route)
            report["case"]="Codex turn ends with the Linux verifier offline; origin collects over SSH and resumes via local app server"
            report["guest"]=guest.remote("uname -srm")
        else:
            kb=cli(b,"init","--host","manual","--thread","worker","--project",base)["public_key"]
            for profile,peer,key,other in ((a,"dest",kb,b),(b,"origin",ka,a)):
                cli(profile,"pair","--name",peer,"--key",key,"--via","socket:"+str(other/"peer.sock"))
        sock=base/"codex.sock"; env["HANDOFF_CODEX_SOCKET"]=str(sock)
        cfg={"mcp_servers.handoff.command":str(binary),
             "mcp_servers.handoff.args":["--home",str(a),"mcp","--thread",o.thread],
             "model_reasoning_effort":"low"}
        for tool in ("handoff_ask","handoff_status"):
            cfg["mcp_servers.handoff.tools."+tool+".approval_mode"]="approve"
        flags=[s for k,v in cfg.items() for s in ("-c",k+"="+json.dumps(v))]
        def start(cmd,path):
            proc=sp.Popen(cmd,env=env,cwd=o.project,stdin=sp.DEVNULL,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
            def stop():
                proc.terminate()
                try: proc.wait(timeout=5)
                except sp.TimeoutExpired: proc.kill();proc.wait()
            stack.callback(stop)
            for _ in range(300):
                if path.is_socket():return stop
                if proc.poll() is not None:break
                time.sleep(.025)
            raise RuntimeError("fixture service did not open its socket")
        start([binary,"--home",a,"serve","--notify-incoming",*(["--collect-from","dest"] if guest else [])],a/"peer.sock")
        if not guest: start([binary,"--home",b,"serve"],b/"peer.sock")
        for index in range(o.trials):
            mid=str(uuid.uuid4())
            prompt=(f"Use handoff_ask once with id {mid}, peer dest and goal 'Return a fresh random receipt'. End this turn after dispatch. "
                    "When a later neutral notification for this request arrives, use handoff_status for that request and reply only with the exact answer.")
            if guest:
                kind=("match","different","stale")[index%3]
                sample=secrets.token_hex(18)
                data={"id":mid,"peer":"dest","goal":"Check the enrolled fixture","request_check":True,
                      "revision":"0"*40 if kind=="stale" else guest.revision,"artifact_name":"sample.txt","artifact_text":sample}
                prompt=("Submit exactly one handoff_ask with "+json.dumps(data)+
                        ". End your turn after dispatch. When the receiver later reports back, use handoff_status; output ONLY the "
                        "answer field verbatim, with no markdown.")
            out=run(["codex","exec","resume","--ignore-user-config",*flags,"--json",o.thread,prompt])
            assert any(json.loads(l).get("type")=="turn.completed" for l in out.splitlines())
            origin_status=cli(a,"status",mid)
            assert origin_status["custody"]=="received" and origin_status["result_at_origin_connector"] is None
            if sock.exists():sock.unlink()
            stop_server=start(["codex","app-server",*flags,"--listen","unix://"+str(sock)],sock)
            offset=rollout.stat().st_size
            # The original prompt could not contain the answer since it only exists after turn completion.
            secret="receipt-"+secrets.token_hex(12)
            start_time=time.monotonic()
            if guest:
                guest.start(sample if kind!="different" else secrets.token_hex(18))
                secret={"match":"Fixture matches","different":"Fixture differs","stale":"Fixture check unavailable"}[kind]
            else:
                cli(b,"reply","origin",mid,secret)
            visible=False; note=False; tool_evidence=False; settled=False
            with rollout.open("rb") as log:
                while time.monotonic()-start_time<65:
                    log.seek(offset); data=log.read().decode(errors="replace")
                    for line in data.splitlines():
                        try:x=json.loads(line)
                        except ValueError:continue
                        v=x.get("payload") or {}
                        if not isinstance(v,dict):continue
                        if visible and v.get("type")=="task_complete":settled=True
                        if v.get("role")=="user" and mid in line and "paired peer returned" in line:note=True
                        if secret in line and v.get("type") in ("function_call_output","mcp_tool_call_end","custom_tool_call_output"):tool_evidence=True
                        if v.get("role")=="assistant" and any(part.get("text","").strip()==secret for part in v.get("content",[]) if isinstance(part,dict)):visible=True
                    if visible and settled:break
                    time.sleep(.25)
            stop_server()
            if guest:guest.stop()
            inbox=cli(a,"inbox");rid=mid
            selected=next(i for i in inbox if i["kind"]=="reply" and cli(a,"read","dest",i["id"])["message"]["request"]==rid)
            row={"notification_dispatch":selected["notification"],"notice_in_native_history":note,
                 "tool_return_contains_private_answer":tool_evidence,"exact_visible_native_reply":visible,
                 "additional_driver_prompts":0,"seconds_after_peer_reply":round(time.monotonic()-start_time,3)}
            if guest:
                row["seconds_from_verifier_restart"]=row.pop("seconds_after_peer_reply")
                evidence=cli(a,"status",mid)["result_at_origin_connector"]["evidence"]
                row.update(kind=kind,linux_verifier_offline_at_turn_end=True,reverse_route="return-only",
                           peer_verified=(evidence.get("artifact_sha256")==hashlib.sha256(sample.encode()).hexdigest()
                            and ((evidence.get("outcome")=="unavailable" and "matches" not in evidence)
                                 if kind=="stale" else evidence.get("matches") is (kind=="match"))))
            report["trials"].append(row);o.output.write_text(json.dumps(report,indent=2)+"\n")
            print(row,flush=True)
            if not visible:break


if __name__=="__main__":main()
