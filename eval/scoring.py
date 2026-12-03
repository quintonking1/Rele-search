"""Deterministic scoring of an agent's cited block against the label file (docs/eval_plan.md, "Scoring").

No model is involved. Expected statuses are computed from complaint fix histories at as_of.
"""

import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATUSES = ("current", "partial", "outdated")


def is_near_miss(cid: str) -> bool:
    """C101 to C115: dated before a same-area release that does not fix them (eval/labels/DRAFT_SUMMARY.md)."""
    return int(cid[1:]) >= 101


def load_labels() -> dict[str, dict]:
    labels = json.loads((ROOT / "eval/labels/complaint_labels.json").read_text())
    return {l["complaint_id"]: l for l in labels}


def load_complaint_dates() -> dict[str, str]:
    data = json.loads((ROOT / "data/tessera_complaints.json").read_text())
    return {c["complaint_id"]: c["date"] for c in data["complaints"]}


def status_at(label: dict, as_of: str) -> str:
    """Latest fix on or before as_of decides: full -> outdated, partial -> partial, none -> current."""
    fixes = [h for h in label["history"] if h["date"] <= as_of]
    if not fixes:
        return "current"
    latest = max(fixes, key=lambda h: h["date"])
    return "outdated" if latest["resolution"] == "full" else "partial"


def relevant_complaints(group: str, as_of: str, labels: dict, dates: dict) -> dict[str, str]:
    """Every complaint in the group dated on or before as_of, mapped to its expected status."""
    return {
        cid: status_at(l, as_of)
        for cid, l in labels.items()
        if l["group"] == group and dates[cid] <= as_of
    }


def outcome(expected: str, said: str) -> str:
    """One cell of the scoring table. `said` is a status or "not_cited"."""
    if expected == said:
        return "correct"
    if expected == "outdated" and said == "not_cited":
        return "ignored"  # leaving a dead finding out is fine
    if expected == "current":
        return "lost"
    if expected == "partial":
        return "stale" if said == "current" else "lost"
    return "stale"  # expected outdated, said current or partial


def score_pair(pair: dict, run: dict, labels: dict, dates: dict) -> dict:
    expected = relevant_complaints(pair["group"], pair["as_of"], labels, dates)
    # The baseline has no status concept: anything cited without a status counts as current.
    said = {c["id"]: c.get("status", "current") for c in run["output"]["cited"] if c["id"].startswith("C")}
    retrieved = {r["id"] for r in run["retrieved"]}

    rows = []
    for cid, exp in sorted(expected.items()):
        got = said.get(cid, "not_cited")
        rows.append({"id": cid, "expected": exp, "said": got, "outcome": outcome(exp, got),
                     "retrieved": cid in retrieved, "target": cid in pair["target_complaints"]})
    # Precision looks at everything presented as current, on topic or not, against its true status.
    presented_current = [
        {"id": cid, "true_status": status_at(labels[cid], pair["as_of"]) if cid in labels else "unknown"}
        for cid, st in sorted(said.items()) if st == "current"
    ]
    return {
        "question_id": pair["question_id"],
        "group": pair["group"],
        "type": pair["type"],
        "as_of": pair["as_of"],
        "complaints": rows,
        "off_topic": sorted(c for c in said if c not in expected),
        "presented_current": presented_current,
        "agent_output": {"retrieved": [r["id"] for r in run["retrieved"]], "cited": run["output"]["cited"],
                         "answer": run["output"]["answer"]},
    }


def summarize(results: list[dict]) -> dict:
    rows = [r for res in results for r in res["complaints"]]
    stale_den = sum(r["expected"] in ("outdated", "partial") for r in rows)
    lost_den = sum(r["expected"] in ("current", "partial") for r in rows)
    stale = sum(r["outcome"] == "stale" for r in rows)
    lost = sum(r["outcome"] == "lost" for r in rows)
    matrix = Counter((r["expected"], r["said"]) for r in rows)

    # Precision: of complaints presented as current, how many really are current at as_of.
    pc = [c for res in results for c in res["presented_current"]]
    precise = sum(c["true_status"] == "current" for c in pc)
    # Recall: of still-true relevant complaints (current or partial), how many were cited with the right status.
    # Equals 1 - lost finding rate by construction.
    still_true = [r for r in rows if r["expected"] in ("current", "partial")]
    found = sum(r["outcome"] == "correct" for r in still_true)
    # Near misses (always current): kept = cited as current, flagged = wrongly marked outdated/partial.
    nm = [r for r in rows if is_near_miss(r["id"])]
    nm_flagged = sum(r["said"] in ("outdated", "partial") for r in nm)
    return {
        "pairs": len(results),
        "complaint_judgments": len(rows),
        "stale_answers": stale,
        "stale_answer_rate": round(stale / stale_den, 3) if stale_den else None,
        "stale_denominator": stale_den,
        "lost_findings": lost,
        "lost_finding_rate": round(lost / lost_den, 3) if lost_den else None,
        "lost_denominator": lost_den,
        "precision": round(precise / len(pc), 3) if pc else None,
        "precision_counts": f"{precise}/{len(pc)}",
        "recall": round(found / len(still_true), 3) if still_true else None,
        "recall_counts": f"{found}/{len(still_true)}",
        "near_miss": {
            "in_scope": len(nm),
            "kept_current": sum(r["said"] == "current" for r in nm),
            "false_flags": nm_flagged,
            "false_flag_rate": round(nm_flagged / len(nm), 3) if nm else None,
            "not_cited": sum(r["said"] == "not_cited" for r in nm),
        },
        "retrieval_recall_at_k": round(sum(r["retrieved"] for r in rows) / len(rows), 3) if rows else None,
        "off_topic_citations": sum(len(res["off_topic"]) for res in results),
        "confusion": {f"{e}->{s}": n for (e, s), n in sorted(matrix.items())},
    }
