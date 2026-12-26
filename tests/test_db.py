"""Test for src/db.py. It needs the local PostgreSQL database to be running."""

from src.db import create_tables, get_connection, save_jobs
from src.models import JobPosting


def test_saving_a_job_twice_does_not_duplicate_it():
    job = JobPosting(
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

    conn = get_connection()
    try:
        create_tables(conn)
        assert save_jobs(conn, [job]) == {"new": 1, "known": 0}
        assert save_jobs(conn, [job]) == {"new": 0, "known": 1}
    finally:
        # Runs even if an assert fails, so the fake job never stays in the table.
        conn.rollback()
        conn.close()
