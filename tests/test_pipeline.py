"""Tests for src/pipeline.py. They use fakes only: no API, no real database and no real digest folder."""

import logging
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from tavily.errors import ForbiddenError, UsageLimitExceededError

from src import pipeline
from src.job_agents import extractor, searcher
from src.job_agents.searcher import SearchReport
from src.models import JobPosting

GOOD_TEXT = "a" * extractor.MIN_CHARACTERS


def make_url(name) -> str:
    return f"https://example.com/{name}"


def make_posting(url: str, is_job_post: bool = True) -> JobPosting:
    """Build a fake extracted job."""
    return JobPosting(
        url=url,
        is_job_post=is_job_post,
        title="Fake Data Analyst",
        company="Fake Company",
        city="unknown",
        country="unknown",
        work_mode="unknown",
        seniority="unknown",
        min_years_experience=None,
        languages_required=[],
        languages_nice_to_have=[],
        required_skills=[],
        nice_to_have_skills=[],
        salary_text=None,
        posted_date=None,
        summary="A fake job for the test.",
    )


class FakeConnection:
    """Works in a with block like a real connection, but does nothing."""

    read_only = False

    def __enter__(self):
        return self

    def __exit__(self, *error_info):
        return False


@pytest.fixture
def fakes(monkeypatch, caplog):
    """Replace every service. Tests can change the values and read what happened."""
    caplog.set_level(logging.INFO)
    state = SimpleNamespace(
        found=[make_url(1), make_url(2)],  # URLs the search keeps
        known=set(),        # URLs that are already in the jobs table
        skipped_before=set(),  # URLs that are already in the skipped_urls table
        page_errors={},     # url -> error text of Tavily for this page
        agent_errors={},    # url -> error of the extractor agent
        not_job_posts=set(),
        tavily_errors=[],   # one entry per Tavily call: an error, or None if the call works
        match_error=None,
        failed_scores=0,
        text_failed=False,
        # What happened:
        groups=[], extracted=[], saved=[], skipped={}, seen=[], writes=[], finished=[], traces=[], waits=[],
        match_limits=[], connections=[],
    )

    async def fake_search():
        state.in_trace = bool(state.traces) and state.traces[-1] == "open"
        jobs = [{"url": url} for url in state.found]
        return SearchReport(jobs=jobs, skipped=[], not_judged=[], unknown_links=0)

    def fake_tavily_extract(urls, format, extract_depth, timeout=None):
        state.groups.append((extract_depth, list(urls)))
        error = state.tavily_errors.pop(0) if state.tavily_errors else None
        if error:
            raise error
        return {
            "results": [{"url": url, "raw_content": GOOD_TEXT} for url in urls if url not in state.page_errors],
            "failed_results": [
                {"url": url, "error": state.page_errors[url]} for url in urls if url in state.page_errors
            ],
        }

    async def fake_extract_details(url, page_text):
        state.extracted.append(url)
        if url in state.agent_errors:
            raise state.agent_errors[url]
        return make_posting(url, url not in state.not_job_posts)

    async def fake_score(limit, counts):
        state.writes.append("scores")
        state.match_limits.append(limit)
        counts.update(scored=2, failed=state.failed_scores)
        if state.match_error:
            raise state.match_error
        return counts

    async def fake_digest(day):
        state.writes.append("digest")
        return Path("fake_digest.md"), state.text_failed

    def fake_connection():
        state.connections.append(FakeConnection())
        return state.connections[-1]

    def fake_start_run(conn):
        state.writes.append("run row")
        return 7

    def fake_save_jobs(conn, jobs):
        state.writes.append("jobs")
        state.saved.append([job.url for job in jobs])
        return {"new": len(jobs), "known": 0}

    def fake_save_skipped_urls(conn, reasons):
        if reasons:
            state.writes.append("skipped urls")
        state.skipped |= reasons

    def fake_update_last_seen(conn, urls):
        state.writes.append("last seen")
        state.seen += urls

    @contextmanager
    def fake_trace(name):
        state.trace_name = name
        state.traces.append("open")
        yield
        state.traces.append("closed")

    monkeypatch.setenv("OPENAI_API_KEY", "fake-key")
    monkeypatch.setenv("TAVILY_API_KEY", "fake-key")
    monkeypatch.setattr(pipeline, "load_dotenv", lambda path: None)
    monkeypatch.setattr(pipeline, "set_up_logging", lambda: None)
    monkeypatch.setattr(pipeline, "trace", fake_trace)
    monkeypatch.setattr(pipeline, "flush_traces", lambda: None)
    monkeypatch.setattr(pipeline, "search_jobs", fake_search)
    monkeypatch.setattr(pipeline, "extract_details", fake_extract_details)
    monkeypatch.setattr(pipeline, "score_new_jobs", fake_score)
    monkeypatch.setattr(pipeline, "create_digest", fake_digest)
    monkeypatch.setattr(pipeline, "get_connection", fake_connection)
    monkeypatch.setattr(pipeline, "create_tables", lambda conn: state.writes.append("tables"))
    monkeypatch.setattr(pipeline, "find_known_urls", lambda conn, urls: state.known & set(urls))
    monkeypatch.setattr(pipeline, "find_skipped_urls", lambda conn, urls: state.skipped_before & set(urls))
    monkeypatch.setattr(pipeline, "save_skipped_urls", fake_save_skipped_urls)
    monkeypatch.setattr(pipeline, "update_last_seen", fake_update_last_seen)
    monkeypatch.setattr(pipeline, "save_jobs", fake_save_jobs)
    monkeypatch.setattr(pipeline, "start_run", fake_start_run)
    monkeypatch.setattr(
        pipeline, "finish_run", lambda conn, run_id, status, **counts: state.finished.append((run_id, status, counts))
    )
    # The real fetch_pages and the real retry run here, only Tavily and the wait are fake.
    monkeypatch.setattr(extractor, "get_tavily_client", lambda: SimpleNamespace(extract=fake_tavily_extract))
    monkeypatch.setattr(searcher, "time", SimpleNamespace(sleep=state.waits.append))
    return state


def test_good_run_is_a_success(fakes):
    assert pipeline.main([]) == 0

    assert fakes.writes == ["tables", "run row", "jobs", "scores", "digest"]
    counts = {"jobs_found": 2, "jobs_new": 2, "jobs_scored": 2, "errors": 0}
    assert fakes.finished == [(7, "success", counts)]
    assert fakes.match_limits == [20]


def test_everything_is_in_one_trace(fakes):
    pipeline.main([])
    assert fakes.trace_name == "job-market-daily"
    assert fakes.traces == ["open", "closed"]
    assert fakes.in_trace


def test_known_jobs_are_not_extracted(fakes):
    fakes.known = {make_url(1)}
    assert pipeline.main([]) == 0
    assert fakes.extracted == [make_url(2)]
    assert fakes.seen == [make_url(1)]


def test_limit_counts_only_new_jobs(fakes):
    fakes.found = [make_url(number) for number in range(10)]
    fakes.known = {make_url(0), make_url(1)}
    assert pipeline.main(["--limit", "3"]) == 0
    assert fakes.extracted == [make_url(2), make_url(3), make_url(4)]
    assert fakes.match_limits == [3]


def test_skipped_url_is_not_fetched_and_takes_no_place_in_the_limit(fakes, caplog):
    fakes.found = [make_url(number) for number in range(5)]
    fakes.known = {make_url(0)}
    fakes.skipped_before = {make_url(1), make_url(2)}
    assert pipeline.main(["--limit", "2"]) == 0
    assert fakes.groups == [("basic", [make_url(3), make_url(4)])]
    assert fakes.seen == [make_url(0)]
    assert "1 known, 2 skipped before, 2 new, 2 selected" in caplog.text


@pytest.mark.parametrize("limit", ["0", "-1", "many"])
def test_wrong_limit_is_refused(fakes, limit):
    with pytest.raises(SystemExit):
        pipeline.main(["--limit", limit])
    assert fakes.writes == []


def test_pages_are_fetched_and_saved_in_groups_of_5(fakes):
    fakes.found = [make_url(number) for number in range(7)]
    pipeline.main([])
    assert fakes.groups == [("basic", fakes.found[:5]), ("basic", fakes.found[5:])]
    assert fakes.saved == [fakes.found[:5], fakes.found[5:]]


def test_one_bad_page_does_not_stop_the_run(fakes):
    fakes.page_errors = {make_url(1): "Fake problem"}
    assert pipeline.main([]) == 0
    assert fakes.saved == [[make_url(2)]]
    run_id, status, counts = fakes.finished[0]
    assert (status, counts["errors"]) == ("partial", 1)


def test_one_failed_agent_call_does_not_stop_the_run(fakes, caplog):
    fakes.agent_errors = {make_url(1): RuntimeError("Private details")}
    assert pipeline.main([]) == 0
    assert fakes.saved == [[make_url(2)]]
    assert fakes.finished[0][1] == "partial"
    assert f"FAILED: {make_url(1)} (RuntimeError)" in caplog.messages
    assert "Private details" not in caplog.text


def test_closed_pages_and_other_pages_are_not_errors(fakes, caplog):
    fakes.found = [make_url(1), make_url(2), make_url(3)]
    fakes.page_errors = {make_url(1): "404 Not Found"}
    fakes.not_job_posts = {make_url(2)}
    assert pipeline.main([]) == 0
    assert fakes.saved == [[make_url(3)]]
    assert fakes.skipped == {make_url(1): "closed", make_url(2): "not_a_job_post"}
    assert fakes.finished[0][1] == "success"
    assert f"CLOSED: {make_url(1)}" in caplog.messages
    assert f"NOT A JOB POST: {make_url(2)}" in caplog.messages


def test_pages_with_other_problems_are_not_remembered(fakes):
    fakes.page_errors = {make_url(1): "Fake problem"}
    fakes.agent_errors = {make_url(2): RuntimeError("fake")}
    assert pipeline.main([]) == 0
    assert fakes.skipped == {}


def test_group_without_open_jobs_still_saves_its_skipped_urls(fakes):
    fakes.page_errors = {url: "404 Not Found" for url in fakes.found}
    assert pipeline.main([]) == 0
    assert fakes.skipped == {url: "closed" for url in fakes.found}


@pytest.mark.parametrize("change", [{"failed_scores": 1}, {"text_failed": True}])
def test_failed_score_or_digest_text_makes_the_run_partial(fakes, change):
    vars(fakes).update(change)
    assert pipeline.main([]) == 0
    assert fakes.finished[0][1] == "partial"


def test_no_tavily_credits_stops_the_run_and_keeps_finished_jobs(fakes, caplog):
    fakes.found = [make_url(number) for number in range(7)]
    fakes.tavily_errors = [None, ForbiddenError("fake")]  # the second group fails
    assert pipeline.main([]) == 1

    assert fakes.saved == [fakes.found[:5]]
    assert fakes.waits == []
    assert "scores" not in fakes.writes and "digest" not in fakes.writes
    run_id, status, counts = fakes.finished[0]
    assert (run_id, status, counts["jobs_new"]) == (7, "failed", 5)
    assert "no credits left" in caplog.text


def test_too_many_requests_is_tried_once_more(fakes):
    fakes.tavily_errors = [UsageLimitExceededError("fake")]
    assert pipeline.main([]) == 0
    assert fakes.waits == [5]
    assert fakes.finished[0][1] == "success"


def test_too_many_requests_twice_stops_the_run(fakes):
    fakes.tavily_errors = [UsageLimitExceededError("fake"), UsageLimitExceededError("fake")]
    assert pipeline.main([]) == 1
    assert fakes.waits == [5]
    assert fakes.finished[0][1] == "failed"


def test_service_error_inside_a_group_keeps_the_finished_work(fakes):
    fakes.found = [make_url(1), make_url(2), make_url(3)]
    fakes.page_errors = {make_url(3): "404 Not Found"}
    fakes.agent_errors = {make_url(2): psycopg.OperationalError("fake")}
    assert pipeline.main([]) == 1
    assert fakes.saved == [[make_url(1)]]
    assert fakes.skipped == {make_url(3): "closed"}


def test_error_while_matching_keeps_the_number_of_scores(fakes):
    fakes.match_error = psycopg.OperationalError("fake")
    assert pipeline.main([]) == 1
    run_id, status, counts = fakes.finished[0]
    assert (status, counts["jobs_scored"]) == ("failed", 2)


def test_ctrl_c_is_recorded_as_failed(fakes):
    fakes.agent_errors = {make_url(1): KeyboardInterrupt()}
    assert pipeline.main([]) == 1
    assert fakes.finished[0][1] == "failed"


def test_missing_key_is_a_clear_error(fakes, monkeypatch, caplog):
    monkeypatch.delenv("TAVILY_API_KEY")
    assert pipeline.main([]) == 1
    assert "TAVILY_API_KEY is missing" in caplog.text
    assert fakes.finished[0][1] == "failed"


def test_database_that_is_down_is_a_clear_error(fakes, monkeypatch, caplog):
    def broken_connection():
        raise psycopg.OperationalError("password of fake_user")

    monkeypatch.setattr(pipeline, "get_connection", broken_connection)
    assert pipeline.main([]) == 1
    assert "The database is not reachable" in caplog.text
    assert "fake_user" not in caplog.text
    assert fakes.groups == []


def test_dry_run_writes_nothing(fakes, capsys):
    fakes.found = [make_url(1), make_url(2), make_url(3), make_url(4)]
    fakes.known = {make_url(1)}
    fakes.page_errors = {make_url(3): "404 Not Found"}
    fakes.not_job_posts = {make_url(4)}
    assert pipeline.main(["--dry-run"]) == 0

    assert fakes.writes == []
    assert fakes.finished == []
    assert len(fakes.connections) == 1 and fakes.connections[0].read_only is True
    assert capsys.readouterr().out == f"Fake Data Analyst | Fake Company | {make_url(2)}\n"


def test_dry_run_that_fails_ends_with_1_and_writes_nothing(fakes):
    fakes.tavily_errors = [ForbiddenError("fake")]
    assert pipeline.main(["--dry-run"]) == 1
    assert fakes.writes == [] and fakes.finished == []
