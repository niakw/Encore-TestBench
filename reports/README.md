# Qualification reports

Permanent source-bound CI receipts live here, one Markdown report and matching JSON receipt per run and attempt.

- [Host component reports](host/)
- [Guest execution reports](guest/)
- [Initial verified historical results](initial-runs.md)

Each record identifies the exact engine/vendor pair when available, testbench commit, status, evidence level, individual cases and originating Actions run. Detailed logs remain in Actions artifacts. A failed or blocked test is retained; no implicit upgrade from a host test to PS5 hardware or full guest rendering is allowed. Report directories are append-only by run/attempt, not overwritten with a misleading latest success.

- [PS5 RADV qualification reports](radv/README.md)

- [Detailed failure review](failure-review-2026-12-01.md)

- [Read-only execution audit and NS1/NS2 game corpus](execution-audit-2026-12-02.md)
