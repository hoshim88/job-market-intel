"""Tests for src/job_agents/extractor.py. They use fakes only: no Tavily and no OpenAI."""

import asyncio
from types import SimpleNamespace

import pytest

from src.job_agents import extractor
from src.models import JobDetails

URL = "https://example.com/fake-job"
GOOD_TEXT = "a" * extractor.MIN_CHARACTERS
WEAK_TEXT = "a" * (extractor.MIN_CHARACTERS - 1)


def make_details(is_job_post: bool = True) -> JobDetails:
    """Build a fake answer of the agent. It has no url field."""
    return JobDetails(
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
        required_skills=["SQL"],
        nice_to_have_skills=[],
        salary_text=None,
        posted_date=None,
        summary="A fake job for the test.",
    )


def page(text: str, url: str = URL) -> dict:
    """Build a fake Tavily answer with one page."""
    return {"results": [{"url": url, "raw_content": text}], "failed_results": []}


def failure(error: str) -> dict:
    """Build a fake Tavily answer for a page that failed."""
    return {"results": [], "failed_results": [{"url": URL, "error": error}]}


@pytest.fixture
def fakes(monkeypatch):
    """Replace Tavily and the agent run. Tests can change the values."""
    state = SimpleNamespace(
        answers={"basic": page(GOOD_TEXT), "advanced": page(GOOD_TEXT)},
        details=make_details(),
        agent_error=None,
        tavily_calls=[],
        prompts=[],
    )

    def fake_extract(urls, format, extract_depth, timeout=None):
        state.tavily_calls.append((extract_depth, urls))
        return state.answers[extract_depth]

    async def fake_run(agent, prompt):
        state.prompts.append(prompt)
        if state.agent_error:
            raise state.agent_error
        return SimpleNamespace(final_output=state.details)

    monkeypatch.setattr(extractor, "get_tavily_client", lambda: SimpleNamespace(extract=fake_extract))
    monkeypatch.setattr(extractor, "Runner", SimpleNamespace(run=fake_run))
    return state


def test_python_sets_the_url(fakes):
    posting = asyncio.run(extractor.extract_job(URL))

    assert posting.url == URL
    assert posting.title == "Fake Data Analyst"
    assert GOOD_TEXT in fakes.prompts[0]
    # A good page does not need advanced.
    assert fakes.tavily_calls == [("basic", [URL])]


def test_weak_page_uses_advanced(fakes):
    fakes.answers["basic"] = page(WEAK_TEXT)

    posting = asyncio.run(extractor.extract_job(URL))

    assert posting.url == URL
    assert fakes.tavily_calls == [("basic", [URL]), ("advanced", [URL])]


def test_only_the_weak_pages_use_advanced(fakes):
    other_url = "https://example.com/weak-job"
    fakes.answers["basic"]["results"] += page(WEAK_TEXT, other_url)["results"]
    fakes.answers["advanced"] = page(GOOD_TEXT, other_url)

    _, sources, failed_pages = extractor.fetch_pages([URL, other_url])

    assert sources == {URL: "basic", other_url: "advanced"}
    assert failed_pages == {}
    assert fakes.tavily_calls[1] == ("advanced", [other_url])


def test_links_and_images_do_not_count_as_text():
    text = "Job text [![logo](https://example.com/a.png)](https://example.com) [menu](https://example.com/menu)"
    assert extractor.real_text_length(text) == len("Job text")


def test_closed_page_is_reported(fakes):
    fakes.answers = {"basic": failure("404 Not Found"), "advanced": failure("404 Not Found")}

    with pytest.raises(extractor.PageClosedError, match="404"):
        asyncio.run(extractor.extract_job(URL))
    assert fakes.prompts == []  # the agent did not run


def test_unreadable_page_is_reported(fakes):
    fakes.answers = {"basic": page(WEAK_TEXT), "advanced": page(WEAK_TEXT)}

    with pytest.raises(extractor.PageUnreadableError, match="Only 1499 characters"):
        asyncio.run(extractor.extract_job(URL))
    assert fakes.prompts == []


def test_page_that_is_not_a_job_post_is_reported(fakes):
    fakes.details = make_details(is_job_post=False)

    with pytest.raises(extractor.NotAJobPostError):
        asyncio.run(extractor.extract_job(URL))


def test_agent_error_is_passed_on(fakes):
    fakes.agent_error = RuntimeError("Fake OpenAI problem")

    with pytest.raises(RuntimeError, match="Fake OpenAI problem"):
        asyncio.run(extractor.extract_job(URL))


def test_closed_page_stays_closed_if_advanced_gives_another_error(fakes):
    fakes.answers = {"basic": failure("404 Not Found"), "advanced": failure("Fake other problem")}
    with pytest.raises(extractor.PageClosedError):
        asyncio.run(extractor.extract_job(URL))


def test_closed_page_stays_closed_if_advanced_gives_weak_text(fakes):
    fakes.answers = {"basic": failure("404 Not Found"), "advanced": page(WEAK_TEXT)}
    with pytest.raises(extractor.PageClosedError):
        asyncio.run(extractor.extract_job(URL))


def test_good_text_from_advanced_wins_over_a_404(fakes):
    fakes.answers["basic"] = failure("404 Not Found")
    assert asyncio.run(extractor.extract_job(URL)).url == URL


@pytest.mark.parametrize("reason", ["404 Not Found", "Error 404", "HTTP error (404).", f"404 for {URL}"])
def test_real_404_counts_as_closed(reason):
    assert extractor.is_closed(reason)


@pytest.mark.parametrize("reason", [
    "Failed to fetch https://example.com/404",
    "Failed to fetch https://example.com/jobs?id=404 in time",
    "Failed to fetch example.com/jobs/404",
    "Job 14045 failed",
    "Job job-404 failed",
])
def test_404_in_a_job_id_or_url_does_not_count_as_closed(reason):
    assert not extractor.is_closed(reason)
