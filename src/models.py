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
