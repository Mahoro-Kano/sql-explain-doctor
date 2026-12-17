"""Health scoring (0-100) and grading."""

from __future__ import annotations

from typing import List

from .models import SEVERITY_PENALTY, Finding


def grade_for(score: int) -> str:
    if score >= 90:
        return "A"
    if score >= 75:
        return "B"
    if score >= 60:
        return "C"
    if score >= 40:
        return "D"
    return "F"


def grade_label(grade: str) -> str:
    return {
        "A": "healthy",
        "B": "minor issues",
        "C": "needs attention",
        "D": "poor",
        "F": "critical",
    }.get(grade, "")


def score_findings(findings: List[Finding]) -> int:
    """100 minus severity penalties; repeated findings of the same rule count less."""
    penalty = 0.0
    seen = {}
    for f in sorted(findings, key=lambda x: x.sort_key()):
        base = SEVERITY_PENALTY.get(f.severity, 0)
        k = seen.get(f.rule, 0)
        seen[f.rule] = k + 1
        penalty += base * (1.0 if k == 0 else 0.5 if k == 1 else 0.25)
    return max(0, min(100, int(round(100 - penalty))))


def overall_score(scores: List[int]) -> int:
    """Overall score: the worst statement weighs most, blended with the average."""
    if not scores:
        return 100
    worst = min(scores)
    avg = sum(scores) / len(scores)
    return int(round(0.5 * worst + 0.5 * avg))
