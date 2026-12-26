"""Saves jobs in the PostgreSQL database."""

import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from src.models import JobPosting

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


def get_connection() -> psycopg.Connection:
    """Open a connection to the database in DATABASE_URL."""
    load_dotenv(PROJECT_ROOT / ".env")
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is missing. Add it to the .env file.")
    return psycopg.connect(database_url)


def create_tables(conn: psycopg.Connection) -> None:
    """Run sql/schema.sql. It does nothing if the table already exists."""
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
