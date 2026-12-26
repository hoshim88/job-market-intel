"""Tests for src/job_agents/searcher.py. They use fakes only: no Tavily and no OpenAI."""

import asyncio
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest
import requests
from agents.tool_context import ToolContext
from tavily.errors import ForbiddenError, InvalidAPIKeyError, UsageLimitExceededError

from src.db import PROJECT_ROOT
from src.errors import ServiceError
from src.job_agents import searcher
from src.job_agents.searcher import Decision, SearchResults


def make_result(name: str) -> dict:
    """Build one fake Tavily result."""
    return {"title": f"Fake {name}", "url": f"https://example.com/{name}", "content": "x" * 500}


def decide(name: str, decision: str = "keep") -> Decision:
    """Build one fake decision of the agent."""
    return Decision(
        url=f"https://example.com/{name}",
        decision=decision,
        reason="Fake reason",
        role="data engineer",
        market="latvia",
    )


async def call_tool(query: str, market: str):
    """Call the search tool in the same way as the Agents SDK does."""
    arguments = json.dumps({"query": query, "market": market})
    context = ToolContext(context=None, tool_name="tavily_search", tool_call_id="fake", tool_arguments=arguments)
    return await searcher.tavily_search.on_invoke_tool(context, arguments)


@pytest.fixture
def fakes(monkeypatch):
    """Replace Tavily, the wait and the agent run. Each error in errors makes one Tavily call fail."""
    state = SimpleNamespace(results=[], decisions=[], errors=[], tavily_calls=[], waits=[], agent_runs=0)

    def fake_search(**settings):
        state.tavily_calls.append(settings)
        if state.errors:
            raise state.errors.pop(0)
        return {"results": state.results}

    async def fake_run(agent, task, max_turns):
        state.agent_runs += 1
        await call_tool("data engineer Riga Latvia", "latvia")
        await call_tool("BI analyst remote Europe", "remote_europe")
        return SimpleNamespace(final_output=SearchResults(decisions=state.decisions))

    monkeypatch.setenv("TAVILY_API_KEY", "fake-key")
    monkeypatch.setattr(searcher, "TavilyClient", lambda api_key: SimpleNamespace(search=fake_search))
    monkeypatch.setattr(searcher, "time", SimpleNamespace(sleep=state.waits.append))
    monkeypatch.setattr(searcher, "Runner", SimpleNamespace(run=fake_run))
    return state


def test_url_without_a_decision_is_reported(fakes):
    fakes.results = [make_result("kept"), make_result("skipped"), make_result("forgotten")]
    fakes.decisions = [decide("kept"), decide("skipped", "skip")]

    report = asyncio.run(searcher.search_jobs())

    assert [job["title"] for job in report.jobs] == ["Fake kept"]
    assert [job["title"] for job in report.skipped] == ["Fake skipped"]
    assert [job["title"] for job in report.not_judged] == ["Fake forgotten"]


def test_invented_link_is_dropped(fakes):
    fakes.results = [make_result("real")]
    fakes.decisions = [decide("real"), decide("invented")]

    report = asyncio.run(searcher.search_jobs())

    assert [job["url"] for job in report.jobs] == ["https://example.com/real"]
    assert report.unknown_links == 1


def test_copies_of_one_job_become_one_and_keep_wins(fakes):
    fakes.results = [make_result("job?utm_source=x"), make_result("job/apply")]
    fakes.decisions = [decide("job?utm_source=x"), decide("job/apply", "skip")]

    report = asyncio.run(searcher.search_jobs())

    assert [job["url"] for job in report.jobs] == ["https://example.com/job"]
    assert report.skipped == []
    assert report.not_judged == []


def test_market_settings_are_sent_to_tavily(fakes):
    asyncio.run(searcher.search_jobs())

    settings = fakes.tavily_calls[0]
    assert settings["country"] == "latvia"
    assert settings["include_domains"] == searcher.MARKETS["latvia"]["domains"]
    assert settings["time_range"] == "month"


def test_failed_search_is_reported(fakes):
    fakes.errors = [RuntimeError("Fake Tavily problem")]

    report = asyncio.run(searcher.search_jobs())

    assert len(report.searches) == 2
    assert report.errors == ["data engineer Riga Latvia: Fake Tavily problem"]


def test_second_run_does_not_mix_with_the_first(fakes):
    fakes.results = [make_result("first")]
    first = asyncio.run(searcher.search_jobs())
    fakes.results = [make_result("second")]
    second = asyncio.run(searcher.search_jobs())

    assert [job["title"] for job in second.not_judged] == ["Fake second"]
    # The first report is still complete after the second run.
    assert [job["title"] for job in first.not_judged] == ["Fake first"]
    assert len(first.searches) == len(second.searches) == 2


def test_every_search_failing_stops(fakes):
    fakes.errors = [RuntimeError("Fake problem"), RuntimeError("Fake problem")]
    with pytest.raises(ServiceError, match="No search worked"):
        asyncio.run(searcher.search_jobs())


@pytest.mark.parametrize("error", [InvalidAPIKeyError("fake"), ForbiddenError("fake")])
def test_wrong_key_or_no_credits_stops_without_a_retry(fakes, error):
    fakes.errors = [error]
    with pytest.raises(ServiceError):
        asyncio.run(searcher.search_jobs())
    assert fakes.waits == []
    assert len(fakes.tavily_calls) == 1  # the second search did not call Tavily either


def make_http_error(status_code: int) -> requests.HTTPError:
    """Build the error that Tavily's package raises for other status codes."""
    response = requests.Response()
    response.status_code = status_code
    return requests.HTTPError("fake", response=response)


SHORT_PROBLEMS = [UsageLimitExceededError("fake"), requests.ConnectionError("fake"), make_http_error(500)]


@pytest.mark.parametrize("error", SHORT_PROBLEMS)
def test_short_problem_is_tried_once_more(fakes, error):
    fakes.errors = [error]
    report = asyncio.run(searcher.search_jobs())
    assert report.errors == []
    assert fakes.waits == [5]
    assert len(fakes.tavily_calls) == 3  # one search twice, the other once


@pytest.mark.parametrize("error", SHORT_PROBLEMS)
def test_short_problem_that_comes_back_stops(fakes, error):
    fakes.errors = [error, error]
    with pytest.raises(ServiceError):
        asyncio.run(searcher.search_jobs())
    assert fakes.waits == [5]
    assert len(fakes.tavily_calls) == 2


def test_missing_key_stops_before_the_agent_runs(fakes, monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY")
    with pytest.raises(ServiceError, match="TAVILY_API_KEY is missing"):
        asyncio.run(searcher.search_jobs())
    assert fakes.agent_runs == 0


def test_import_works_without_keys_and_without_internet():
    # A new Python process, so the files are really imported again. Any network connection raises an error.
    code = (
        "import socket\n"
        "def blocked(*args, **kwargs): raise RuntimeError('network used')\n"
        "socket.socket.connect = blocked\n"
        "socket.getaddrinfo = blocked\n"
        "import src.job_agents.searcher, src.job_agents.extractor\n"
    )
    env = {name: value for name, value in os.environ.items() if name not in ("OPENAI_API_KEY", "TAVILY_API_KEY")}
    result = subprocess.run([sys.executable, "-c", code], cwd=PROJECT_ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
