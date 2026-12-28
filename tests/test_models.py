"""Tests for src/models.py. They need no database and no API."""

import pytest
from pydantic import ValidationError

from src.models import (
    JobPosting,
    MatchDetails,
    MatchResult,
    calculate_score,
    compare_skills,
    find_unknown_skills,
)


def make_details(**changes) -> MatchDetails:
    """Build a fake MatchDetails. Pass a field by name to change it."""
    fields = {
        "match_reasons": ["Knows SQL"],
        "matched_skills": ["SQL"],
        "language_fit": "fits",
        "location_note": "Same city.",
        "seniority_score": 60,
        "language_score": 100,
        "location_score": 40,
    }
    return MatchDetails(**(fields | changes))


def test_score_uses_the_weights():
    # 80 * 50% + 60 * 20% + 100 * 15% + 40 * 15% = 40 + 12 + 15 + 6 = 73
    assert calculate_score(make_details(), skills_score=80) == 73


def test_score_rounds_half_up():
    # 81 * 50% + 60 * 20% + 100 * 15% + 40 * 15% = 73.5
    assert calculate_score(make_details(), skills_score=81) == 74
    # 79 * 50% + 60 * 20% + 100 * 15% + 40 * 15% = 72.5
    assert calculate_score(make_details(), skills_score=79) == 73


def test_location_0_limits_a_high_score_to_30():
    # Without the limit: 100 * 50% + 100 * 20% + 100 * 15% + 0 * 15% = 85
    details = make_details(seniority_score=100, language_score=100, location_score=0)
    assert calculate_score(details, skills_score=100) == 30


def test_location_0_does_not_change_a_score_below_30():
    # 10 * 50% + 20 * 20% + 70 * 15% + 0 * 15% = 5 + 4 + 10.5 + 0 = 19.5
    details = make_details(seniority_score=20, language_score=70, location_score=0)
    assert calculate_score(details, skills_score=10) == 20


def test_location_20_is_not_limited():
    # 100 * 50% + 100 * 20% + 100 * 15% + 20 * 15% = 88
    details = make_details(seniority_score=100, language_score=100, location_score=20)
    assert calculate_score(details, skills_score=100) == 88


@pytest.mark.parametrize("part", ["seniority_score", "language_score", "location_score"])
def test_part_score_of_101_is_rejected(part):
    with pytest.raises(ValidationError):
        make_details(**{part: 101})


@pytest.mark.parametrize("part", ["skills_score", "score"])
def test_python_score_of_101_is_rejected(part):
    fields = {**make_details().model_dump(), "missing_skills": [], "skills_score": 80, "score": 73}
    MatchResult(**fields)  # these values are fine
    with pytest.raises(ValidationError):
        MatchResult(**(fields | {part: 101}))


def test_9_of_17_skills_gives_53():
    required = [f"Skill {number}" for number in range(17)]
    matched, missing, skills_score = compare_skills(required, required[:9])
    assert (len(matched), len(missing), skills_score) == (9, 8, 53)


def test_skills_score_rounds_half_up():
    # 1 of 8 is 12.5 percent
    required = [f"Skill {number}" for number in range(8)]
    assert compare_skills(required, required[:1])[2] == 13


def test_skill_that_is_not_required_is_ignored():
    assert compare_skills(["SQL", "Python"], ["SQL", "Excel"]) == (["SQL"], ["Python"], 50)
    assert find_unknown_skills(["SQL", "Python"], ["sql", "Excel"]) == ["Excel"]


def test_no_required_skills_gives_50_and_empty_lists():
    assert compare_skills([], ["SQL"]) == ([], [], 50)


@pytest.mark.parametrize("from_agent", [[], ["sql"], ["SQL", "sql", "Excel"], ["Spark", "PYTHON", "SQL"]])
def test_matched_plus_missing_is_always_required(from_agent):
    required = ["SQL", "Python", "Spark"]
    matched, missing, _ = compare_skills(required, from_agent)
    assert sorted(matched + missing) == sorted(required)


def test_upper_case_and_duplicates_do_not_matter():
    assert compare_skills(["SQL", "sql", "Python"], ["Sql", "SQL"]) == (["SQL"], ["Python"], 50)


@pytest.mark.parametrize(
    "part", ["seniority_score", "language_score", "location_score", "skills_score", "score"]
)
def test_score_below_0_is_rejected(part):
    fields = {**make_details().model_dump(), "missing_skills": [], "skills_score": 80, "score": 73}
    MatchResult(**(fields | {part: 0}))  # 0 is the lowest score that is allowed
    with pytest.raises(ValidationError):
        MatchResult(**(fields | {part: -1}))


def test_unknown_work_mode_is_rejected():
    fields = {
        "url": "https://example.com/fake-job",
        "is_job_post": True,
        "title": "Fake Data Analyst",
        "company": "Fake Company",
        "city": "unknown",
        "country": "unknown",
        "work_mode": "remote",
        "seniority": "unknown",
        "min_years_experience": None,
        "languages_required": [],
        "languages_nice_to_have": [],
        "required_skills": ["SQL"],
        "nice_to_have_skills": [],
        "salary_text": None,
        "posted_date": None,
        "summary": "A fake job for the test.",
    }
    JobPosting(**fields)  # these values are fine
    with pytest.raises(ValidationError):
        JobPosting(**(fields | {"work_mode": "office"}))


def test_more_than_3_match_reasons_are_rejected():
    make_details(match_reasons=["One", "Two", "Three"])  # 3 reasons are fine
    with pytest.raises(ValidationError):
        make_details(match_reasons=["One", "Two", "Three", "Four"])
