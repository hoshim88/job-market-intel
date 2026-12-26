"""Tests for src/db.py. They need the local PostgreSQL database to be running."""

from src.db import create_tables, get_connection, get_unscored_jobs, save_jobs, save_score
from src.models import JobPosting, MatchResult


def make_fake_job() -> JobPosting:
    """Build the fake job that the tests save."""
    return JobPosting(
        url="https://example.com/fake-job-for-test",
        is_job_post=True,
        title="Fake Data Analyst",
        company="Fake Company",
        city="unknown",
        country="unknown",
        work_mode="unknown",
        seniority="unknown",
        min_years_experience=None,
        languages_required=["English"],
        languages_nice_to_have=[],
        required_skills=["SQL", "Python"],
        nice_to_have_skills=[],
        salary_text=None,
        posted_date=None,
        summary="A fake job for the test.",
    )


def test_saving_a_job_twice_does_not_duplicate_it():
    job = make_fake_job()

    conn = get_connection()
    try:
        create_tables(conn)
        assert save_jobs(conn, [job]) == {"new": 1, "known": 0}
        assert save_jobs(conn, [job]) == {"new": 0, "known": 1}
    finally:
        # Runs even if an assert fails, so the fake job never stays in the table.
        conn.rollback()
        conn.close()


def test_scored_job_is_no_longer_unscored():
    job = make_fake_job()
    result = MatchResult(
        match_reasons=["Knows SQL"],
        matched_skills=["SQL"],
        missing_skills=[],
        language_fit="fits",
        location_note="Same city.",
        skills_score=80,
        seniority_score=60,
        language_score=100,
        location_score=40,
        score=73,
    )

    conn = get_connection()
    try:
        create_tables(conn)
        save_jobs(conn, [job])
        job_id = conn.execute("SELECT id FROM jobs WHERE url = %s", (job.url,)).fetchone()[0]

        # The table may already have real jobs, so use a limit that is big enough for all rows.
        row_count = conn.execute("SELECT count(*) FROM jobs").fetchone()[0]
        before = dict(get_unscored_jobs(conn, limit=row_count))
        assert before[job_id] == job

        save_score(conn, job_id, result, "fake-model")

        # Only the fake job is gone. All other unscored jobs are still there.
        after = dict(get_unscored_jobs(conn, limit=row_count))
        assert job_id not in after
        assert len(after) == len(before) - 1
    finally:
        conn.rollback()
        conn.close()
