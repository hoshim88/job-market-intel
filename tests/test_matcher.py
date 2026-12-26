"""Tests for src/job_agents/matcher.py. They use fakes only: no API, no real database and no real CV."""

import asyncio
import logging
from types import SimpleNamespace

import psycopg
import pytest

from src.errors import ServiceError
from src.job_agents import matcher
from src.models import JobPosting, MatchDetails

FAKE_CV = "Fake CV text: knows SQL."


def make_job(title: str = "Fake Data Analyst") -> JobPosting:
    """Build a fake job with 5 required skills."""
    return JobPosting(
        url="https://example.com/fake-job-for-test",
        is_job_post=True,
        title=title,
        company="Fake Company",
        city="unknown",
        country="unknown",
        work_mode="unknown",
        seniority="unknown",
        min_years_experience=None,
        languages_required=[],
        languages_nice_to_have=[],
        required_skills=["SQL", "Python", "Excel", "Git", "Spark"],
        nice_to_have_skills=[],
        salary_text=None,
        posted_date=None,
        summary="A fake job for the test.",
    )


def make_details(matched_skills: tuple = ("SQL", "Python", "Excel", "Git")) -> MatchDetails:
    """Build a fake answer of the agent. With 4 of 5 skills, the total score is 73."""
    return MatchDetails(
        match_reasons=["Knows SQL"],
        matched_skills=list(matched_skills),
        language_fit="check",
        location_note="The location is unknown.",
        seniority_score=60,
        language_score=100,
        location_score=40,
    )


class FakeConnection:
    """Works in a with block like a real connection, but does nothing."""

    def __enter__(self):
        return self

    def __exit__(self, *error_info):
        return False


def test_python_sets_the_skills_and_total_score(monkeypatch):
    calls = []

    async def fake_run(agent, prompt, run_config):
        calls.append((agent, run_config))
        return SimpleNamespace(final_output=make_details())

    monkeypatch.setattr(matcher, "Runner", SimpleNamespace(run=fake_run))

    result = asyncio.run(matcher.score_job(8, make_job(), FAKE_CV))

    # 4 of 5 required skills = 80
    assert result.skills_score == 80
    assert result.missing_skills == ["Spark"]
    # 80 * 50% + 60 * 20% + 100 * 15% + 40 * 15% = 73
    assert result.score == 73

    # The run really uses both privacy settings.
    agent, run_config = calls[0]
    assert agent.model_settings.store is False
    assert run_config.trace_include_sensitive_data is False


def test_skill_names_that_do_not_match_are_counted(monkeypatch, caplog):
    async def fake_run(agent, prompt, run_config):
        return SimpleNamespace(final_output=make_details(("sql", "Python", "Tableau")))

    monkeypatch.setattr(matcher, "Runner", SimpleNamespace(run=fake_run))

    result = asyncio.run(matcher.score_job(8, make_job(), FAKE_CV))

    # Only Tableau counts: "sql" matches "SQL", because upper and lower case do not matter.
    assert caplog.messages == ["NOTE: job 8, 1 skill names not in required_skills"]
    assert result.matched_skills == ["SQL", "Python"]
    assert result.skills_score == 40


def test_missing_cv_gives_a_clear_error(monkeypatch, tmp_path):
    monkeypatch.setattr(matcher, "CV_PATH", tmp_path / "cv.md")
    with pytest.raises(FileNotFoundError, match="The CV is missing"):
        matcher.load_cv()


def test_empty_cv_gives_a_clear_error(monkeypatch, tmp_path):
    cv_path = tmp_path / "cv.md"
    cv_path.write_text("  \n", encoding="utf-8")
    monkeypatch.setattr(matcher, "CV_PATH", cv_path)
    with pytest.raises(ValueError, match="The CV is empty"):
        matcher.load_cv()


def test_one_failed_job_does_not_stop_the_others(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    jobs = [(1, make_job("Good job")), (2, make_job("Bad job")), (3, make_job("Good job"))]
    saved = []

    async def fake_run(agent, prompt, run_config):
        if "Bad job" in prompt:
            raise RuntimeError(f"This message contains the CV: {FAKE_CV}")
        return SimpleNamespace(final_output=make_details())

    def fake_save_score(conn, job_id, result, model):
        assert isinstance(conn, FakeConnection)
        saved.append((job_id, result.score, model))

    # Replace everything that would touch the API, the real CV or the real database.
    monkeypatch.setattr(matcher, "Runner", SimpleNamespace(run=fake_run))
    monkeypatch.setattr(matcher, "load_cv", lambda: FAKE_CV)
    monkeypatch.setattr(matcher, "get_connection", FakeConnection)
    monkeypatch.setattr(matcher, "get_unscored_jobs", lambda conn, limit: jobs[:limit])
    monkeypatch.setattr(matcher, "save_score", fake_save_score)

    counts = asyncio.run(matcher.score_new_jobs(limit=5))

    assert counts == {"scored": 2, "failed": 1}
    assert saved == [(1, 73, matcher.MODEL), (3, 73, matcher.MODEL)]

    assert "FAILED: job 2 (RuntimeError)" in caplog.messages
    assert FAKE_CV not in caplog.text


def test_lost_database_stops_the_matching_and_keeps_the_counts(monkeypatch):
    agent_runs = []

    async def fake_run(agent, prompt, run_config):
        agent_runs.append(prompt)
        return SimpleNamespace(final_output=make_details())

    def fake_save_score(conn, job_id, result, model):
        if job_id == 2:
            raise psycopg.OperationalError("Fake connection problem")

    jobs = [(1, make_job()), (2, make_job()), (3, make_job())]
    monkeypatch.setattr(matcher, "Runner", SimpleNamespace(run=fake_run))
    monkeypatch.setattr(matcher, "load_cv", lambda: FAKE_CV)
    monkeypatch.setattr(matcher, "get_connection", FakeConnection)
    monkeypatch.setattr(matcher, "get_unscored_jobs", lambda conn, limit: jobs)
    monkeypatch.setattr(matcher, "save_score", fake_save_score)

    counts = {}
    with pytest.raises(ServiceError, match="database"):
        asyncio.run(matcher.score_new_jobs(counts=counts))

    assert counts == {"scored": 1, "failed": 0}
    assert len(agent_runs) == 2  # job 3 was not sent to the agent
