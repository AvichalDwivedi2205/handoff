"""Exercise native event interpretation at the worker boundary."""

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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

    def test_launcher_keeps_the_enrolled_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            target = project / "receipt.txt"
            target.write_text("test receipt")
            tool = project / "check-cli"
            tool.write_text(
                "#!/usr/bin/env python3\nimport os,sys\n"
                "assert os.environ['PWD'] == os.getcwd() == sys.argv[sys.argv.index('--dir') + 1]\n"
                "assert sys.stdin.read().endswith('Review this file.')\n"
                + "print("
                + repr("\n".join(json.dumps(e) for e in trace(read(str(target)))))
                + ")\n"
            )
            tool.chmod(0o700)
            with patch.dict(
                os.environ, {"PWD": "/unrelated", "OPENCODE_CONFIG_CONTENT": "{}"}
            ):
                env = reader.reader_environment(project, {target})
                actual = reader.review(
                    str(tool), None, project, {target}, "Review this file.", 10, env
                )
            self.assertEqual(actual, (None, "Answer"))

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
