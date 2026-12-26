"""Tests for src/queries.py. They need the local PostgreSQL database to be running."""

from datetime import date, timedelta

import pytest

from src.db import create_tables, get_connection, save_jobs, save_score
from src.models import JobPosting, MatchResult
from src.queries import count_good_matches, count_new_jobs, top_matches, top_skill_gaps, top_skills

# Far in the past, so real jobs in the tables are never counted.
DAY = date(2000, 6, 30)


@pytest.fixture
def conn():
    """Give each test a connection, and undo everything after the test."""
    connection = get_connection()
    try:
        create_tables(connection)
        yield connection
    finally:
        # Runs even if an assert fails, so the fake jobs never stay in the tables.
        connection.rollback()
        connection.close()


def add_job(conn, name: str, day: date = DAY, required_skills: tuple = ("SQL",)) -> int:
    """Save a fake job that was first seen on the given day. Return its id."""
    job = JobPosting(
        url=f"https://example.com/fake-job-for-query-test/{name}",
        is_job_post=True,
        title=f"Fake job {name}",
        company="Fake Company",
        city="Fake City",
        country="Fake Country",
        work_mode="unknown",
        seniority="unknown",
        min_years_experience=None,
        languages_required=[],
        languages_nice_to_have=[],
        required_skills=list(required_skills),
        nice_to_have_skills=[],
        salary_text=None,
        posted_date=None,
        summary="A fake job for the test.",
    )
    save_jobs(conn, [job])
    # save_jobs always uses the current time, so move the job to the test day.
    row = conn.execute(
        "UPDATE jobs SET first_seen_at = %s WHERE url = %s RETURNING id", (day, job.url)
    ).fetchone()
    return row[0]


def add_scored_job(
    conn,
    name: str,
    day: date = DAY,
    score: int = 80,
    location_score: int = 40,
    missing_skills: tuple = (),
) -> int:
    """Save a fake job that was first seen and scored on the given day. Return its id."""
    job_id = add_job(conn, name, day)
    result = MatchResult(
        match_reasons=["Knows SQL"],
        matched_skills=["SQL"],
        missing_skills=list(missing_skills),
        language_fit="fits",
        location_note="Same city.",
        skills_score=80,
        seniority_score=60,
        language_score=100,
        location_score=location_score,
        score=score,
    )
    save_score(conn, job_id, result, "fake-model")
    conn.execute("UPDATE job_scores SET scored_at = %s WHERE job_id = %s", (day, job_id))
    return job_id


def test_day_with_no_jobs_gives_0_or_an_empty_list(conn):
    assert count_new_jobs(conn, DAY) == 0
    assert count_good_matches(conn, DAY) == 0
    assert top_matches(conn, DAY) == []
    assert top_skills(conn, DAY) == []
    assert top_skill_gaps(conn, DAY) == []


def test_only_jobs_from_that_day_are_counted(conn):
    for name, day in [
        ("before", DAY - timedelta(days=1)),
        ("same-day", DAY),
        ("after", DAY + timedelta(days=1)),
    ]:
        add_scored_job(conn, name, day)

    assert count_new_jobs(conn, DAY) == 1
    assert count_good_matches(conn, DAY) == 1
    assert [match["title"] for match in top_matches(conn, DAY)] == ["Fake job same-day"]


def test_last_moment_of_the_day_is_included(conn):
    job_id = add_scored_job(conn, "late")
    conn.execute("UPDATE jobs SET first_seen_at = '2000-06-30 23:59:59' WHERE id = %s", (job_id,))
    conn.execute("UPDATE job_scores SET scored_at = '2000-06-30 23:59:59' WHERE job_id = %s", (job_id,))

    assert count_new_jobs(conn, DAY) == 1
    assert count_good_matches(conn, DAY) == 1
    assert len(top_matches(conn, DAY)) == 1


def test_location_score_0_is_excluded(conn):
    # The score is high on purpose, so only the location rule can remove this job.
    add_scored_job(conn, "wrong-location", score=90, location_score=0, missing_skills=("Spark",))

    assert count_good_matches(conn, DAY) == 0
    assert top_matches(conn, DAY) == []
    assert top_skill_gaps(conn, DAY) == []


def test_score_below_50_is_excluded(conn):
    add_scored_job(conn, "score-49", score=49, missing_skills=("Spark",))
    job_id = add_scored_job(conn, "score-50", score=50, missing_skills=("Git",))

    assert [match["id"] for match in top_matches(conn, DAY)] == [job_id]
    assert top_skill_gaps(conn, DAY) == [{"skill": "Git", "job_count": 1}]


def test_good_match_starts_at_70(conn):
    add_scored_job(conn, "score-69", score=69)
    add_scored_job(conn, "score-70", score=70)

    assert count_good_matches(conn, DAY) == 1


def test_top_matches_returns_the_digest_fields(conn):
    job_id = add_scored_job(conn, "fields", score=80, missing_skills=("Spark",))

    assert top_matches(conn, DAY) == [
        {
            "id": job_id,
            "title": "Fake job fields",
            "company": "Fake Company",
            "city": "Fake City",
            "country": "Fake Country",
            "work_mode": "unknown",
            "url": "https://example.com/fake-job-for-query-test/fields",
            "score": 80,
            "match_reasons": ["Knows SQL"],
            "missing_skills": ["Spark"],
            "language_fit": "fits",
            "location_note": "Same city.",
        }
    ]


def test_top_matches_order_and_limit(conn):
    first_80 = add_scored_job(conn, "first-80", score=80)
    second_80 = add_scored_job(conn, "second-80", score=80)
    best = add_scored_job(conn, "best", score=95)

    # Highest score first. With equal scores, the lower id comes first.
    assert [match["id"] for match in top_matches(conn, DAY)] == [best, first_80, second_80]
    assert [match["id"] for match in top_matches(conn, DAY, limit=2)] == [best, first_80]


def test_upper_and_lower_case_count_as_one_skill(conn):
    for name, skill in [("a", "sql"), ("b", "SQL"), ("c", "SQL")]:
        add_job(conn, name, required_skills=(skill,))
        add_scored_job(conn, f"scored-{name}", missing_skills=(skill,))

    # The scored jobs also require "SQL", so 6 jobs ask for it.
    assert top_skills(conn, DAY) == [{"skill": "SQL", "job_count": 6}]
    assert top_skill_gaps(conn, DAY) == [{"skill": "SQL", "job_count": 3}]


def test_skill_repeated_in_one_job_counts_once(conn):
    add_job(conn, "repeated", required_skills=("SQL", "sql", "SQL"))
    assert top_skills(conn, DAY) == [{"skill": "SQL", "job_count": 1}]

    add_scored_job(conn, "repeated-gap", missing_skills=("Spark", "spark", "Spark"))
    assert top_skill_gaps(conn, DAY) == [{"skill": "Spark", "job_count": 1}]


def test_skills_order_and_limit(conn):
    add_job(conn, "a", required_skills=("Python", "Excel", "SQL"))
    add_job(conn, "b", required_skills=("SQL",))
    add_scored_job(conn, "c", missing_skills=("Spark", "Git", "Tableau"))
    add_scored_job(conn, "d", missing_skills=("Tableau",))

    # Most jobs first. With equal counts, the order is A to Z.
    assert [row["skill"] for row in top_skills(conn, DAY)] == ["SQL", "Excel", "Python"]
    assert [row["skill"] for row in top_skills(conn, DAY, limit=2)] == ["SQL", "Excel"]
    assert [row["skill"] for row in top_skill_gaps(conn, DAY)] == ["Tableau", "Git", "Spark"]
    assert [row["skill"] for row in top_skill_gaps(conn, DAY, limit=2)] == ["Tableau", "Git"]


def test_period_is_30_days_including_the_day(conn):
    for name, day in [
        ("too-old", DAY - timedelta(days=30)),
        ("first-day", DAY - timedelta(days=29)),
        ("last-day", DAY),
        ("too-new", DAY + timedelta(days=1)),
    ]:
        add_scored_job(conn, name, day, missing_skills=("Spark",))

    assert top_skills(conn, DAY) == [{"skill": "SQL", "job_count": 2}]
    assert top_skill_gaps(conn, DAY) == [{"skill": "Spark", "job_count": 2}]
    # With days=1, only the day itself is counted.
    assert top_skills(conn, DAY, days=1) == [{"skill": "SQL", "job_count": 1}]
