"""Tests for src/models.py. They need no database and no API."""

import pytest
from pydantic import ValidationError

from src.models import MatchDetails, MatchResult, calculate_score


def make_details(**changes) -> MatchDetails:
    """Build a fake MatchDetails. Pass a field by name to change it."""
    fields = {
        "match_reasons": ["Knows SQL"],
        "matched_skills": ["SQL"],
        "missing_skills": ["Spark"],
        "language_fit": "fits",
        "location_note": "Same city.",
        "skills_score": 80,
        "seniority_score": 60,
        "language_score": 100,
        "location_score": 40,
    }
    return MatchDetails(**(fields | changes))


def test_score_uses_the_weights():
    # 80 * 50% + 60 * 20% + 100 * 15% + 40 * 15% = 40 + 12 + 15 + 6 = 73
    assert calculate_score(make_details()) == 73


def test_score_rounds_half_up():
    # 81 * 50% + 60 * 20% + 100 * 15% + 40 * 15% = 73.5
    assert calculate_score(make_details(skills_score=81)) == 74
    # 79 * 50% + 60 * 20% + 100 * 15% + 40 * 15% = 72.5
    assert calculate_score(make_details(skills_score=79)) == 73


@pytest.mark.parametrize("part", ["skills_score", "seniority_score", "language_score", "location_score"])
def test_part_score_of_101_is_rejected(part):
    with pytest.raises(ValidationError):
        make_details(**{part: 101})


def test_final_score_of_101_is_rejected():
    with pytest.raises(ValidationError):
        MatchResult(**make_details().model_dump(), score=101)
