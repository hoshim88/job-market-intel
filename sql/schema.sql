CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    url TEXT NOT NULL UNIQUE,
    title TEXT  NOT NULL,
    company TEXT NOT NULL,
    city TEXT NOT NULL,
    country TEXT NOT NULL,
    work_mode TEXT NOT NULL,
    seniority TEXT NOT NULL,
    languages_required TEXT[] NOT NULL,
    languages_nice_to_have TEXT[] NOT NULL,
    required_skills TEXT[] NOT NULL,
    nice_to_have_skills TEXT[] NOT NULL,
    salary_text TEXT,
    posted_date DATE,
    summary TEXT NOT NULL,
    min_years_experience INTEGER,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS job_scores (
    job_id INTEGER PRIMARY KEY REFERENCES jobs(id),
    match_reasons TEXT[] NOT NULL,
    matched_skills TEXT[] NOT NULL,
    missing_skills TEXT[] NOT NULL,
    language_fit TEXT NOT NULL,
    location_note TEXT NOT NULL,
    skills_score INTEGER NOT NULL,
    seniority_score INTEGER NOT NULL,
    language_score INTEGER NOT NULL,
    location_score INTEGER NOT NULL,
    score INTEGER NOT NULL,
    model TEXT NOT NULL,
    scored_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL,
    jobs_found INTEGER NOT NULL DEFAULT 0,
    jobs_new INTEGER NOT NULL DEFAULT 0,
    jobs_scored INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS skipped_urls (
    url TEXT PRIMARY KEY,
    reason TEXT NOT NULL CHECK (reason IN ('closed', 'not_a_job_post')),
    skipped_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
