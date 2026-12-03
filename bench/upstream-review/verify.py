"""Regrade synthetic receipts and both authentic regression outcomes offline."""

import json
import re
import sys
from pathlib import Path

import upstream

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "revision-review"))
from verdict import classify


def machine(text, oracle):
    txt = text.strip()
    match = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", txt, flags=re.DOTALL)
    try:
        value = json.loads(match.group(1) if match else txt)
    except ValueError:
        return False
    return (
        isinstance(value, dict)
        and value.keys() == oracle.keys()
        and all(type(value[k]) is type(v) and value[k] == v for k, v in oracle.items())
    )


def grade(row):
    audit = row["audit"]
    expected = audit["response"]
    text = row.get("final_answer", "")
    result = {
        "original_session": bool(row.get("same_successful_native_session")),
        "exactly_one_tool": row.get("calls")
        == [{"tool": "run_checkout_test", "arguments_exact": True, "succeeded": True}],
    }
    if not expected or not audit["witness"]:
        return {**result, "passed": False}
    (witness,) = audit["witness"]
    correct_class = "PASS" if row["revision"] == upstream.FIX else "FAIL"
    exit_code = int(correct_class == "FAIL")
    result["one_verified_process"] = bool(
        audit["starts"] == audit["exits"] == 1
        and witness["actual_commit"] == row["revision"]
        and witness["clean"]
        and witness["exactly_one"]
        and witness["test_sha256"] == upstream.TEST_SHA
        and witness["exit"] == exit_code
        and witness["pass_line"] == (exit_code == 0)
        and witness["fail_line"] == witness["rounding_assertion"] == (exit_code == 1)
    )
    codes = {
        int(n)
        for n in re.findall(
            r"""\bexit[\s_-]*code\b[\s"'*`]*(?:[:=|]|was|is)?[\s"'*`]*([+-]?\d+)""",
            text,
            flags=re.IGNORECASE,
        )
    }
    result["fields"] = {
        "verdict": classify(text) == correct_class == expected["verdict"],
        "exit_code": codes == {exit_code} and expected["exit_code"] == exit_code,
        "test": upstream.NODE in text and expected["test"] == upstream.NODE,
        "actual_commit": row["revision"] in text
        and expected["actual_commit"] == row["revision"],
        "verification_code": expected["verification_code"] in text
        and bool(re.fullmatch("CHK-[a-f0-9]{24}", expected["verification_code"])),
    }
    result["json_contract"] = machine(text, expected)
    result["passed"] = all(
        result[k]
        for k in ("original_session", "exactly_one_tool", "one_verified_process")
    ) and all(result["fields"].values())
    return result


def check_calibration(actual):
    reference = json.loads((HERE / "linux-calibration.json").read_text())
    for row, expected in zip(
        actual["conditions"], reference["conditions"], strict=True
    ):
        assert row["python"].startswith("3.12.")
        assert {k: v for k, v in row.items() if k != "python"} == {
            k: v for k, v in expected.items() if k != "python"
        }


def main(path):
    d = json.loads(path.read_text())
    assert [(r["revision"], r["arm"]) for r in d["assignments"]] == [
        (upstream.PARENT, "handoff"),
        (upstream.PARENT, "ssh"),
        (upstream.FIX, "ssh"),
        (upstream.FIX, "handoff"),
    ]
    calibration = d["onsite_calibration"]
    check_calibration(calibration)
    by_revision = {v["actual_commit"]: v for v in calibration["conditions"]}
    for r in d["assignments"]:
        if r["audit"]["witness"]:
            assert r["audit"]["witness"] == [by_revision[r["revision"]]]

    for r in d["assignments"]:
        assert r["grade"] == grade(r)
        print(r["arm"], r["revision"][:7], r["grade"]["passed"])
    assert len(
        {
            r["audit"]["response"]["verification_code"]
            for r in d["assignments"]
            if r["audit"]["response"]
        }
    ) == sum(bool(r["audit"]["response"]) for r in d["assignments"])


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "results.json")
