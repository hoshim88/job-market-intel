"""The Job Searcher agent: finds recent job posts on the web and decides which ones to keep."""

import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from agents import Agent, Runner, function_tool
from pydantic import BaseModel
from tavily import TavilyClient

from src.errors import ServiceError, can_retry_tavily, find_service_problem, raise_if_service_error

logger = logging.getLogger(__name__)

ROLES = ["junior data analyst", "data engineer", "data quality analyst", "BI analyst"]

LATVIAN_BOARDS = ["cv.lv", "cvmarket.lv", "visidarbi.lv"]
HIRING_PAGES = [
    "boards.greenhouse.io", "job-boards.greenhouse.io", "jobs.lever.co",
    "jobs.eu.lever.co", "jobs.ashbyhq.com", "apply.workable.com",
]

# If you add or rename a market, also update MarketName below.
MARKETS = {
    "latvia": {
        "search_words": "Riga Latvia",
        "country": "latvia",
        "domains": LATVIAN_BOARDS + HIRING_PAGES,
    },
    "remote_europe": {
        "search_words": "remote Europe",
        "country": None,
        "domains": HIRING_PAGES,
    },
}

MODEL = "gpt-6.1-terra"
TIME_RANGE = "month"       # Tavily accepts: "day", "week", "month", "year"
RESULTS_PER_SEARCH = 10    # Tavily allows up to 20
SNIPPET_LENGTH = 300       # characters of page text to keep per result
RETRY_WAIT_SECONDS = 5     # how long to wait before the second try of a Tavily call

MarketName = Literal["latvia", "remote_europe"]

# The tool writes to these lists during a run. search_jobs empties them first, so run only one search at a time.
raw_results = []    # our own copy of everything Tavily returned
searches = []       # (query, market) of every search
search_errors = []  # one line for every search that failed
service_errors = []  # the errors that mean Tavily itself is down

INSTRUCTIONS = """
You find recent job posts on the web.

Searching:
- Call tavily_search exactly once for every combination of role and market you are given.
- Build each query from the role followed by the market's search words.
- Do not make any extra searches, even if a search returns little or fails.

Judge every result by its title, URL and snippet together. Titles can be vague, such as "Jobs at X",
even when the page is one single job.

KEEP a result when all of these are true:
- The page is for one single job.
- The job is in data analysis, data engineering, data quality or business intelligence (BI). Any seniority is fine.
- The job is in Latvia, or it is remote and possible from Europe. If the location is unclear, keep it.

SKIP a result when any of these is true:
- It is a search page or a list of jobs.
- It is an article, a course or a freelancer profile.
- The job is unrelated, for example sales, finance or accounting.
- The job is clearly limited to a place outside Europe.
- Language: the job description itself is not written in English. This is the only language reason to skip.
  Do not skip a job because of a language requirement.

Answering:
- Return one decision for every unique URL the tool returned. Judge each URL exactly once and do not leave any out,
  including the ones you skip. If a URL came back from several searches, judge it once.
- Copy each url exactly as the tool returned it. Never invent or change a url.
- decision: "keep" or "skip", following the rules above.
- reason: at most 12 words. Name the rule and the fact that decided it, for example "Search page, not one single job".
- role: the requested role that the job matches best. For a skipped URL, use the role you searched for.
- market: the market whose search returned the URL.
"""


class Decision(BaseModel):
    url: str
    decision: Literal["keep", "skip"]
    reason: str
    role: str
    market: MarketName


class SearchResults(BaseModel):
    decisions: list[Decision]


@dataclass
class SearchReport:
    """The result of one search run. Every URL from Tavily is in jobs, skipped or not_judged."""

    jobs: list[dict]        # the kept jobs
    skipped: list[dict]     # with the agent's reason
    not_judged: list[dict]  # URLs the agent forgot
    unknown_links: int      # decisions about links that Tavily never returned
    searches: list[tuple[str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def get_tavily_client() -> TavilyClient:
    """Create the Tavily client. Creating it does not call the API."""
    # Without a key, TavilyClient gives no error but switches to a keyless mode, so check it here.
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        raise ServiceError("TAVILY_API_KEY is missing. Add it to the .env file.")
    return TavilyClient(api_key=api_key)


def call_tavily(function: Callable[..., dict], **settings) -> dict:
    """Call Tavily. If the problem may be short, such as a lost connection, wait and try once more."""
    try:
        return function(**settings)
    except Exception as error:
        if not can_retry_tavily(error):
            raise
        logger.warning("Tavily call failed (%s), trying once more", type(error).__name__)
    time.sleep(RETRY_WAIT_SECONDS)
    return function(**settings)


@function_tool
def tavily_search(query: str, market: MarketName) -> list[dict]:
    """Search the web for recent job posts.

    Args:
        query: The role followed by the market's search words, for example "data engineer Riga Latvia".
        market: The market to search in.
    """
    if service_errors:
        raise service_errors[0]  # Tavily is down, so do not wait for it again in every search

    settings = MARKETS[market]
    searches.append((query, market))
    tavily = get_tavily_client()
    try:
        response = call_tavily(
            tavily.search,
            query=query,
            topic="general",
            search_depth="basic",
            time_range=TIME_RANGE,
            max_results=RESULTS_PER_SEARCH,
            country=settings["country"],
            include_domains=settings["domains"],
            language="en",
            include_published_date=True,
        )
    except Exception as error:
        search_errors.append(f"{query}: {error}")
        logger.warning("FAILED: one search (%s)", type(error).__name__)
        if find_service_problem(error):
            service_errors.append(error)
        raise  # the SDK then tells the agent that this search failed

    results = [
        {
            "title": item["title"],
            "url": item["url"],
            "snippet": (item.get("content") or "")[:SNIPPET_LENGTH],
            "published_date": item.get("published_date"),
        }
        for item in response["results"]
    ]
    raw_results.extend(results)
    return results


job_searcher = Agent(
    name="Job Searcher",
    model=MODEL,
    instructions=INSTRUCTIONS,
    tools=[tavily_search],
    output_type=SearchResults,
)


def clean_url(url: str) -> str:
    """Return the url without tracking tags, #fragment, trailing slash or final /apply."""
    parts = urlsplit(url.strip())
    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
              if not k.lower().startswith(("utm_", "lever-source"))]
    path = parts.path.rstrip("/").removesuffix("/apply")
    return urlunsplit((parts.scheme, parts.netloc.lower(), path, urlencode(params), ""))


def sort_results(decisions: list[Decision], results: list[dict]) -> SearchReport:
    """Remove duplicates, check the agent's links and sort every URL into kept, skipped or not judged."""
    found = {clean_url(item["url"]): item for item in results}

    judged = {}  # a dictionary cannot hold the same key twice, so duplicates disappear
    unknown_links = 0
    for decision in decisions:
        key = clean_url(decision.url)
        if key not in found:
            unknown_links += 1
        elif key not in judged or decision.decision == "keep":
            judged[key] = decision

    jobs = [
        {**found[key], "url": key, "role": decision.role, "market": decision.market}
        for key, decision in judged.items()
        if decision.decision == "keep"
    ]
    skipped = [
        {**found[key], "reason": decision.reason}
        for key, decision in judged.items()
        if decision.decision == "skip"
    ]
    not_judged = [item for key, item in found.items() if key not in judged]
    return SearchReport(jobs=jobs, skipped=skipped, not_judged=not_judged, unknown_links=unknown_links)


async def search_jobs() -> SearchReport:
    """Let the agent search every role in every market, and return the sorted results.

    Raises ServiceError if Tavily or OpenAI is down, or if no search worked.
    """
    get_tavily_client()  # stop here if the key is missing, before the agent starts

    # Start clean, so a second call does not mix two runs.
    raw_results.clear()
    searches.clear()
    search_errors.clear()
    service_errors.clear()

    market_lines = "\n".join(f'- {name}: search words "{market["search_words"]}"' for name, market in MARKETS.items())
    task = f"Find recent job posts.\nRoles: {', '.join(ROLES)}\nMarkets:\n{market_lines}"

    # max_turns is a safety stop, so a confused agent cannot loop forever.
    try:
        run = await Runner.run(job_searcher, task, max_turns=20)
    except Exception as error:
        raise_if_service_error(error)
        raise

    # The SDK hides errors of the tool from us, so check our own lists.
    if service_errors:
        raise_if_service_error(service_errors[0])
    if len(search_errors) == len(searches):  # also true if the agent made no search at all
        raise ServiceError("No search worked")

    report = sort_results(run.final_output.decisions, raw_results)
    report.searches = list(searches)  # copies, because the next run empties the original lists
    report.errors = list(search_errors)
    return report
