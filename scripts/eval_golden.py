"""Measure the offer screening, and optionally an evaluator, against a private, hand-labelled golden set.

The golden set is one JSON object per line: ``{"id", "label", "why", "offer"}``. ``label`` is ``alert`` (must reach the
evaluator), ``doubt`` (either way is fine) or ``drop`` (must not reach it) and ``offer`` holds ``NormalizedJob`` fields.
It lives in ``private/golden/`` (ignored by Git) because it is built from one person's search.

Without ``--engine`` it is offline: no network, database or model. With it, every offer that passes the screening is
sent once to that provider, WHICH COSTS MONEY; nothing is cached or stored, and the tokens used are printed.

Usage:
  python scripts/eval_golden.py candidate.local.json private/golden/offers.jsonl
  python scripts/eval_golden.py candidate.local.json private/golden/offers.jsonl --engine claude --model claude-haiku-5-5
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ai_job_hunter.candidates import PreFilterDecision
from ai_job_hunter.candidates.profile import load_candidate_config
from ai_job_hunter.claude_engine import ClaudeJobDecisionEngine
from ai_job_hunter.decision_engine import POLICY_VERSION_V2, FinalDecision, JobDecisionError, evaluate_job_decision
from ai_job_hunter.domain.normalized_job import NormalizedJob
from ai_job_hunter.jev import JevJobDecisionEngine
from ai_job_hunter.services.opportunities import _prepare_offer, _priority, _priority_adjustments

LABELS = ("alert", "doubt", "drop")


def load_golden(path: Path) -> list[dict]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    for row in rows:
        if row.get("label") not in LABELS:
            raise ValueError(f"{row.get('id')}: unknown label {row.get('label')!r}")
    return rows


def would_alert(decision: FinalDecision, priority: int, candidate) -> bool:
    review_bar = candidate.tuning.notify_review_min_priority
    if decision is FinalDecision.APPLY:
        return priority >= (candidate.tuning.notify_apply_min_priority or 0)
    return decision is FinalDecision.REVIEW and priority >= (70 if review_bar is None else review_bar)


def evaluate(rows: list[tuple[dict, object]], engine, candidate) -> None:
    """One paid request per offer; prints what would alert and compares it with the labels."""

    def ask(context):
        try:
            return evaluate_job_decision(context, engine, policy_version=POLICY_VERSION_V2)
        except JobDecisionError as error:
            return error

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(ask, [context for _row, context in rows]))
    alerts: Counter[str] = Counter()
    tokens_in = tokens_out = failures = 0
    for (row, context), result in zip(rows, results, strict=True):
        name = f"{context.offer.title[:44]} @ {context.offer.company_name}"
        if isinstance(result, JobDecisionError):
            failures += 1
            print(f"?? {row['label']:5} failed | {name} | {result}")
            continue
        tokens_in += result.input_tokens or 0
        tokens_out += result.output_tokens or 0
        assessment = result.assessment.model_dump(mode="json") if result.assessment else None
        adjustments = _priority_adjustments(context, assessment)
        base = _priority(result.jev_answers.model_dump(mode="json"), candidate.preferences.sector) or 0
        priority = min(100, max(0, base + sum(points for points, _label in adjustments)))
        alert = would_alert(result.final_decision, priority, candidate)
        alerts[row["label"]] += alert
        wrong = (row["label"] == "alert" and not alert) or (row["label"] == "drop" and alert)
        print(f"{'!!' if wrong else '  '} {row['label']:5} {result.final_decision.value:6} {priority:3} {'ALERT' if alert else '  -  '} {name}")
        if assessment:
            print(f"        {assessment['company_type']}/{assessment['place_eligibility']} {assessment['fit_reason']} | {'; '.join(assessment['red_flags'])}")
    print()
    print("alerts by label: " + ", ".join(f"{label} {alerts[label]}" for label in LABELS) + f"; failures {failures}")
    decided = alerts["alert"] + alerts["drop"]
    if decided:
        print(f"alert precision without doubts: {alerts['alert'] / decided:.0%}")
    print(f"tokens: {tokens_in} in, {tokens_out} out")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("candidate")
    parser.add_argument("golden")
    parser.add_argument("--engine", choices=("jev", "claude"), help="also evaluate what passes (paid)")
    parser.add_argument("--model", default="claude-haiku-5-5", help="model for --engine claude")
    args = parser.parse_args()

    candidate = load_candidate_config(args.candidate)
    passed: Counter[str] = Counter()
    total: Counter[str] = Counter()
    reached: list[tuple[dict, object]] = []
    for row in load_golden(Path(args.golden)):
        offer = NormalizedJob.model_validate(row["offer"])
        context = _prepare_offer(offer, candidate, engine_identity="golden").context
        result = context.deterministic
        ok = result.decision is not PreFilterDecision.REJECT
        if ok:
            reached.append((row, context))
        total[row["label"]] += 1
        passed[row["label"]] += ok
        wrong = (row["label"] == "alert" and not ok) or (row["label"] == "drop" and ok)
        reason = "" if ok else f" | {result.reasons[0][:110]}"
        print(f"{'!!' if wrong else '  '} {row['label']:5} {'pass' if ok else 'cut '} {offer.title[:46]} @ {offer.company_name}{reason}")
    print()
    for label in LABELS:
        print(f"{label:5} {passed[label]}/{total[label]} reach the evaluator")
    decided = passed["alert"] + passed["drop"]
    if decided:
        print(f"precision without doubts: {passed['alert'] / decided:.0%}")
    if args.engine:
        print()
        engine = ClaudeJobDecisionEngine(model=args.model) if args.engine == "claude" else JevJobDecisionEngine()
        evaluate(reached, engine, candidate)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
