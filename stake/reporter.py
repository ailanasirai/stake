"""Report writer for Stake."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from stake.runner import MutantResult, VALID_STATUSES


def write_report(
    results:      list[MutantResult],
    target_path:  Path | str,
    project_root: Path | str,
    output_path:  Path | str,
) -> None:
    target_path  = Path(target_path).resolve()
    project_root = Path(project_root).resolve()
    output_path  = Path(output_path)
    ids = [r.record.mutant_id for r in results]
    if len(ids) != len(set(ids)):
        raise ValueError("mutant identifiers must be unique")
    if any(r.status not in VALID_STATUSES for r in results):
        raise ValueError("unknown mutant status")

    total           = len(results)
    killed          = sum(1 for r in results if r.status == "killed_by_existing")
    killed_by_stake = sum(1 for r in results if r.status == "killed_by_stake")
    score_before    = round(killed / total, 2)                     if total else 0.0
    score_after     = round((killed + killed_by_stake) / total, 2) if total else 0.0
    target_rel      = target_path.relative_to(project_root).as_posix()
    if output_path.resolve() == target_path:
        raise ValueError("report output must not overwrite the target source")

    report = {
        "target":       target_rel,
        "score_before": score_before,
        "score_after":  score_after,
        "mutants": [
            {
                "id":                  r.record.mutant_id,
                "function":            r.record.function_name,
                "line":                r.record.line_number,
                "operator":            r.record.operator,
                "original":            r.record.original,
                "mutated":             r.record.mutated,
                "status":              r.status,
                "new_test":            r.new_test,
                "rejected_candidates": r.rejected_candidates,
            }
            for r in results
        ],
    }
    payload = json.dumps(report, indent=2, allow_nan=False)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=output_path.parent,
            prefix=f".{output_path.name}.", suffix=".tmp", delete=False,
        ) as stream:
            tmp = Path(stream.name)
            stream.write(payload)
        os.replace(tmp, output_path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
