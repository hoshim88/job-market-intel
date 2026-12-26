"""The shapes of the job data that the pipeline steps pass to each other."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class JobDetails(BaseModel):
    """The fields the AI fills in from the text of one job page."""

    is_job_post: bool = Field(description="True only if the page is one single open job")
    title: str
    company: str
    city: str = Field(
        description=(
            "The city of the job. If the post lists several cities, include all of them in the order of the post, "
            "separated by ', '. If the post names no city, write 'unknown'."
        )
    )
    country: str = Field(
        description=(
            "The country of the job. If the post lists several countries, include all of them in the order of the post, "
            "separated by ', '. If the post gives a well-known city without a country, fill in the country of that city. "
            "Do this for every listed city, and write each country only once. Otherwise write 'unknown'."
        )
    )
    work_mode: Literal["onsite", "hybrid", "remote", "unknown"] = Field(
        description=(
            "'remote' if the post says the job is remote, also when it offers hybrid as another option. "
            "'hybrid' if the job mixes office and home. 'onsite' if the post says office only. "
            "If the post does not say, 'unknown'. An office address alone does not mean 'onsite'."
        )
    )
    seniority: Literal["junior", "mid", "senior", "unknown"] = Field(
        description=(
            "Use only words in the title or text that describe the level of this job. "
            "junior, entry-level, graduate or intern = 'junior'. mid-level = 'mid'. "
            "senior, lead, staff or principal = 'senior'. "
            "Never work it out from years of experience. Otherwise 'unknown'."
        )
    )
    min_years_experience: int | None = Field(
        description=(
            "The lowest number of years of experience written in the post: '5+ years' = 5, '2-4 years' = 2. "
            "Never 0 unless the post writes 0, for example '0-1 years'. If the post writes no number, leave it empty."
        )
    )
    languages_required: list[str] = Field(description="Human languages the post says are required")
    languages_nice_to_have: list[str] = Field(description="Human languages the post says are a plus")
    required_skills: list[str]
    nice_to_have_skills: list[str]
    salary_text: str | None = Field(description="The salary as the page states it")
    posted_date: date | None = Field(description="The date the job was posted, not the application deadline")
    summary: str = Field(description="What the job is about, in at most 2 sentences")


class JobPosting(JobDetails):
    """One job: all fields of JobDetails plus its url. Python sets the url, never the AI."""

    url: str


# How much each part score counts, in percent. The weights add up to 100.
SCORE_WEIGHTS = {
    "skills_score": 50,
    "seniority_score": 20,
    "language_score": 15,
    "location_score": 15,
}

# The highest total for a job with location_score 0, which means "not possible".
MAX_SCORE_IF_NOT_POSSIBLE = 30


class MatchDetails(BaseModel):
    """The fields the AI fills in when it compares one job with the CV."""

    match_reasons: list[str] = Field(
        max_length=3,
        description="The main reasons why the job fits or does not fit the CV. At most 3 short points",
    )
    matched_skills: list[str] = Field(
        description=(
            "The required skills that the CV shows. Copy the names exactly from the job's required_skills. "
            "Include only skills the CV clearly shows."
        )
    )
    language_fit: Literal["fits", "check", "does not fit"] = Field(
        description=(
            "'fits' if the CV shows every human language the job requires, at the required level. "
            "'does not fit' if a required language is missing or clearly below the required level. "
            "'check' if the job or the CV is not clear about a language or its level."
        )
    )
    location_note: str = Field(
        description="One short line on how the job's location and work mode fit the CV"
    )
    seniority_score: int = Field(
        ge=0,
        le=100,
        description=(
            "How well the level and years of experience in the CV fit the job, "
            "from 0 (far too junior or too senior) to 100 (exact fit)"
        ),
    )
    language_score: int = Field(
        ge=0,
        le=100,
        description=(
            "How well the human languages in the CV fit the job, "
            "from 0 (a required language is missing) to 100 (all required languages at the required level)"
        ),
    )
    location_score: int = Field(
        ge=0,
        le=100,
        description=(
            "How well the job's location and work mode fit the CV, "
            "from 0 (not possible) to 100 (same city, or remote work that is possible from there)"
        ),
    )


class MatchResult(MatchDetails):
    """One match: all fields of MatchDetails plus the fields that Python sets, never the AI."""

    missing_skills: list[str] = Field(description="The required skills that were not matched")
    skills_score: int = Field(ge=0, le=100, description="The percentage of required skills that were matched")
    score: int = Field(ge=0, le=100, description="The weighted score from calculate_score")


class WhyLine(BaseModel):
    """One short sentence about one job in the digest."""

    job_id: int = Field(description="The job_id exactly as it was given")
    why: str = Field(description="One short sentence on why the job is in the digest, based on its match_reasons")


class DigestText(BaseModel):
    """The short texts the AI writes for the digest. Python adds every number, score, title and link."""

    why_lines: list[WhyLine] = Field(description="One entry for every given job")
    tip: str = Field(
        description="One or two sentences on how to learn the first skill in skill_gaps. Empty if there are no gaps"
    )


def skill_key(name: str) -> str:
    """Make skill names comparable: 'SQL', 'sql' and ' Sql ' all get the same key."""
    return name.strip().casefold()


def compare_skills(required_skills: list[str], matched_skills: list[str]) -> tuple[list[str], list[str], int]:
    """Return the matched skills, the missing skills and the skills score (0 to 100)."""
    matched_keys = {skill_key(name) for name in matched_skills}
    # A dictionary keeps one name per key, so a skill that is listed twice counts once.
    required = {}
    for name in required_skills:
        required.setdefault(skill_key(name), name)
    if not required:
        return [], [], 50

    # Every required skill goes into exactly one of the two lists.
    matched = [name for key, name in required.items() if key in matched_keys]
    missing = [name for key, name in required.items() if key not in matched_keys]

    # round() would turn 12.5 into 12, so add a half and cut off the decimals instead.
    skills_score = int(len(matched) / len(required) * 100 + 0.5)
    return matched, missing, skills_score


def find_unknown_skills(required_skills: list[str], matched_skills: list[str]) -> list[str]:
    """Return the names from the agent that are not in the job's required skills."""
    required_keys = {skill_key(name) for name in required_skills}
    return [name for name in matched_skills if skill_key(name) not in required_keys]


def calculate_score(details: MatchDetails, skills_score: int) -> int:
    """Combine the four part scores into one score from 0 to 100. An exact half rounds up."""
    # The agent gives three part scores. The skills score comes from compare_skills.
    part_scores = {**details.model_dump(), "skills_score": skills_score}
    total = sum(part_scores[name] * weight for name, weight in SCORE_WEIGHTS.items())
    # The weights are percentages, so divide by 100. Adding 50 first makes // round to the nearest number.
    score = (total + 50) // 100

    # The location gate: good skills cannot lift a job that is not possible.
    if details.location_score == 0:
        score = min(score, MAX_SCORE_IF_NOT_POSSIBLE)
    return score
