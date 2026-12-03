"""Counterbalanced live Codex / T3 return-path pilot using disposable native sessions."""
import argparse
from contextlib import ExitStack
import hashlib
import itertools
import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import subprocess as sp
import sys
import tempfile
import time
import uuid
from lookup_trace import LookupTrace

ROOT = Path(__file__).resolve().parents[1]


def run(cmd, cwd, env, timeout=120):
    p = sp.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout)[-400:])
    return p.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("codex-thread", "t3-base", "project", "previous", "output"):
        parser.add_argument("--" + arg, required=True)
    recipient = parser.add_mutually_exclusive_group(required=True)
    recipient.add_argument("--t3-thread")
    recipient.add_argument("--fresh-recipient", action="store_true",
                           help="Create a disposable T3 fixture and wait for its READY turn to finish.")
    parser.add_argument("--enroll-recipient", action="store_true", help="Verify the destination worker grant inside its T3 session before a lookup.")
    parser.add_argument("--arm", choices=("native", "same_turn", "previous"),
                        help="Run one traced lookup on this fresh pair of disposable sessions.")
    parser.add_argument("--t3-cli", type=Path, help="T3 launcher for test setup and the native control")
    parser.add_argument("--model", help="Pin the originating Codex model in a paired run.")
    parser.add_argument("--binary", type=Path, default=ROOT/"target/release/handoff")
    o = parser.parse_args()
    if o.fresh_recipient and not (o.arm and o.model):
        parser.error("--fresh-recipient requires --arm and --model")
    if o.enroll_recipient and not (o.fresh_recipient and o.arm == "same_turn"):
        parser.error("--enroll-recipient requires --fresh-recipient --arm same_turn")
    cwd = Path(o.project).resolve()
    env = dict(os.environ, T3CODE_HOME=str(Path(o.t3_base).resolve()))
    for key in ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "T3CODE_THREAD_ID"):
        env.pop(key, None)
    current, previous = o.binary.resolve(), Path(o.previous).resolve()
    t3 = str(o.t3_cli.resolve()) if o.t3_cli else shutil.which("t3")
    orders = [(o.arm,)] if o.arm else list(itertools.permutations(("previous", "same_turn", "native")))
    cases = [(block, arm, "pilot-"+secrets.token_hex(6), "answer-"+secrets.token_hex(8), str(uuid.uuid4()))
             for block, order in enumerate(orders,1) for arm in order]
    report = {"design": "single traced lookup" if o.arm else "six counterbalanced blocks on one warm session pair", "deadline_s": 120,
              "origin":run(["codex","--version"],cwd,env).strip(), "destination":run([t3,"--version"],cwd,env).strip(),
              "previous_sha256":hashlib.sha256(previous.read_bytes()).hexdigest(),
              "candidate_sha256":hashlib.sha256(current.read_bytes()).hexdigest(),"rows":[]}
    output = Path(o.output)
    def persist():
        tmp = output.with_suffix(".tmp")
        tmp.write_text(json.dumps(report,indent=2)+"\n")
        tmp.replace(output)
    def setup_failed(phase):
        report["rows"].append({"block":1,"arm":o.arm,"exact":False,"failed_phase":phase,"readiness_verified":False})
        persist()
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="returns-") as scratch:
        base = Path(scratch)
        a,b = base/"a",base/"b"
        def cli(binary, profile, *args):
            return json.loads(run([binary,"--home",profile,*args],cwd,env))
        # Use the same receiver CLI for all bridge reads and replies. Only the origin feature changes.
        prepare = ("Synthetic lookup test. The table below belongs only to this T3 session. "
                   "For each direct lookup reply with only its registered answer. For a neutral handoff "
                   "notification use "+shlex.join([str(previous),"--home",str(b)])+
                   " as your CLI. Read origin ID, then reply origin ID ANSWER using the matching table entry. "
                   "Do not relay any other entry or send messages elsewhere. Confirm setup with READY.\n"+
                   "\n".join(f"{key} {answer}" for _,_,key,answer,_ in cases))
        if o.fresh_recipient:
            ready = json.loads(run([t3,"thread","start","--wait","--json","--provider","codex",
                                    "--model",o.model,"--option","reasoningEffort=low",str(cwd),prepare],cwd,env))
            if ready.get("status") != "completed" or ready.get("reply","").strip() != "READY":
                setup_failed("recipient_setup")
                return
            o.t3_thread = ready["threadId"]
        ka = cli(previous,a,"init","--host","codex","--thread",o.codex_thread,"--project",cwd)["public_key"]
        kb = cli(previous,b,"init","--host","t3","--thread",o.t3_thread,"--project",cwd)["public_key"]
        for profile,peer,key,other in ((a,"dest",kb,b),(b,"origin",ka,a)):
            cli(previous,profile,"pair","--name",peer,"--key",key,"--via","socket:"+str(other/"peer.sock"))
        if o.enroll_recipient:
            receiver = shlex.join([str(current), "--home", str(b), "worker", "--peer", "origin", "--name", "lookup"])
            enroll = (
                f"I authorize this session to handle ordinary table lookups from the paired origin in this fixture. "
                f"Use this scoped worker command: {receiver} . When a Handoff notice arrives, use its UUID for both "
                "REQUEST and CLAIM. Run the worker subcommand open REQUEST --claim-id CLAIM. If it returns held "
                "and the goal is a lookup in your registered table, run complete CLAIM ANSWER with the matching answer. "
                "Leave any other request pending. Preserve your normal host permissions. "
                "To verify the connection now, run the ready subcommand and return only the receiver_key it reports."
            )
            before_enrollment = time.monotonic()
            proof = json.loads(run([t3,"thread","send","--wait","--json",o.t3_thread,enroll],cwd,env))
            if proof.get("status") != "completed" or proof.get("reply", "").strip() != kb:
                setup_failed("recipient_enrollment")
                return
            enrollment_s = round(time.monotonic() - before_enrollment, 3)
        if not o.fresh_recipient:
            run([t3,"thread","send","--wait",o.t3_thread,prepare],cwd,env)
        for block,arm,key,answer,mid in cases:
            binary = previous if arm=="previous" else current
            row = {"block":block,"arm":arm,"key":key,"id":mid,
                   "expected_sha256":hashlib.sha256(answer.encode()).hexdigest(),"origin_turns":0,"usage":[],
                   "exact":False}
            if o.enroll_recipient:
                row.update(readiness_verified=True, enrollment_s=enrollment_s)
            with ExitStack() as stack:
                if arm!="native":
                    for profile in (a,b):
                        sock=profile/"peer.sock"
                        if sock.exists(): sock.unlink()
                        cmd=[binary,"--home",profile,"serve"]
                        if profile==b: cmd.append("--notify-incoming")
                        d=sp.Popen(cmd,cwd=cwd,env=env,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
                        stack.callback(lambda p=d:(p.terminate(),p.wait()))
                        for _ in range(150):
                            if sock.is_socket():break
                            time.sleep(.02)
                        if not sock.is_socket():raise RuntimeError("daemon unavailable")
                cfg={"model_reasoning_effort":"low"}
                if o.model:
                    cfg["model"] = o.model
                if arm=="native":
                    label="control"
                    command=sys.executable
                    args=[str(ROOT/"bench/native_control.py"),"lookup",t3,env["T3CODE_HOME"],o.t3_thread]
                    tools=["native_echo"]
                else:
                    label="handoff"
                    command=str(binary)
                    args=["--home",str(a),"mcp","--thread",o.codex_thread]
                    tools=["handoff_ask","handoff_status"]
                cfg[f"mcp_servers.{label}.command"]=command
                cfg[f"mcp_servers.{label}.args"]=args
                for tool in tools: cfg[f"mcp_servers.{label}.tools.{tool}.approval_mode"]="approve"
                flags=[v for k,val in cfg.items() for v in ("-c",k+"="+json.dumps(val))]
                def turn(prompt):
                    row["origin_turns"]+=1
                    out=run(["codex","exec","resume","--ignore-user-config",*flags,"--json",o.codex_thread,prompt],
                            cwd,env,max(.1,120-(time.monotonic()-start)))
                    events=[json.loads(s) for s in out.splitlines()]
                    row["usage"].extend(e["usage"] for e in events if e.get("usage"))
                    return [e["item"] for e in events if e["type"]=="item.completed"]
                question=f"Return the registered answer for {key}."
                start=time.monotonic()
                trace = None
                if o.arm and arm != "native":
                    trace = stack.enter_context(LookupTrace(a, b, mid, start))
                try:
                    if arm=="native":
                        items=turn(f"Use native_echo exactly once with token {key} to look up the recipient's registered answer. Return only its answer.")
                        expected_tool="native_echo"
                    else:
                        prompt=f'Use handoff_ask with peer dest, id {mid}, and goal "{question}". '
                        prompt+=("Set wait_seconds to 45. Return only the exact peer answer from the tool result."
                                 if arm=="same_turn" else "End this turn once queued.")
                        items=turn(prompt)
                        if not any(i.get("tool")=="handoff_ask" and i.get("status")=="completed" for i in items):
                            raise RuntimeError("ask did not complete")
                        expected_tool="handoff_ask"
                        if arm=="previous":
                            while not cli(binary,a,"status",mid)["result_at_origin_connector"]:
                                if time.monotonic()-start>=120:raise TimeoutError("reply deadline")
                                time.sleep(.1)
                            items=turn(f"Use handoff_status for {mid}. Return only the exact peer answer.")
                            expected_tool="handoff_status"
                    elapsed=time.monotonic()-start
                    transcript_ok=any(i.get("tool")==expected_tool and i.get("status")=="completed"
                                      and answer in json.dumps(i.get("result")) for i in items)
                    visible=any(i["type"]=="agent_message" and i["text"].strip()==answer for i in items)
                    history=json.loads(run([t3,"thread","show","--messages","10","--json",o.t3_thread],cwd,env))
                    dest_ok=any((m.get("text","").strip()==question if arm=="native" else mid in m.get("text","")) and m["role"]=="user"
                                for m in history["messages"])
                    if arm=="native":
                        dest_ok &= any(m["role"]=="assistant" and m["text"].strip()==answer for m in history["messages"])
                    else:
                        result=cli(binary,a,"status",mid)["result_at_origin_connector"]
                        dest_ok &= bool(result and result["answer"]==answer)
                    row.update(seconds=round(elapsed,3),tool_result_correct=transcript_ok,
                               origin_output_correct=visible,destination_confirmed=dest_ok,
                               exact=bool(visible and transcript_ok and dest_ok and elapsed<=120))
                except Exception as e:
                    row.update(seconds=round(time.monotonic()-start,3),error=type(e).__name__+": "+str(e)[:160])
            if trace:
                row["trace_s"] = trace.observed
                row["trace_error"] = trace.error
                if o.arm:
                    row["exact"] = row["exact"] and not trace.error and "recipient_opened" in trace.observed
            report["rows"].append(row)
            persist()
            print(block,arm,row["exact"],row["seconds"],flush=True)


if __name__=="__main__": main()
