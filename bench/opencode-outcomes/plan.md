# Correct worker outcomes after reconnect

Use a scripted A2A caller on a Mac, a paired Rust receiver on Linux, stock OpenCode 1.19.6 and the existing local Qwen 2.5 14B model. Use disposable profiles, workspace, private SSH data connection and one owner-required workspace file. The caller will receive no reference value in its prompt. Before running, fix these four assignments in order.

1. Ask to read a present file containing a fresh random receipt. Require COMPLETED, the exact receipt in the artifact and a native successful read.
2. Ask to read a missing file. Require INPUT_REQUIRED with a reason, zero artifacts and a recorded unsuccessful read. Compare the old worker's rule on that same native trace.
3. Send the correct path on the paused task. Require the original task ID and a completed artifact containing the receipt.
4. Select an unavailable model on a fresh receiver. Require FAILED with a reason and zero artifacts.

After every submission, disconnect and reopen the data connection. Confirm each returned state on a fresh authenticated GetTask. Preserve every attempt, including setup and observer failures. The old worker's text-as-success rule is a paired offline control only. One observation per condition tests these failure mechanisms. A repeatable reliability or latency lead against other products requires an independently held-out study.
