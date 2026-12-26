"""Tests for src/db.py. They need the local PostgreSQL database to be running."""

from src.db import (
    create_tables,
    find_known_urls,
    find_skipped_urls,
    finish_run,
    get_connection,
    get_unscored_jobs,
    save_jobs,
    save_score,
    save_skipped_urls,
    start_run,
    update_last_seen,
)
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


def test_known_urls_are_found_and_only_last_seen_changes():
    job = make_fake_job()
    dates_sql = "SELECT first_seen_at, last_seen_at, now() FROM jobs WHERE url = %s"

    conn = get_connection()
    try:
        create_tables(conn)
        save_jobs(conn, [job])
        # Move both dates to the past, because now() stays the same inside one transaction.
        conn.execute("UPDATE jobs SET first_seen_at = '2000-01-01', last_seen_at = '2000-01-01' WHERE url = %s", (job.url,))

        assert find_known_urls(conn, [job.url, "https://example.com/unknown"]) == {job.url}
        first_seen, last_seen, now = conn.execute(dates_sql, (job.url,)).fetchone()
        assert first_seen == last_seen

        update_last_seen(conn, [job.url])
        new_first_seen, new_last_seen, now = conn.execute(dates_sql, (job.url,)).fetchone()
        assert new_first_seen == first_seen
        assert new_last_seen == now
    finally:
        conn.rollback()
        conn.close()


def test_pipeline_run_is_started_and_finished():
    row_sql = """
        SELECT status, finished_at IS NULL, jobs_found, jobs_new, jobs_scored, errors
        FROM pipeline_runs WHERE run_id = %s
    """

    conn = get_connection()
    try:
        create_tables(conn)
        run_id = start_run(conn)
        assert conn.execute(row_sql, (run_id,)).fetchone() == ("running", True, 0, 0, 0, 0)

        finish_run(conn, run_id, "partial", jobs_found=4, jobs_new=3, jobs_scored=2, errors=1)
        assert conn.execute(row_sql, (run_id,)).fetchone() == ("partial", False, 4, 3, 2, 1)
    finally:
        conn.rollback()
        conn.close()


def test_saving_a_skipped_url_twice_keeps_the_first_reason():
    url = "https://example.com/fake-skipped-page-for-test"

    conn = get_connection()
    try:
        create_tables(conn)
        save_skipped_urls(conn, {url: "closed"})
        save_skipped_urls(conn, {url: "not_a_job_post"})

        rows = conn.execute("SELECT reason FROM skipped_urls WHERE url = %s", (url,)).fetchall()
        assert rows == [("closed",)]
        assert find_skipped_urls(conn, [url, "https://example.com/unknown"]) == {url}
    finally:
        conn.rollback()
        conn.close()


def test_missing_skipped_urls_table_gives_an_empty_set():
    conn = get_connection()
    try:
        # PostgreSQL now looks for tables only among temporary ones, so it cannot find the real table.
        # LOCAL means only until the rollback. The real table is not touched.
        conn.execute("SET LOCAL search_path TO pg_temp")
        assert find_skipped_urls(conn, ["https://example.com/fake"]) == set()
    finally:
        conn.rollback()
        conn.close()
