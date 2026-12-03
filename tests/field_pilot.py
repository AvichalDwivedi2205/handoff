"""Check dropout denominators, repeat-use criteria and incomplete effort records."""

import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / "bench" / "field_pilot.py"


class PilotTest(unittest.TestCase):
    def test_measurement_and_adoption_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            sheet = Path(tmp) / "pilot.csv"
            subprocess.run([sys.executable, CLI, "init", sheet], check=True)

            def report():
                return json.loads(
                    subprocess.check_output([sys.executable, CLI, "report", sheet])
                )

            self.assertEqual(report()["adoption_gate"]["observed_qualifying_pairs"], 0)
            with sheet.open(newline="") as file:
                rows = list(csv.DictReader(file))

            def save():
                with sheet.open("w", newline="") as file:
                    writer = csv.DictWriter(file, rows[0].keys())
                    writer.writeheader()
                    writer.writerows(rows)

            for row in rows:
                if row["route"] == "handoff":
                    row.update(
                        outcome="verified",
                        author_operated="no",
                        active_operator_minutes="2",
                    )
                    if row["handoff"] == "second":
                        row["different_project"] = "yes"
                        if row["pair"] == "4":
                            row["author_operated"] = "yes"
                    if row["pair"] == "5" and row["handoff"] == "first":
                        row.update(outcome="missed", active_operator_minutes="4")
            save()
            scored = report()
            self.assertEqual(
                scored["adoption_gate"],
                {
                    "observed_qualifying_pairs": 3,
                    "assigned_pairs": 5,
                    "target_pairs": 3,
                    "target_observed": True,
                },
            )
            self.assertEqual(
                scored["handoff"]["active_operator_minutes"][
                    "per_verified_including_all_attempts"
                ],
                22 / 9,
            )
            self.assertIsNone(scored["handoff"]["repairs"]["sum_of_recorded_values"])
            self.assertEqual(scored["current"]["assignments_by_outcome"]["pending"], 10)
            rows.pop()
            save()
            bad = subprocess.run(
                [sys.executable, CLI, "report", sheet], check=False, capture_output=True
            )
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn(b"Keep all 20", bad.stderr)


if __name__ == "__main__":
    unittest.main()
