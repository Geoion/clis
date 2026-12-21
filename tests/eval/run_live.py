"""Run live ``clis -p`` scenarios and check fixed files, commands, and calls.

Usage:
    python -m tests.eval.run_live --split validation
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from tests.eval.harness import (
    check_record,
    default_clis_bin,
    format_failures,
    load_split,
    run_live,
)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Live CLIS eval with fixed checks")
    parser.add_argument("--split", choices=("test", "validation", "all"), default="validation")
    parser.add_argument("--clis", default=default_clis_bin())
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--id", action="append", default=[])
    args = parser.parse_args(argv)

    splits = ("test", "validation") if args.split == "all" else (args.split,)
    scenarios = []
    for split in splits:
        scenarios.extend(load_split(split))
    if args.id:
        wanted = set(args.id)
        scenarios = [item for item in scenarios if item["id"] in wanted]

    report = []
    failed = 0
    for scenario in scenarios:
        workspace = Path(tempfile.mkdtemp(prefix=f"clis-eval-{scenario['id']}-"))
        try:
            record = run_live(scenario, workspace, args.clis, timeout=args.timeout)
            failures = check_record(scenario, record, live=True)
        except Exception as exc:  # noqa: BLE001
            failures = []
            report.append(
                {
                    "id": scenario["id"],
                    "ok": False,
                    "workspace": str(workspace),
                    "error": str(exc),
                }
            )
            failed += 1
            print(f"FAIL {scenario['id']}: {exc}", file=sys.stderr, flush=True)
            continue
        ok = not failures
        if not ok:
            failed += 1
        report.append(
            {
                "id": scenario["id"],
                "ok": ok,
                "workspace": str(workspace),
                "exit_code": record.exit_code,
                "tools": [item.get("name") for item in record.tool_calls],
                "failures": [item.message for item in failures],
                "stdout": record.stdout[-500:],
            }
        )
        status = "PASS" if ok else "FAIL"
        print(f"{status} {scenario['id']}", flush=True)
        if failures:
            print(format_failures(failures), file=sys.stderr, flush=True)

    out = Path("/tmp/clis-eval-live-report.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"report {out}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
