"""Tests for src/db.py. They need the local PostgreSQL database to be running."""

from psycopg.rows import dict_row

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


def test_same_url_twice_in_one_save_keeps_the_first_job():
    job = make_fake_job()
    copy = job.model_copy(update={"title": "Fake copy"})

    conn = get_connection()
    try:
        create_tables(conn)
        assert save_jobs(conn, [job, copy]) == {"new": 1, "known": 0}

        rows = conn.execute("SELECT title FROM jobs WHERE url = %s", (job.url,)).fetchall()
        assert rows == [("Fake Data Analyst",)]
    finally:
        conn.rollback()
        conn.close()


def test_page_that_is_not_a_job_post_is_not_saved():
    page = make_fake_job().model_copy(update={"is_job_post": False})

    conn = get_connection()
    try:
        create_tables(conn)
        assert save_jobs(conn, [page]) == {"new": 0, "known": 0}
        assert find_known_urls(conn, [page.url]) == set()
    finally:
        conn.rollback()
        conn.close()


def test_saving_a_known_job_again_changes_only_last_seen():
    job = make_fake_job()
    changed_job = job.model_copy(update={"title": "Fake new title", "required_skills": ["Excel"]})

    conn = get_connection()
    try:
        create_tables(conn)
        save_jobs(conn, [job])
        # Move both dates to the past, because now() stays the same inside one transaction.
        conn.execute("UPDATE jobs SET first_seen_at = '2000-01-01', last_seen_at = '2000-01-01' WHERE url = %s", (job.url,))

        # dict_row gives the row as a dict, so every column is compared.
        with conn.cursor(row_factory=dict_row) as cursor:
            before = cursor.execute("SELECT * FROM jobs WHERE url = %s", (job.url,)).fetchone()
            save_jobs(conn, [changed_job])
            after = cursor.execute("SELECT * FROM jobs WHERE url = %s", (job.url,)).fetchone()

        now = conn.execute("SELECT now()").fetchone()[0]
        assert after == before | {"last_seen_at": now}
    finally:
        conn.rollback()
        conn.close()


def test_unscored_jobs_are_newest_first_and_limited():
    base_url = "https://example.com/fake-unscored-job-for-test"
    # Dates in the far future, so these jobs come before all real jobs in the table.
    days = {"oldest": "2100-01-01", "same-day-1": "2100-01-02", "same-day-2": "2100-01-02", "newest": "2100-01-03"}

    conn = get_connection()
    try:
        create_tables(conn)
        for name, day in days.items():
            job = make_fake_job().model_copy(update={"url": f"{base_url}/{name}"})
            save_jobs(conn, [job])
            conn.execute("UPDATE jobs SET first_seen_at = %s WHERE url = %s", (day, job.url))

        # With equal dates, the higher id (the job that was saved later) comes first.
        names = [job.url.removeprefix(f"{base_url}/") for _, job in get_unscored_jobs(conn, limit=4)]
        assert names == ["newest", "same-day-2", "same-day-1", "oldest"]

        names = [job.url.removeprefix(f"{base_url}/") for _, job in get_unscored_jobs(conn, limit=2)]
        assert names == ["newest", "same-day-2"]
    finally:
        conn.rollback()
        conn.close()
