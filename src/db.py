"""Saves jobs, their scores and the pipeline runs in the PostgreSQL database."""

import os
from pathlib import Path
from typing import Literal

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

from src.errors import ServiceError
from src.models import JobPosting, MatchResult

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# The %(name)s parts are placeholders. psycopg sends the values separately from the SQL.
INSERT_JOB_SQL = """
    INSERT INTO jobs (
        url, title, company, city, country, work_mode, seniority, min_years_experience,
        languages_required, languages_nice_to_have, required_skills, nice_to_have_skills,
        salary_text, posted_date, summary
    )
    VALUES (
        %(url)s, %(title)s, %(company)s, %(city)s, %(country)s, %(work_mode)s, %(seniority)s,
        %(min_years_experience)s, %(languages_required)s, %(languages_nice_to_have)s,
        %(required_skills)s, %(nice_to_have_skills)s, %(salary_text)s, %(posted_date)s, %(summary)s
    )
    ON CONFLICT (url) DO UPDATE SET last_seen_at = now()
"""

# NOT EXISTS keeps only the jobs that have no row in job_scores.
SELECT_UNSCORED_JOBS_SQL = """
    SELECT
        id, url, title, company, city, country, work_mode, seniority, min_years_experience,
        languages_required, languages_nice_to_have, required_skills, nice_to_have_skills,
        salary_text, posted_date, summary
    FROM jobs
    WHERE NOT EXISTS (SELECT 1 FROM job_scores WHERE job_scores.job_id = jobs.id)
    ORDER BY first_seen_at DESC, id DESC
    LIMIT %s
"""

INSERT_SCORE_SQL = """
    INSERT INTO job_scores (
        job_id, match_reasons, matched_skills, missing_skills, language_fit, location_note,
        skills_score, seniority_score, language_score, location_score, score, model
    )
    VALUES (
        %(job_id)s, %(match_reasons)s, %(matched_skills)s, %(missing_skills)s, %(language_fit)s,
        %(location_note)s, %(skills_score)s, %(seniority_score)s, %(language_score)s,
        %(location_score)s, %(score)s, %(model)s
    )
"""

FINISH_RUN_SQL = """
    UPDATE pipeline_runs
    SET finished_at = now(), status = %(status)s, jobs_found = %(jobs_found)s, jobs_new = %(jobs_new)s,
        jobs_scored = %(jobs_scored)s, errors = %(errors)s
    WHERE run_id = %(run_id)s
"""


def get_connection() -> psycopg.Connection:
    """Open a connection to the database in DATABASE_URL."""
    load_dotenv(PROJECT_ROOT / ".env")
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise ServiceError("DATABASE_URL is missing. Add it to the .env file.")
    return psycopg.connect(database_url)


def create_tables(conn: psycopg.Connection) -> None:
    """Run sql/schema.sql. Tables that already exist stay as they are."""
    schema_path = PROJECT_ROOT / "sql" / "schema.sql"
    conn.execute(schema_path.read_text(encoding="utf-8"))


def save_jobs(conn: psycopg.Connection, jobs: list[JobPosting]) -> dict[str, int]:
    """Save jobs and return how many were new and how many were known. The caller commits."""
    # 1. Keep real job posts only, and one job per URL (the first one wins).
    jobs_by_url = {}
    for job in jobs:
        if job.is_job_post and job.url not in jobs_by_url:
            jobs_by_url[job.url] = job

    # 2. Ask the table which of these URLs it already has.
    urls = list(jobs_by_url)
    rows = conn.execute("SELECT url FROM jobs WHERE url = ANY(%s)", (urls,)).fetchall()
    known = len(rows)

    # 3. Insert new jobs. For known jobs, change only last_seen_at.
    for job in jobs_by_url.values():
        conn.execute(INSERT_JOB_SQL, job.model_dump())

    # 4. Return both counts.
    return {"new": len(jobs_by_url) - known, "known": known}


def get_unscored_jobs(conn: psycopg.Connection, limit: int = 5) -> list[tuple[int, JobPosting]]:
    """Return (job_id, job) pairs for jobs that have no score yet, newest first."""
    # dict_row gives each row as a dict with the column names as keys.
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(SELECT_UNSCORED_JOBS_SQL, (limit,)).fetchall()

    # The table has no is_job_post column, because save_jobs saves real job posts only.
    return [(row.pop("id"), JobPosting(is_job_post=True, **row)) for row in rows]


def save_score(conn: psycopg.Connection, job_id: int, result: MatchResult, model: str) -> None:
    """Save the score of one job. It fails if the job already has a score. The caller commits."""
    conn.execute(INSERT_SCORE_SQL, {**result.model_dump(), "job_id": job_id, "model": model})


def find_known_urls(conn: psycopg.Connection, urls: list[str]) -> set[str]:
    """Return the URLs that are already in the jobs table."""
    rows = conn.execute("SELECT url FROM jobs WHERE url = ANY(%s)", (urls,)).fetchall()
    return {row[0] for row in rows}


def update_last_seen(conn: psycopg.Connection, urls: list[str]) -> None:
    """Set last_seen_at to now for these URLs. The caller commits."""
    conn.execute("UPDATE jobs SET last_seen_at = now() WHERE url = ANY(%s)", (urls,))


def find_skipped_urls(conn: psycopg.Connection, urls: list[str]) -> set[str]:
    """Return the URLs that are in the skipped_urls table. Return an empty set if there is no such table yet."""
    # A dry run cannot create the table. to_regclass gives NULL instead of an error if a table does not exist.
    if conn.execute("SELECT to_regclass('skipped_urls')").fetchone()[0] is None:
        return set()
    rows = conn.execute("SELECT url FROM skipped_urls WHERE url = ANY(%s)", (urls,)).fetchall()
    return {row[0] for row in rows}


def save_skipped_urls(
    conn: psycopg.Connection, reasons: dict[str, Literal["closed", "not_a_job_post"]]
) -> None:
    """Save URLs that later runs must skip, as url -> reason. Known URLs stay as they are. The caller commits."""
    for url, reason in reasons.items():
        conn.execute(
            "INSERT INTO skipped_urls (url, reason) VALUES (%s, %s) ON CONFLICT (url) DO NOTHING", (url, reason)
        )


def start_run(conn: psycopg.Connection) -> int:
    """Add a pipeline run with the status 'running' and return its run_id. The caller commits."""
    row = conn.execute("INSERT INTO pipeline_runs (status) VALUES ('running') RETURNING run_id").fetchone()
    return row[0]


def finish_run(
    conn: psycopg.Connection,
    run_id: int,
    status: Literal["success", "partial", "failed"],
    jobs_found: int,
    jobs_new: int,
    jobs_scored: int,
    errors: int,
) -> None:
    """Save how a pipeline run ended. The caller commits."""
    values = {
        "run_id": run_id,
        "status": status,
        "jobs_found": jobs_found,
        "jobs_new": jobs_new,
        "jobs_scored": jobs_scored,
        "errors": errors,
    }
    conn.execute(FINISH_RUN_SQL, values)
