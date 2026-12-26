"""Tests for src/job_agents/writer.py. They use fakes only: no API, no real database and no real digest folder."""

import asyncio
import json
from datetime import date
from types import SimpleNamespace

import pytest

from src.job_agents import writer
from src.models import DigestText, WhyLine

DAY = date(2000, 6, 30)


class FakeConnection:
    """Works in a with block like a real connection, but does nothing."""

    def __enter__(self):
        return self

    def __exit__(self, *error_info):
        return False


def make_match(job_id: int = 1, **changes) -> dict:
    """Build a fake row of top_matches. Pass a field by name to change it."""
    fields = {
        "id": job_id,
        "title": f"Fake Analyst {job_id}",
        "company": "Fake Company",
        "city": "Fake City",
        "country": "Fake Country",
        "work_mode": "hybrid",
        "url": f"https://example.com/job-{job_id}",
        "score": 78,
        "match_reasons": [f"First reason {job_id}", "Second reason"],
        "missing_skills": ["Spark"],
        "language_fit": "fits",
        "location_note": "Secret location note.",
    }
    return fields | changes


def make_text(*why_lines: tuple[int, str], tip: str = "Build a small Spark project.") -> DigestText:
    """Build a fake answer of the agent from (job_id, why) pairs."""
    return DigestText(why_lines=[WhyLine(job_id=job_id, why=why) for job_id, why in why_lines], tip=tip)


def render(**changes) -> str:
    """Render a fake digest. Pass an argument by name to change it."""
    arguments = {
        "day": DAY,
        "new_jobs": 12,
        "good_matches": 3,
        "matches": [make_match()],
        "skills": [{"skill": "SQL", "job_count": 8}],
        "gaps": [{"skill": "Spark", "job_count": 4}],
        "text": make_text((1, "It fits your SQL work.")),
    }
    return writer.render_digest(**(arguments | changes))


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    """Replace the database, the digest folder and the API. Tests can change the values."""
    state = SimpleNamespace(
        matches=[make_match()],
        gaps=[{"skill": "Spark", "job_count": 4}],
        answer=make_text((1, "It fits your SQL work.")),
        error=None,
        calls=[],
        folder=tmp_path / "digests",
    )

    async def fake_run(agent, prompt, run_config):
        state.calls.append((agent, prompt, run_config))
        if state.error:
            raise state.error
        return SimpleNamespace(final_output=state.answer)

    monkeypatch.setattr(writer, "Runner", SimpleNamespace(run=fake_run))
    monkeypatch.setattr(writer, "DIGEST_DIR", state.folder)
    monkeypatch.setattr(writer, "get_connection", FakeConnection)
    monkeypatch.setattr(writer, "count_new_jobs", lambda conn, day: 12)
    monkeypatch.setattr(writer, "count_good_matches", lambda conn, day: 3)
    monkeypatch.setattr(writer, "top_matches", lambda conn, day: state.matches)
    monkeypatch.setattr(writer, "top_skills", lambda conn, day, days: [{"skill": "SQL", "job_count": 8}])
    monkeypatch.setattr(writer, "top_skill_gaps", lambda conn, day, days: state.gaps)
    return state


def test_numbers_and_links_come_from_the_query_data():
    digest = render()

    assert "# Job digest, 2000-06-30" in digest
    assert "12 new jobs, 3 good matches (70+)." in digest
    assert "### 1. [Fake Analyst 1](https://example.com/job-1)" in digest
    assert "Fake Company, Fake City | Score 78" in digest
    assert "- **Why:** It fits your SQL work." in digest
    assert "- SQL: 8 jobs" in digest
    assert "Most common gap: Spark, missing in 4 matching jobs." in digest


def test_missing_or_empty_why_line_uses_the_first_match_reason():
    matches = [make_match(1), make_match(2), make_match(3)]
    digest = render(matches=matches, text=make_text((1, "Agent sentence."), (2, "  ")))

    assert "- **Why:** Agent sentence." in digest
    assert "- **Why:** First reason 2" in digest
    assert "- **Why:** First reason 3" in digest


def test_job_without_a_match_reason_still_works():
    assert "- **Why:** No reason was saved." in render(matches=[make_match(match_reasons=[])], text=None)


def test_unknown_job_id_is_ignored():
    digest = render(text=make_text((999, "Invented job."), (1, "Real job.")))

    assert "Invented job" not in digest
    assert "999" not in digest
    assert "- **Why:** Real job." in digest


def test_place_uses_the_country_if_the_city_is_unknown():
    assert "Fake Company, Fake Country | Score" in render(matches=[make_match(city="unknown")])
    nowhere = make_match(city="unknown", country="unknown")
    assert "Fake Company, Location unknown | Score" in render(matches=[nowhere])


def test_language_is_shown_only_if_it_does_not_clearly_fit():
    assert "Language:" not in render()
    digest = render(matches=[make_match(location_note="Another city", language_fit="check")])
    assert "- **Check first:** Another city. Language: check." in digest


def test_skills_found_in_only_one_job_are_not_shown():
    digest = render(skills=[{"skill": "SQL", "job_count": 2}, {"skill": "Excel", "job_count": 1}])
    assert "- SQL: 2 jobs" in digest
    assert "Excel" not in digest

    digest = render(skills=[{"skill": "Excel", "job_count": 1}])
    assert "No skill appears in 2 or more jobs yet." in digest


def test_gap_in_one_job_is_called_early_data():
    digest = render(gaps=[{"skill": "Spark", "job_count": 1}])
    assert "Most common gap: Spark, missing in 1 matching job. This is early data." in digest
    assert "early data" not in render()


def test_no_gaps_means_no_tip_section():
    digest = render(gaps=[])
    assert "## Tip" not in digest
    assert "Build a small Spark project." not in digest


def test_special_characters_do_not_break_the_link():
    match = make_match(title="Analyst [m/f]\n(Berlin)", url="https://example.com/job_(1)?a=b%20c")
    digest = render(matches=[match])
    assert r"[Analyst \[m/f\] (Berlin)](https://example.com/job_%281%29?a=b%20c)" in digest


def test_agent_gets_only_the_allowed_data_and_privacy_settings(fakes):
    asyncio.run(writer.write_digest(DAY))

    agent, prompt, run_config = fakes.calls[0]
    data = json.loads(prompt.split("<data>")[1].split("</data>")[0])
    assert data == {
        "jobs": [
            {
                "job_id": 1,
                "title": "Fake Analyst 1",
                "company": "Fake Company",
                "match_reasons": ["First reason 1", "Second reason"],
                "missing_skills": ["Spark"],
            }
        ],
        "skill_gaps": ["Spark"],
    }
    assert "Secret location note" not in prompt

    assert agent.name == "Digest Writer"
    assert agent.model == "gpt-6.1-terra"
    assert agent.model_settings.store is False
    assert run_config.trace_include_sensitive_data is False


def test_second_run_replaces_the_file(fakes):
    first_path = asyncio.run(writer.write_digest(DAY))
    fakes.answer = make_text((1, "A new sentence."))
    second_path = asyncio.run(writer.write_digest(DAY))

    assert first_path == second_path == fakes.folder / "digest_2000-06-30.md"
    assert list(fakes.folder.iterdir()) == [second_path]
    digest = second_path.read_text(encoding="utf-8")
    assert "A new sentence." in digest
    assert "It fits your SQL work." not in digest


def test_day_without_matches_does_not_call_the_agent(fakes):
    fakes.matches = []
    path = asyncio.run(writer.write_digest(DAY))

    assert fakes.calls == []
    digest = path.read_text(encoding="utf-8")
    assert "No matches for this day." in digest
    assert "- SQL: 8 jobs" in digest
    assert "## Tip" not in digest


def test_failed_agent_still_saves_the_digest(fakes, caplog):
    fakes.matches = [make_match(1), make_match(2)]
    fakes.error = RuntimeError("Private details from the prompt")
    path, text_failed = asyncio.run(writer.create_digest(DAY))

    assert text_failed is True

    assert len(fakes.calls) == 1
    digest = path.read_text(encoding="utf-8")
    assert "- **Why:** First reason 1" in digest
    assert "- **Why:** First reason 2" in digest
    # The agent's tip is gone, but the line from Python is still there.
    assert "## Tip\n\nMost common gap: Spark, missing in 4 matching jobs." in digest

    # Only the error type is shown, never the message.
    assert "FAILED: digest text (RuntimeError)" in caplog.messages
    assert "Private details" not in caplog.text + digest
