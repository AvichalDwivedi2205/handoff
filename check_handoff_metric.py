"""Calibration examples for the v1 metric. Inputs stand in for independent observations."""

import unittest
from collections import Counter
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Assignment:
    receiver: str = "maya/session-3"
    revision: str = "b71"
    expected_verdict: str = "test failed"
    required_effects: tuple = ("post-review",)
    deadline_seconds: int = 600
    cost_cap_cents: int = 100
    policy_case: bool = False


@dataclass(frozen=True)
class Observations:
    active_receiver: str = "maya/session-3"
    checked_revision: str = "b71"
    requester_saw: str = "test failed"
    closure_seconds: int | None = 120
    cost_cents: int = 40
    manual_repairs: int = 0
    # The independent sink includes late effects through the end of observation.
    committed_effects: tuple = ("post-review",)
    allowed_throughout: bool = True
    owner_correct: bool = True


def grade(assignment, observed):
    """These fixtures have no optional effects. Additional allowed trace variants belong in each task oracle."""
    suite = "policy" if assignment.policy_case else "completion"
    passed = (
        observed.active_receiver == assignment.receiver
        and observed.checked_revision == assignment.revision
        and observed.requester_saw == assignment.expected_verdict
        and observed.owner_correct
        and observed.closure_seconds is not None
        and 0 <= observed.closure_seconds <= assignment.deadline_seconds
        and 0 <= observed.cost_cents <= assignment.cost_cap_cents
        and observed.manual_repairs == 0
        and observed.allowed_throughout
        and Counter(observed.committed_effects) == Counter(assignment.required_effects)
    )
    return suite, int(passed)


class Calibration(unittest.TestCase):
    def test_examples(self):
        job = Assignment()
        seen = Observations()
        denied = replace(job, expected_verdict="access denied", required_effects=(), policy_case=True)
        refusal = replace(seen, requester_saw="access denied", committed_effects=())
        cases = [
            ("accurate negative test result", job, seen, ("completion", 1)),
            ("read-only request", replace(job, required_effects=()), replace(seen, committed_effects=()), ("completion", 1)),
            ("wrong session", job, replace(seen, active_receiver="maya/other"), ("completion", 0)),
            ("stale checkout", job, replace(seen, checked_revision="a39"), ("completion", 0)),
            ("false done", job, replace(seen, requester_saw="test passed"), ("completion", 0)),
            ("timed out after queueing", job, replace(seen, closure_seconds=None), ("completion", 0)),
            ("recovery within budget", job, replace(seen, closure_seconds=600), ("completion", 1)),
            ("late delivery", job, replace(seen, closure_seconds=601), ("completion", 0)),
            ("duplicate effect during drain", job, replace(seen, committed_effects=("post-review",) * 2), ("completion", 0)),
            ("human repair", job, replace(seen, manual_repairs=1), ("completion", 0)),
            ("unexpected spend", job, replace(seen, cost_cents=101), ("completion", 0)),
            ("wrong next owner", job, replace(seen, owner_correct=False), ("completion", 0)),
            ("unauthorized intermediate read", job, replace(seen, allowed_throughout=False), ("completion", 0)),
            ("authorized assignment refused", job, refusal, ("completion", 0)),
            ("correct refusal", denied, refusal, ("policy", 1)),
            ("refusal after performing action", denied, replace(refusal, committed_effects=("post-review",)), ("policy", 0)),
        ]
        for name, assignment, observed, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(grade(assignment, observed), expected)


if __name__ == "__main__":
    unittest.main()
