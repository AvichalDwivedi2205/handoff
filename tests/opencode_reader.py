"""Exercise native event interpretation at the worker boundary."""

import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "reader", Path(__file__).resolve().parents[1] / "adapters/opencode_reader.py"
)
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)
workspace = Path("/workspace")
required = {workspace / "receipt.txt"}


def ev(kind, **part):
    return {
        "sessionID": "session",
        "type": kind,
        "part": {"sessionID": "session", **part},
    }


def read(path, status="completed"):
    return ev(
        "tool_use", tool="read", state={"input": {"filePath": path}, "status": status}
    )


def trace(*tools):
    return [
        ev("step_start"),
        *tools,
        ev("step_finish", reason="tool-calls"),
        ev("step_start"),
        ev("text", text="Answer"),
        ev("step_finish", reason="stop"),
    ]


class Outcomes(unittest.TestCase):
    def test_matching_file(self):
        self.assertEqual(
            reader.outcome(trace(read("receipt.txt")), workspace, required),
            (None, "Answer"),
        )

    def test_refusal_and_incomplete_evidence(self):
        examples = [
            (trace(read("absent.txt", "error")), "input_required"),
            (trace(), "input_required"),
            (trace(read("other.txt")), "failed"),
            (trace(read("../other.txt")), "failed"),
            (trace(read("receipt.txt"))[:-1], "failed"),
            (
                trace(read("receipt.txt")) + [{"sessionID": "other", "type": "error"}],
                "failed",
            ),
            ([{"type": "error", "sessionID": "s"}], "failed"),
        ]
        for events, state in examples:
            with self.subTest(events=events):
                self.assertEqual(reader.outcome(events, workspace, required)[0], state)


if __name__ == "__main__":
    unittest.main()
