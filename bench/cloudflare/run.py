"""Run the four registered cases against a localhost-only Wrangler project."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import signal
import socket
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import uuid


def require(value, message):
    if not value:
        raise AssertionError(message)


class Case:
    def __init__(self, url):
        self.url = url
        self.name = uuid.uuid4().hex
        self.events = []

    def call(self, op, arg=None):
        body = json.dumps(dict(name=self.name, op=op, arg=arg)).encode()
        request = Request(self.url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=35) as response:
                data = json.load(response)
        except HTTPError as exc:
            raise RuntimeError(exc.read().decode()[:1200]) from exc
        self.events.append(dict(operation=op, result=data))
        return data

    def park(self, question, choice):
        data = self.call("park", dict(question=question, choice=choice))
        require(len(data) == 1, "expected one pending approval")
        approval = data[0]
        descriptor = approval["descriptor"]
        require(approval["source"] == "action" and descriptor["kind"] == "durable-pause"
                and descriptor["action"] == "record" and descriptor["input"] == dict(question=question, choice=choice)
                and approval["executionId"] and descriptor["toolCallId"], "incorrect parked action")
        return approval["executionId"]

    def measure(self, title):
        initial = self.call("init", title == "guarded")
        require(not initial["body"] and not initial["rows"], "initial database must be empty")
        first = self.park("q1", "amber")
        before = self.call("state")
        require(before == initial, "parking an action changed the sink")
        if title == "reject":
            outcome = self.call("reject", first)
            require(outcome["status"] == "rejected" and outcome["executionId"] == first, "wrong rejection")
            require(self.call("state") == initial and self.call("pending") == [], "rejection changed sink or left approval")
            return

        replay = title == "settled_replay"
        if not replay:
            advanced = self.call("advance")
            require(advanced["control"]["question"] == "q2" and advanced["control"]["prompt"] == initial["control"]["prompt"]
                    and not advanced["rows"] and not advanced["body"], "question change corrupted state")
        outcome = self.call("approve", first)
        middle = self.call("state")
        require(self.call("pending") == [], "approved action remained pending")
        require(middle["body"] == [{"question": "q1", "choice": "amber"}], "wrong first action input or count")
        if title == "guarded":
            require(outcome == {"outcome": "stale"} and not middle["rows"], "stale approval changed the guarded selection")
        else:
            require(len(middle["rows"]) == 1 and outcome == middle["rows"][0] and outcome["choice"] == "amber"
                    and outcome["question"] == "q1" and outcome["receipt"], "wrong first selection or receipt")

        question, choice = ("q1", "amber") if replay else ("q2", "teal")
        second = self.park(question, choice)
        require(first != second, "exact replay must use a distinct parked action ID")
        second_outcome = self.call("approve", second)
        final = self.call("state")
        require(not self.call("pending"), "second approval remained pending")
        require(len(final["rows"]) == 1 and second_outcome == final["rows"][0] and second_outcome["receipt"],
                "incorrect final selection count or receipt")
        if replay:
            require(final == middle and second_outcome == outcome, "settled replay called the body or returned a new receipt")
        elif title == "guarded":
            require(second_outcome["choice"] == "teal" and second_outcome["question"] == "q2"
                    and final["body"] == middle["body"] + [{"question": question, "choice": choice}],
                    "fresh approval failed after stale rejection")
        else:
            require(second_outcome == outcome and final["body"] == middle["body"] + [{"question": question, "choice": choice}],
                    "unconditional insert-once control changed its original selection")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True, help="copy of this directory with npm ci installed")
    parser.add_argument("--output", type=Path, required=True, help="new result path")
    args = parser.parse_args()
    project = args.project.resolve()
    lock = json.loads((project / "package-lock.json").read_bytes())
    metadata = {}
    for package in ("@cloudflare/think", "agents", "ai", "wrangler", "miniflare", "workerd"):
        row = lock["packages"]["node_modules/" + package]
        installed = json.loads((project / "node_modules" / package / "package.json").read_bytes())
        require(installed["version"] == row["version"], "installed dependency differs from lock: " + package)
        metadata[package] = dict(version=installed["version"], integrity=row["integrity"])
    result = {"packages": metadata, "platform": platform.system() + " " + platform.machine(),
              "node": subprocess.check_output(["node", "--version"], text=True).strip(), "cases": []}
    result["sha256"] = {name: hashlib.sha256((project / name).read_bytes()).hexdigest()
                        for name in ("worker.mjs", "wrangler.jsonc", "plan.md", "package-lock.json")}
    result["sha256"]["run.py"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    published = project / "node_modules/@cloudflare/think/dist/think.js"
    result["sha256"]["installed_think.js"] = hashlib.sha256(published.read_bytes()).hexdigest()
    titles = ["settled_replay", "unconditional", "guarded", "reject"]
    with args.output.open("x") as output, tempfile.TemporaryDirectory() as temp:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        command = [str(project / "node_modules/.bin/wrangler"), "dev", "--local", "--ip", "127.0.0.1",
                   "--port", str(port), "--persist-to", temp + "/state", "--log-level", "warn"]
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLOUDFLARE_", "CF_"))}
        env.update(CI="1", WRANGLER_SEND_METRICS="false", WRANGLER_LOG_PATH=temp + "/wrangler.log")
        with tempfile.TemporaryFile(mode="w+") as log:
            process = subprocess.Popen(command, cwd=project, stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
            try:
                deadline = time.monotonic() + 40
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError("Wrangler exited before health check")
                    try:
                        with urlopen(url, timeout=1) as response:
                            if response.read() == b"local ready":
                                break
                    except (URLError, TimeoutError):
                        pass
                    time.sleep(0.2)
                else:
                    raise RuntimeError("Wrangler readiness timeout")
                for title in titles:
                    case = Case(url)
                    row = {"case": title, "events": case.events}
                    try:
                        case.measure(title)
                        row["observed_as_specified"] = True
                    except Exception as exc:
                        row.update(observed_as_specified=False, error=str(exc))
                    result["cases"].append(row)
            except Exception as exc:
                result["setup_error"] = str(exc)
            finally:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                process.wait(timeout=10)
            if "setup_error" in result or any(not c["observed_as_specified"] for c in result["cases"]):
                log.seek(0)
                print(log.read()[-5000:])
        json.dump(result, output, indent=2)
        output.write("\n")
    passed = sum(c["observed_as_specified"] for c in result["cases"])
    print(f"{passed}/{len(titles)} observations matched. {args.output}")
    for row in result["cases"]:
        if "error" in row:
            print(row["case"], row["error"])
    return int(passed != len(titles))


if __name__ == "__main__":
    raise SystemExit(main())
