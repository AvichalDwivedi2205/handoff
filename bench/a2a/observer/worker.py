"""Hold each initial question until the observer proves its stream is connected."""

import re
import sys
import time
from contextlib import closing
from pathlib import Path

import application
import clarification_worker


def main(root):
    with closing(application.open_db(root)) as db:

        def perform(_, item):
            msg = item["message"]
            goal = msg["goal"]
            link = msg.get("continuation")
            if not link:
                assert re.fullmatch("record-[a-f0-9]{16}", goal)
                gate = root / goal
                end = time.monotonic() + 50
                while not gate.exists():
                    if time.monotonic() > end:
                        raise TimeoutError("no active reader")
                    time.sleep(0.025)
            return application.action(
                db, link["task"] if link else item["request_id"], goal, bool(link)
            )

        clarification_worker.answer = perform
        clarification_worker.main(root, "run")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
