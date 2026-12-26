"""Reads the numbers and lists for the daily digest from the database. It never changes data."""

from datetime import date

import psycopg
from psycopg.rows import dict_row

# A job with this score or more counts as a good match.
GOOD_MATCH_SCORE = 70

# Jobs below this score are not shown in the digest.
MIN_DIGEST_SCORE = 50

# A day starts at midnight and ends just before the next midnight, in the time zone of the connection.
COUNT_NEW_JOBS_SQL = """
    SELECT count(*)
    FROM jobs
    WHERE first_seen_at >= %(day)s::date
        AND first_seen_at < %(day)s::date + 1
"""

COUNT_GOOD_MATCHES_SQL = """
    SELECT count(*)
    FROM job_scores
    WHERE scored_at >= %(day)s::date
        AND scored_at < %(day)s::date + 1
        AND score >= %(min_score)s
        AND location_score > 0
"""

# With equal scores, the lower job id comes first, so the order is always the same.
TOP_MATCHES_SQL = """
    SELECT
        jobs.id, jobs.title, jobs.company, jobs.city, jobs.country, jobs.work_mode, jobs.url,
        job_scores.score, job_scores.match_reasons, job_scores.missing_skills,
        job_scores.language_fit, job_scores.location_note
    FROM job_scores
    JOIN jobs ON jobs.id = job_scores.job_id
    WHERE job_scores.scored_at >= %(day)s::date
        AND job_scores.scored_at < %(day)s::date + 1
        AND job_scores.score >= %(min_score)s
        AND job_scores.location_score > 0
    ORDER BY job_scores.score DESC, jobs.id
    LIMIT %(limit)s
"""

# unnest turns a list of skills into one row per skill.
# lower and trim give "SQL", "sql" and " SQL " the same key, like skill_key in src/models.py.
# count(DISTINCT ...) counts each job once, even if the job lists a skill twice.
# mode() picks the most common spelling. If two are equally common, COLLATE "C" puts capitals first.
TOP_SKILLS_SQL = """
    SELECT
        mode() WITHIN GROUP (ORDER BY trim(skill) COLLATE "C") AS skill,
        count(DISTINCT jobs.id) AS job_count
    FROM jobs
    CROSS JOIN unnest(jobs.required_skills) AS skills(skill)
    WHERE jobs.first_seen_at >= %(day)s::date - %(days)s::integer + 1
        AND jobs.first_seen_at < %(day)s::date + 1
    GROUP BY lower(trim(skill))
    ORDER BY job_count DESC, lower(trim(skill))
    LIMIT %(limit)s
"""

# The same counting as TOP_SKILLS_SQL, with the score and location rules of TOP_MATCHES_SQL.
TOP_SKILL_GAPS_SQL = """
    SELECT
        mode() WITHIN GROUP (ORDER BY trim(skill) COLLATE "C") AS skill,
        count(DISTINCT job_scores.job_id) AS job_count
    FROM job_scores
    CROSS JOIN unnest(job_scores.missing_skills) AS skills(skill)
    WHERE job_scores.scored_at >= %(day)s::date - %(days)s::integer + 1
        AND job_scores.scored_at < %(day)s::date + 1
        AND job_scores.score >= %(min_score)s
        AND job_scores.location_score > 0
    GROUP BY lower(trim(skill))
    ORDER BY job_count DESC, lower(trim(skill))
    LIMIT %(limit)s
"""


def fetch_dicts(conn: psycopg.Connection, sql: str, params: dict) -> list[dict]:
    """Run a query and return each row as a dict with the column names as keys."""
    with conn.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(sql, params).fetchall()


def count_new_jobs(conn: psycopg.Connection, day: date) -> int:
    """Count the jobs that were first seen on this day."""
    return conn.execute(COUNT_NEW_JOBS_SQL, {"day": day}).fetchone()[0]


def count_good_matches(conn: psycopg.Connection, day: date) -> int:
    """Count the good matches that were scored on this day."""
    params = {"day": day, "min_score": GOOD_MATCH_SCORE}
    return conn.execute(COUNT_GOOD_MATCHES_SQL, params).fetchone()[0]


def top_matches(conn: psycopg.Connection, day: date, limit: int = 5) -> list[dict]:
    """Return the best jobs that were scored on this day, highest score first."""
    params = {"day": day, "min_score": MIN_DIGEST_SCORE, "limit": limit}
    return fetch_dicts(conn, TOP_MATCHES_SQL, params)


def top_skills(conn: psycopg.Connection, day: date, days: int = 30, limit: int = 10) -> list[dict]:
    """Return the most requested skills in the period of this many days that ends on this day."""
    params = {"day": day, "days": days, "limit": limit}
    return fetch_dicts(conn, TOP_SKILLS_SQL, params)


def top_skill_gaps(conn: psycopg.Connection, day: date, days: int = 30, limit: int = 5) -> list[dict]:
    """Return the most common missing skills in the jobs that are good enough for the digest."""
    params = {"day": day, "days": days, "min_score": MIN_DIGEST_SCORE, "limit": limit}
    return fetch_dicts(conn, TOP_SKILL_GAPS_SQL, params)
