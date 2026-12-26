"""Runs every step in order: search, skip known jobs, extract, save, match and write the digest.

Run it with: python -m src.pipeline [--limit N] [--dry-run]

Plain Python controls the order, not agent handoffs. The order is always the same, so there is nothing
for an AI to decide. Python cannot skip or repeat a step, costs no tokens and is easy to test.
"""

import argparse
import asyncio
import logging
import os
import sys
import time
from dataclasses import dataclass
from datetime import date

import psycopg
from agents import flush_traces, trace
from dotenv import load_dotenv

from src.db import (
    PROJECT_ROOT,
    create_tables,
    find_known_urls,
    find_skipped_urls,
    finish_run,
    get_connection,
    save_jobs,
    save_skipped_urls,
    start_run,
    update_last_seen,
)
from src.errors import ServiceError, find_service_problem, raise_if_service_error
from src.job_agents.extractor import extract_details, fetch_pages, is_closed
from src.job_agents.matcher import score_new_jobs
from src.job_agents.searcher import MARKETS, ROLES, search_jobs
from src.job_agents.writer import create_digest
from src.models import JobPosting

# With "python -m", __name__ is "__main__", so write the real name here.
logger = logging.getLogger("src.pipeline")

TRACE_NAME = "job-market-daily"
DEFAULT_LIMIT = 20
GROUP_SIZE = 5  # Tavily counts 5 good basic pages as 1 credit


@dataclass
class RunState:
    """What happened so far. It is filled in step by step, so a failed run still has its counts."""

    step: str = "start"
    jobs_found: int = 0
    jobs_new: int = 0
    jobs_scored: int = 0
    errors: int = 0
    # Normal things that are not errors:
    closed: int = 0
    not_job_posts: int = 0


def positive_number(text: str) -> int:
    """Turn the text of --limit into a number. argparse shows an error if it is not 1 or more."""
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Read the options from the command line."""
    parser = argparse.ArgumentParser(prog="python -m src.pipeline", description="Run the daily job pipeline.")
    parser.add_argument(
        "--limit", type=positive_number, default=DEFAULT_LIMIT, metavar="N",
        help="the most new jobs to extract, and the most jobs to match (default: %(default)s)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="search and extract only, and save nothing"
    )
    return parser.parse_args(argv)


def set_up_logging() -> None:
    """Show the log lines of our own code."""
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
    our_logger = logging.getLogger("src")
    our_logger.addHandler(handler)
    our_logger.setLevel(logging.INFO)
    # Error messages of the Agents SDK could contain text from a prompt, so do not show them.
    logging.getLogger("openai.agents").setLevel(logging.CRITICAL)


def check_keys() -> None:
    """Stop early if a key is missing. Never show the keys."""
    for name in ("OPENAI_API_KEY", "TAVILY_API_KEY"):
        if not os.getenv(name):
            raise ServiceError(f"{name} is missing. Add it to the .env file.")


def open_database(dry_run: bool) -> psycopg.Connection:
    """Open a connection. In a dry run, PostgreSQL itself refuses every write."""
    conn = get_connection()
    if dry_run:
        conn.read_only = True
    return conn


def seconds_since(started: float) -> str:
    """Return the time since started, for example '12.3 s'."""
    return f"{time.perf_counter() - started:.1f} s"


async def search_step(state: RunState) -> list[str]:
    """Search for jobs and return the URLs of the kept ones."""
    state.step = "search"
    started = time.perf_counter()
    report = await search_jobs()
    state.jobs_found = len(report.jobs)
    state.errors += len(report.errors)
    logger.info(
        "Search: %d of %d searches made, %d failed, %d jobs kept, %d skipped, %d not judged, %s",
        len(report.searches), len(ROLES) * len(MARKETS), len(report.errors), len(report.jobs),
        len(report.skipped), len(report.not_judged), seconds_since(started),
    )
    return [job["url"] for job in report.jobs]


def skip_known_step(urls: list[str], limit: int, dry_run: bool, state: RunState) -> list[str]:
    """Return the new URLs, at most limit. For known jobs, update only last_seen_at.

    URLs that an earlier run found closed or not a job post are removed too.
    """
    state.step = "skip known jobs"
    started = time.perf_counter()
    with open_database(dry_run) as conn:
        known = find_known_urls(conn, urls)
        skipped = find_skipped_urls(conn, urls) - known  # count each URL only once
        if known and not dry_run:
            update_last_seen(conn, list(known))
    new_urls = [url for url in urls if url not in known and url not in skipped]
    selected = new_urls[:limit]
    logger.info(
        "Skip known jobs: %d known, %d skipped before, %d new, %d selected, %s",
        len(known), len(skipped), len(new_urls), len(selected), seconds_since(started),
    )
    return selected


async def extract_group(
    urls: list[str], postings: list[JobPosting], skipped: dict[str, str], state: RunState
) -> None:
    """Extract one group of URLs. One bad page does not stop the others.

    Add every open job to postings, and every closed page or page that is not a job post to skipped.
    Pages with other problems go into neither, so a later run tries them again.
    """
    page_texts, _, failed_pages = fetch_pages(urls)
    for url, reason in failed_pages.items():
        if is_closed(reason):
            skipped[url] = "closed"
            state.closed += 1
            logger.info("CLOSED: %s", url)
        else:
            state.errors += 1
            logger.warning("UNREADABLE: %s", url)

    for url, page_text in page_texts.items():
        try:
            posting = await extract_details(url, page_text)
        except Exception as error:
            raise_if_service_error(error)
            state.errors += 1
            logger.warning("FAILED: %s (%s)", url, type(error).__name__)
            continue
        if posting.is_job_post:
            postings.append(posting)
        else:
            skipped[url] = "not_a_job_post"
            state.not_job_posts += 1
            logger.info("NOT A JOB POST: %s", url)


def save_group(postings: list[JobPosting], skipped: dict[str, str], dry_run: bool, state: RunState) -> None:
    """Save the jobs and the skipped URLs of one group together. In a dry run, only print the jobs."""
    if dry_run:
        for posting in postings:
            print(f"{posting.title} | {posting.company} | {posting.url}")
    elif postings or skipped:
        with get_connection() as conn:
            state.jobs_new += save_jobs(conn, postings)["new"]
            save_skipped_urls(conn, skipped)


async def extract_step(urls: list[str], dry_run: bool, state: RunState) -> None:
    """Extract the jobs in groups and save each group right away."""
    state.step = "extract and save"
    started = time.perf_counter()
    errors_before = state.errors
    extracted = 0
    for start in range(0, len(urls), GROUP_SIZE):
        postings = []
        skipped = {}  # url -> reason
        try:
            await extract_group(urls[start:start + GROUP_SIZE], postings, skipped, state)
        finally:
            # Runs even if a service fails in the middle of a group, so finished work is not lost.
            save_group(postings, skipped, dry_run, state)
            extracted += len(postings)
    logger.info(
        "Extract and save: %d extracted, %d saved as new, %d closed, %d not a job post, %d errors, %s",
        extracted, state.jobs_new, state.closed, state.not_job_posts, state.errors - errors_before,
        seconds_since(started),
    )


async def match_step(limit: int, state: RunState) -> None:
    """Score the jobs that have no score yet."""
    state.step = "match"
    started = time.perf_counter()
    counts = {"scored": 0, "failed": 0}
    try:
        await score_new_jobs(limit=limit, counts=counts)
    finally:
        # Runs even if a service fails, so the scores that were saved are counted.
        state.jobs_scored = counts["scored"]
        state.errors += counts["failed"]
    logger.info("Match: %d scored, %d failed, %s", counts["scored"], counts["failed"], seconds_since(started))


async def digest_step(state: RunState) -> None:
    """Write the digest for today."""
    state.step = "digest"
    started = time.perf_counter()
    path, text_failed = await create_digest(date.today())
    state.errors += int(text_failed)
    logger.info("Digest: saved %s, %d errors, %s", path.name, int(text_failed), seconds_since(started))


async def run_steps(limit: int, dry_run: bool, state: RunState) -> None:
    """Run all steps in order. All agent runs go into one trace."""
    check_keys()
    with trace(TRACE_NAME):
        urls = await search_step(state)
        new_urls = skip_known_step(urls, limit, dry_run, state)
        await extract_step(new_urls, dry_run, state)
        if not dry_run:
            await match_step(limit, state)
            await digest_step(state)


def describe_error(error: BaseException) -> str:
    """Return a clear message for a service error, and only the error type for all others."""
    # Other messages could contain text from a prompt or connection details.
    problem = find_service_problem(error) if isinstance(error, Exception) else None
    return problem or type(error).__name__


def main(argv: list[str] | None = None) -> int:
    """Run the pipeline. Return the exit code: 0 if it finished, 1 if it failed."""
    args = parse_args(argv)
    set_up_logging()
    load_dotenv(PROJECT_ROOT / ".env")

    started = time.perf_counter()
    state = RunState()
    run_id = None
    try:
        if not args.dry_run:
            # The with block commits the row now, so it stays even if the run fails later.
            with get_connection() as conn:
                create_tables(conn)
                run_id = start_run(conn)
        asyncio.run(run_steps(args.limit, args.dry_run, state))
        status = "partial" if state.errors else "success"
    except (Exception, KeyboardInterrupt) as error:  # KeyboardInterrupt is Ctrl+C
        status = "failed"
        state.errors += 1
        logger.error("STOPPED in step '%s': %s", state.step, describe_error(error))

    if run_id is not None:
        try:
            with get_connection() as conn:
                finish_run(
                    conn, run_id, status,
                    jobs_found=state.jobs_found, jobs_new=state.jobs_new,
                    jobs_scored=state.jobs_scored, errors=state.errors,
                )
        except Exception as error:
            status = "failed"
            logger.error("The end of run %s was not saved: %s", run_id, describe_error(error))
    flush_traces()

    logger.info(
        "Run %s: %s, %d found, %d new, %d scored, %d errors, %s",
        "(dry run)" if run_id is None else run_id, status, state.jobs_found, state.jobs_new,
        state.jobs_scored, state.errors, seconds_since(started),
    )
    return 1 if status == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
