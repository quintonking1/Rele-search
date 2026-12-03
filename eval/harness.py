"""Run the baseline on a split's questions and score it (docs/eval_plan.md, "Harness flow").

  python -m eval.harness --split dev                       # provisional dev questions
  python -m eval.harness --split dev --no-dates            # hide record dates from the answer prompt
  python -m eval.harness --split dev --questions PATH      # another question file

The agent receives only {question, as_of}. Everything else stays here.
"""

import argparse
import json
import subprocess
from collections import defaultdict
from datetime import datetime, timezone

from src.baseline import ask
from src.config import load_config

from .scoring import ROOT, load_complaint_dates, load_labels, score_pair, summarize

DEFAULT_QUESTIONS = {"dev": ROOT / "eval/questions/dev_provisional.json"}


def load_questions(path) -> list[dict]:
    data = json.loads(path.read_text())
    return data["questions"] if isinstance(data, dict) else data


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m eval.harness")
    parser.add_argument("--split", choices=("dev", "test", "train"), required=True)
    parser.add_argument("--questions", help="Question file (default: provisional dev set)")
    parser.add_argument("-k", type=int)
    parser.add_argument("--no-dates", action="store_true")
    args = parser.parse_args()

    if args.split == "test":
        raise SystemExit("Test is held out until both agents are frozen and questions.json is final.")
    qpath = ROOT / args.questions if args.questions else DEFAULT_QUESTIONS.get(args.split)
    if not qpath:
        raise SystemExit(f"No default question file for {args.split}; pass --questions.")

    split = json.loads((ROOT / "eval/split.json").read_text())
    groups = set(split["groups"][args.split])
    pairs = [q for q in load_questions(qpath) if q["group"] in groups]
    labels, dates = load_labels(), load_complaint_dates()
    cfg = load_config()
    include_dates = False if args.no_dates else None

    results = []
    for pair in pairs:
        run = ask(cfg, pair["question"], pair["as_of"], args.k, include_dates, tag=f"eval-{args.split}")
        res = score_pair(pair, run, labels, dates)
        results.append(res)
        marks = " ".join(f"{r['id']}:{r['expected'][0]}>{r['said'][0] if r['said'] != 'not_cited' else '-'}"
                         f"{'!' if r['outcome'] in ('stale', 'lost') else ''}" for r in res["complaints"])
        print(f"{pair['question_id']} {pair['as_of']} {pair['type']:<19} {marks}")

    by_type, by_group = defaultdict(list), defaultdict(list)
    for res in results:
        by_type[res["type"]].append(res)
        by_group[res["group"]].append(res)

    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=ROOT).stdout.strip()
    report = {
        "agent": "baseline",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "commit": commit,
        "split": args.split,
        "split_seed": split["seed"],
        "questions_file": str(qpath.relative_to(ROOT)),
        "settings": {"k": args.k or cfg.top_k, "include_dates": cfg.include_dates if include_dates is None else include_dates,
                     "embedding": cfg.embedding_model, "generation": cfg.generation_model, "temperature": cfg.temperature},
        "summary": summarize(results),
        "by_type": {t: summarize(r) for t, r in sorted(by_type.items())},
        "by_group": {g: summarize(r) for g, r in sorted(by_group.items())},
        "pairs": results,
    }
    out_dir = ROOT / "eval/runs"
    out_dir.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    out = out_dir / f"{stamp}_baseline_{args.split}{'_nodates' if args.no_dates else ''}.json"
    out.write_text(json.dumps(report, indent=2))

    s = report["summary"]
    nm = s["near_miss"]
    print(f"\nPrecision          {s['precision']} ({s['precision_counts']} presented as current are current)")
    print(f"Recall             {s['recall']} ({s['recall_counts']} still-true complaints cited with right status)")
    print(f"Stale answer rate  {s['stale_answer_rate']} ({s['stale_answers']}/{s['stale_denominator']})")
    print(f"Lost finding rate  {s['lost_finding_rate']} ({s['lost_findings']}/{s['lost_denominator']})")
    print(f"Near misses        {nm['in_scope']} in scope: {nm['kept_current']} kept current, "
          f"{nm['false_flags']} falsely flagged outdated, {nm['not_cited']} not cited")
    print(f"Retrieval recall@k {s['retrieval_recall_at_k']}   Off-topic cites {s['off_topic_citations']}")
    print("\nBy type:")
    for typ, v in report["by_type"].items():
        print(f"  {typ:<19} precision {v['precision_counts']:<6} recall {v['recall_counts']:<6} "
              f"stale {v['stale_answers']}/{v['stale_denominator']}  lost {v['lost_findings']}/{v['lost_denominator']}")
    print(f"Wrote {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
