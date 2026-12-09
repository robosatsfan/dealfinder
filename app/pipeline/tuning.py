"""Turn manual ✅/🚩 feedback into weight-tuning hints.

The app never changes weights on its own: it counts, per rule, how often the
rule fired on listings the user later marked as scam (but the score was not
enough to stop them) versus listings the user marked as fine (false positives).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from app.db.models import DEFAULT_SCAM_WEIGHTS, Evaluation
from app.pipeline.scam_rules import RULE_LABELS


@dataclass
class RuleStat:
    key: str
    label: str
    missed_scams: int = 0
    false_positives: int = 0
    total: int = 0
    weight: int = 0


@dataclass
class TuningReport:
    days: int
    feedback: dict[str, int] = field(default_factory=dict)
    stats: list[RuleStat] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    reviewed: int = 0


def build_report(session: Session, weights: dict[str, int] | None = None, days: int = 90) -> TuningReport:
    table = {**DEFAULT_SCAM_WEIGHTS, **(weights or {})}
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = session.exec(
        select(Evaluation).where(
            Evaluation.created_at >= since,
            Evaluation.user_feedback.is_not(None),  # type: ignore[union-attr]
        )
    ).all()

    report = TuningReport(days=days)
    stats: dict[str, RuleStat] = {}
    for evaluation in rows:
        feedback = (evaluation.user_feedback or "").strip()
        if not feedback:
            continue
        report.reviewed += 1
        report.feedback[feedback] = report.feedback.get(feedback, 0) + 1

        keys = [k for k in (evaluation.rule_keys or []) if k]
        for key in set(keys):
            stat = stats.setdefault(
                key,
                RuleStat(key=key, label=RULE_LABELS.get(key, key), weight=int(table.get(key, 0))),
            )
            stat.total += 1

        if feedback == "scam" and evaluation.decision != "scam":
            for key in set(keys):
                stats[key].missed_scams += 1
        elif feedback == "ok" and evaluation.decision == "scam":
            for key in set(keys):
                stats[key].false_positives += 1

    report.stats = sorted(
        stats.values(), key=lambda s: (s.missed_scams + s.false_positives, s.total), reverse=True
    )

    for stat in report.stats:
        if stat.missed_scams >= 2 and stat.missed_scams > stat.false_positives:
            report.suggestions.append(
                f"“{stat.label}” fired on {stat.missed_scams} listings you marked as scam, "
                f"but the score stayed below the limit. Consider raising it (now {stat.weight})."
            )
        elif stat.false_positives >= 2 and stat.false_positives > stat.missed_scams:
            report.suggestions.append(
                f"“{stat.label}” contributed to {stat.false_positives} listings you marked as fine. "
                f"Consider lowering it (now {stat.weight})."
            )
    report.suggestions = report.suggestions[:6]
    return report
