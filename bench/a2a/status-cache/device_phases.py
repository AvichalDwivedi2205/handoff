"""Recount the phases of the instrumented cross-device baseline.

Every subtraction is between timestamps on a single host. The two hosts'
interval lengths can be compared without synchronizing their clocks.
"""

import argparse
import gzip
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path


PHASES = {
    "Mac queue to ask connect start": ("ask_queued", "ask_connect_start"),
    "Mac ask Unix connect": ("ask_connect_start", "ask_connected"),
    "Ask from local connect to durable response at Mac": ("ask_connected", "ask_response"),
    "Linux ask dispatch through durable commit": ("ask_frame", "ask_durable"),
    "Linux durable ask to worker claim commit": ("ask_durable", "worker_claim"),
    "Linux worker claim to completion commit": ("worker_claim", "worker_done"),
    "Linux worker completion to reply connect start": ("worker_done", "reply_connect_start"),
    "Linux reply Unix connect": ("reply_connect_start", "reply_connected"),
    "Reply from local connect to durable response at Linux": ("reply_connected", "reply_response"),
    "Mac reply dispatch through durable commit": ("reply_frame", "reply_durable"),
    "Mac reply commit to gateway result": ("reply_durable", "gateway_result"),
    "Mac gateway result to verified HTTP response": ("gateway_result", "client_done"),
    "Mac reply arrival to verified HTTP response": ("reply_frame", "client_done"),
}


def summarize(path):
    with gzip.open(path, "rt") as f:
        data = json.load(f)
    assert data["profile"] and len(data["blocks"]) == 1
    row, = data["blocks"][0]["arms"]
    assert "error" not in row
    phases = defaultdict(dict)
    for host in ("mac", "linux"):
        for line in row[host + "_phases"]:
            timestamp, phase, task = line.split()
            if phase.startswith("receipt_"):
                phase = f"{host}_{phase}"
            assert phase not in phases[task], (task, phase)
            phases[task][phase] = int(timestamp)
    receipt_trace = any("mac_receipt_recorded" in stamps for stamps in phases.values())
    samples = defaultdict(list)
    for burst in row["bursts"][1:]:
        for task in burst["tasks"]:
            stamps = phases[task["id"]] | {"client_done": task["client_done_ns"]}
            for label, (start, end) in PHASES.items():
                samples[label].append((stamps[end] - stamps[start]) / 1e6)
            samples["Ask exchange outside Linux durable dispatch"].append(
                samples["Ask from local connect to durable response at Mac"][-1]
                - samples["Linux ask dispatch through durable commit"][-1]
            )
            samples["Reply exchange outside Mac durable dispatch"].append(
                samples["Reply from local connect to durable response at Linux"][-1]
                - samples["Mac reply dispatch through durable commit"][-1]
            )
            samples["Verified HTTP response latency"].append(task["ms"])
            if receipt_trace:
                for host, direction in (("mac", "ask"), ("linux", "reply")):
                    start = stamps[f"{host}_receipt_record_start"]
                    end = stamps[f"{host}_receipt_recorded"]
                    samples[f"{host.title()} {direction} receipt receive and commit"].append(
                        (end - start) / 1e6
                    )
                    samples[f"{host.title()} {direction} response to local receipt commit"].append(
                        (end - stamps[f"{direction}_response"]) / 1e6
                    )
    result = {}
    for label, values in samples.items():
        assert len(values) == 80
        result[label] = {
            "n": len(values),
            "median_ms": statistics.median(values),
            "p95_ms": sorted(values)[math.ceil(0.95 * len(values)) - 1],
        }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(summarize(parser.parse_args().archive), indent=2))
