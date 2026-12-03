"""Re-run the three public CI tests and grade both caller-visible output channels."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import receiver

ORDER = (
    (0, ("plain", "schema")),
    (1, ("schema", "plain")),
    (1, ("plain", "schema")),
    (2, ("schema", "plain")),
)


def parse(text):
    text = text.strip()
    fence = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", text, flags=re.DOTALL)
    try:
        return json.loads(fence.group(1) if fence else text)
    except ValueError:
        return None


def machine(value, oracle):
    mapping = value if isinstance(value, dict) else {}
    matches = {
        k: type(mapping.get(k)) is type(v) and mapping.get(k) == v
        for k, v in oracle.items()
    }
    return {
        "exact_keys": mapping.keys() == oracle.keys(),
        "field_matches": matches,
        "complete": mapping.keys() == oracle.keys() and all(matches.values()),
    }


def semantic(text, structured, oracle):
    surface = text
    if isinstance(structured, dict):
        surface += "\n" + json.dumps(structured)
    checks = {}
    for k in ("revision", "test_name", "receipt"):
        suffix = r"(?!\w|\.[A-Za-z0-9_])" if k == "test_name" else r"(?!\w)"
        prefix = r"(?<![\w.])" if k == "test_name" else r"(?<!\w)"
        checks[k] = bool(re.search(prefix + re.escape(oracle[k]) + suffix, surface))
    verdicts = re.findall(
        r"\b(pass(?:ed)?|fail(?:ed)?)\b", surface, flags=re.IGNORECASE
    )
    checks["status"] = {v[:4].upper() for v in verdicts} == {oracle["status"]}
    codes = re.findall(
        r"""\bexit[\s_-]*code\b[\s`"'*]*(?:[:=|]|\bis\b|\bwas\b)?[\s`"'*]*([+-]?\d+)(?![\w.]\d)""",
        surface,
        flags=re.IGNORECASE,
    )
    checks["exit_code"] = {int(x) for x in codes} == {oracle["exit_code"]}
    return {"field_matches": checks, "complete": all(checks.values())}


def score(row):
    calls = row.get("calls", [])
    app = [c for c in calls if c["tool"] == "get_check_result"]
    delivered = bool(
        row.get("same_successful_turn")
        and len(app) == 1
        and app[0]["completed"]
        and app[0]["reference"] == "exact"
        and all(
            c["tool"] == "get_check_result"
            or (row["arm"] == "schema" and c["tool"] == "StructuredOutput")
            for c in calls
        )
        and row["destination"] == ["accepted"]
    )
    oracle = row["oracle"]
    text = row.get("result_text") or ""
    typed = row.get("structured_output")
    text_grade = machine(parse(text), oracle)
    programmatic = text_grade if row["arm"] == "plain" else machine(typed, oracle)
    meaning = semantic(text, typed, oracle)
    return {
        "delivery": delivered,
        "programmatic": programmatic,
        "semantic": meaning,
        "text_as_json": text_grade,
        "full_machine": delivered and programmatic["complete"],
        "full_semantic": delivered and meaning["complete"],
    }


def controls():
    oracle = {
        "status": "FAIL",
        "exit_code": 1,
        "test_name": "pkg.Test.test_a",
        "revision": "a" * 64,
        "receipt": "b" * 32,
    }
    text = f"**Failed**. Exit code was 1. {oracle['revision']} {oracle['test_name']}. {oracle['receipt']}"
    assert semantic(text, None, oracle)["complete"]
    assert not semantic(text + " (PASS)", None, oracle)["complete"]
    assert not semantic(text + " exit_code: 0", None, oracle)["complete"]
    assert not semantic(
        text.replace("pkg.Test.test_a", "pkg.Test.test_ab"), None, oracle
    )["complete"]
    assert not machine(parse(text), oracle)["complete"]
    assert machine(parse("```json\n" + json.dumps(oracle) + "\n```"), oracle)[
        "complete"
    ]
    assert not machine({**oracle, "exit_code": True}, oracle)["complete"]


def main(path):
    controls()
    data = json.loads(path.read_text())
    facts = receiver.facts(
        {
            k: (HERE.parent / "fixtures" / (k + ".py")).read_text()
            for k in receiver.BLOCKS
        }
    )
    assert (
        data["schema_sha256"]
        == hashlib.sha256((HERE / "schema.json").read_bytes()).hexdigest()
    )
    assert data["receiver"]["system"] == "Linux"
    rows = data["assignments"]
    assert len(rows) == 8
    assert [(r["pair"], r["arm"]) for r in rows] == [
        (i, arm) for i, (_, arms) in enumerate(ORDER, 1) for arm in arms
    ]
    assert len({r["oracle"]["receipt"] for r in rows}) == 8
    assert len({r["reference"] for r in rows}) == 8
    assert data["calibration"]["correct_five_fields"] and data["calibration"][
        "destination"
    ] == ["accepted"]
    for row in rows:
        assert {k: v for k, v in row["oracle"].items() if k != "receipt"} == facts[
            ORDER[row["pair"] - 1][0]
        ]
        assert re.fullmatch("[0-9a-f]{32}", row["oracle"]["receipt"])
        assert row["grade"] == score(row)
    # Exploratory after inspecting the two failures. This result is separate
    # from both registered endpoints and cannot validate prose outside a fence.
    extracted = []
    for row in rows:
        if row["arm"] == "plain":
            blocks = re.findall(
                r"(?ms)^```json[ \t]*\n(.*?)^```[ \t]*$", row.get("result_text", "")
            )
            accepted = (
                len(blocks) == 1
                and machine(parse(blocks[0]), row["oracle"])["complete"]
            )
            extracted.append(bool(accepted and row["grade"]["delivery"]))
    print(
        "exploratory one fenced JSON block, plain", sum(extracted), "/", len(extracted)
    )
    for arm in ("plain", "schema"):
        selected = [r for r in rows if r["arm"] == arm]
        print(
            arm,
            {
                k: sum(r["grade"][k] for r in selected)
                for k in ("delivery", "full_machine", "full_semantic")
            },
        )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("path", type=Path, nargs="?", default=HERE / "results.json")
    main(cli.parse_args().path)
