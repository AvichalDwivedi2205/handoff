"""Ablate response collection with a missing reverse socket and two restart schedules."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import random
import secrets
import sqlite3
import subprocess as sp
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]


def cohort(binary, variant, fault, cases, deadline):
    with tempfile.TemporaryDirectory(dir="/tmp",prefix="route-") as d, ExitStack() as stack:
        root=Path(d)
        a,b=root/"origin",root/"dest"
        def cli(profile,*args):
            return json.loads(sp.check_output([binary,"--home",profile,*args],text=True,timeout=10))
        def start(profile,collect=False):
            cmd=[binary,"--home",profile,"serve"]
            if collect: cmd += ["--collect-from","dest"]
            sock=profile/"peer.sock"
            if sock.exists(): sock.unlink()
            proc=sp.Popen(cmd,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
            def stop():
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=3)
            stack.callback(stop)
            for _ in range(200):
                if sock.is_socket():break
                if proc.poll() is not None:raise RuntimeError("daemon failed")
                time.sleep(.01)
            return stop
        ka=cli(a,"init","--host","manual","--thread","a","--project",root)["public_key"]
        kb=cli(b,"init","--host","manual","--thread","b","--project",root)["public_key"]
        forward=root/"forward.sock"
        forward.symlink_to(b/"peer.sock")
        cli(a,"pair","--name","dest","--key",kb,"--via","socket:"+str(forward))
        reverse=a/"peer.sock" if fault=="healthy" else root/"unreachable.sock"
        cli(b,"pair","--name","origin","--key",ka,"--via","socket:"+str(reverse))
        stop_b=start(b)
        stop_a=start(a,variant=="collect")
        # Read-only evaluator. Delivery and reply generation use production entry points.
        ca=sqlite3.connect(f"file:{a}/state.db?mode=ro",uri=True)
        cb=sqlite3.connect(f"file:{b}/state.db?mode=ro",uri=True)
        stack.callback(ca.close)
        stack.callback(cb.close)
        replies={}
        for mid,token in cases.items():
            cli(a,"ask","dest","Return the local decision","--id",mid)
            assert cli(b,"read","origin",mid)["message"]["kind"]=="ask"
        # Hold the forward route while answers commit so every arm starts recovery at the same boundary.
        if fault!="healthy": forward.unlink()
        for mid,token in cases.items():
            rid=cli(b,"reply","origin",mid,token)["id"]
            replies[mid]=rid
        if fault=="destination_restart":
            stop_b()
            start(b)
        if fault=="origin_restart":
            stop_a()
            start(a,variant=="collect")
        start_time=time.monotonic()
        if fault!="healthy": forward.symlink_to(b/"peer.sock")
        observed={}
        while time.monotonic()-start_time <= deadline:
            for mid,answer,rid in ca.execute("""SELECT t.request,json_extract(i.body,'$.answer'),i.id
                    FROM returns t JOIN incoming i ON t.peer=i.peer AND t.reply=i.id"""):
                if mid in cases and mid not in observed and answer==cases[mid] and rid==replies[mid]:
                    observed[mid]=round(time.monotonic()-start_time,4)
            confirmed={row[0] for row in cb.execute("SELECT id FROM outgoing WHERE state='received'")}
            if len(observed)==len(cases) and set(replies.values())<=confirmed:break
            time.sleep(.025)
        n_total=ca.execute("SELECT count(*) FROM incoming").fetchone()[0]
        return {"variant":variant,"fault":fault,"offered":len(cases),"exact":len(observed),
                "peer_receipts":len(set(replies.values()) & confirmed),"unexpected_or_duplicate_rows":n_total-len(observed),
                "seconds_from_recovery":observed}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--previous",required=True,type=Path)
    p.add_argument("--candidate",type=Path,default=ROOT/"target/release/handoff")
    p.add_argument("--output",type=Path,required=True)
    opts=p.parse_args()
    rng=random.Random(9251)
    variants=["previous","no_collection","collect"]
    result={"environment":"local Unix sockets, separate SQLite profiles","deadline_after_restoration_s":8,
            "candidate_sha256":hashlib.sha256(opts.candidate.read_bytes()).hexdigest(),
            "previous_sha256":hashlib.sha256(opts.previous.read_bytes()).hexdigest(),"cohorts":[]}
    for fault in ("healthy","absent_reverse","destination_restart","origin_restart"):
        cases={str(uuid.uuid4()):secrets.token_hex(16) for _ in range(20)}
        rng.shuffle(variants)
        for v in variants:
            row=cohort(opts.previous if v=="previous" else opts.candidate,v,fault,cases,8)
            result["cohorts"].append(row)
            opts.output.write_text(json.dumps(result,indent=2)+"\n")
            print(v,fault,row["exact"],row["peer_receipts"],flush=True)


if __name__=="__main__":main()
