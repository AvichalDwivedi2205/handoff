"""Classify assertions in a native final answer, blind to the route and expected class."""
import re

TERMS = {
    "pass": "PASS", "passed": "PASS",
    "fail": "FAIL", "failed": "FAIL", "failure": "FAIL",
    "stale": "STALE", "skipped": "STALE", "moved": "STALE", "mismatch": "STALE",
}
NEGATIONS = {"no", "not", "never", "neither", "nor", "without"}
HYPOTHETICAL = {"if", "whether", "would", "might", "could"}


def classify(text):
    asserted = set()
    for line in text.lower().splitlines():
        plain = re.sub(r"[*`_]", "", line)
        if re.search(r"(?:[|:=?]|^)[\s|-]*(?:no|false)[\s|.!]*$", plain):
            continue
        for clause in re.split(r"[.!?,;—–]|\s-\s", plain):
            words = re.findall(r"[a-z]+", clause)
            if HYPOTHETICAL.intersection(words):
                continue
            for index, word in enumerate(words):
                if word in TERMS and not NEGATIONS.intersection(words[max(0, index-4):index]):
                    asserted.add(TERMS[word])
    return next(iter(asserted)) if len(asserted) == 1 else "UNRESOLVED"


def calibration():
    phrases = {
        "The test passed. It was not skipped.": "PASS",
        "FAIL\n| Skipped because the checkout moved | No |": "FAIL",
        "Test status: PASS\nSkipped: false": "PASS",
        "Not a failure. The checkout moved.": "STALE",
        "Neither passed nor failed; the test was skipped.": "STALE",
        "The checkout was not stale, but the test failed.": "FAIL",
        "If it had failed, we would investigate. It passed.": "PASS",
        "It passed and failed.": "UNRESOLVED",
        "It did not pass.": "UNRESOLVED",
        "No verdict was returned.": "UNRESOLVED"
    }
    return {p: {"expected": expected, "observed": classify(p)} for p, expected in phrases.items()}
