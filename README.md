# Job Market Intelligence Pipeline

A pipeline with four AI agents that finds new data jobs on the web, saves them in PostgreSQL and scores each one against my CV. On macOS, it runs every day at 08:00 and writes a short digest of the best matches.

## Why I built it

Searching for data jobs is part of my daily routine, and I used to do it by hand whenever I had time. I wanted a tool that does this work for me every day, and a portfolio project that solves a real problem of my own.

## Architecture

```mermaid
flowchart TD
    launchd["launchd<br/>every day at 08:00"] --> script["run_pipeline.sh<br/>waits for internet, writes a log"]
    script --> pipeline["pipeline.py<br/>runs the steps in order"]
    pipeline --> search["1. Search<br/>Job Searcher agent + Tavily"]
    search --> skip["2. Skip known jobs<br/>and closed pages"]
    skip --> extract["3. Extract<br/>Job Extractor agent + Tavily"]
    extract --> db[("PostgreSQL")]
    db --> match["4. Match<br/>Job Matcher agent"]
    cv["CV file<br/>local, not in Git"] --> match
    match --> score["Calculate the score"]
    score --> db
    db --> facts["5. Read the digest facts"]
    facts --> writer["Digest Writer agent<br/>short texts only"]
    facts --> digest["Build the digest<br/>Markdown file"]
    writer --> digest

    classDef ai fill:#ffe0b2,stroke:#e65100,color:#000000
    classDef code fill:#bbdefb,stroke:#0d47a1,color:#000000
    classDef file fill:#eeeeee,stroke:#616161,color:#000000
    class search,extract,match,writer ai
    class launchd,script,pipeline,skip,db,score,facts,digest code
    class cv file
```

**Orange:** AI agents. **Blue:** plain Python, SQL and scripts. **Grey:** a private local file.

## Sample digest

> **Sample data:** the jobs, companies, numbers and links below are invented.
>
> **Job digest, 2026-01-15**
>
> 6 new jobs, 1 good match (70+).
>
> **Top matches**
>
> **1. [Junior Data Analyst](https://example.com/jobs/junior-data-analyst)**<br>
> Northwind Sample Ltd, Tallinn | Score 87
>
> - **Why:** It is a junior job and asks for SQL, Python and Excel.
> - **Check first:** Remote, open to all countries in Europe.
>
> **2. [BI Analyst](https://example.com/jobs/bi-analyst)**<br>
> Blue Fox Example, Location unknown | Score 68
>
> - **Why:** It asks for SQL and reporting, but also for Power BI.
> - **Check first:** Remote, check allowed countries.
>
> **Most requested skills (last 30 days)**
>
> - SQL: 9 jobs
> - Python: 6 jobs
> - Power BI: 4 jobs
>
> **Tip**
>
> Build one small Power BI report from a public dataset.
>
> Most common gap: Power BI, missing in 2 matching jobs.

## Key design decisions

- **SQL for facts, AI for words.** Counts, scores and links in the digest come from the database, so the AI cannot invent them.
- **Python calculates the score.** The agent judges seniority, language and location, and lists the matching skills. Python calculates the total with fixed weights: skills 50%, seniority 20%, language 15%, location 15%. If the location is impossible (location score 0), the total is at most 30.
- **No duplicate jobs.** Each URL is cleaned and saved only once, so a known job is not extracted or scored again.
- **Closed pages are remembered.** Closed pages and pages that are not a job post are skipped in later runs, so they cost no more credits.
- **The CV stays out of traces.** It is personal data, so traces of the Matcher and the Writer do not include their content. The Matcher does send the CV to the OpenAI API to compare it with a job.

## Tech stack

- **Language:** Python
- **AI agents:** OpenAI Agents SDK, with `gpt-6.1-terra` for reasoning and `gpt-6-luna` for extraction
- **Web search and page text:** Tavily
- **Database:** PostgreSQL with psycopg
- **Data models:** Pydantic
- **Tests:** pytest
- **Daily schedule:** launchd and Bash (macOS)

## How to run it

You need PostgreSQL, an OpenAI API key and a Tavily API key. I use Python 3.14 and PostgreSQL 18, and have not tested other versions.

### 1. Set up the project

```bash
git clone https://github.com/hoshim88/job-market-intel.git
cd job-market-intel
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 2. Create the database

```bash
createdb job_market
```

The pipeline creates the tables in its first run.

### 3. Add your settings

```bash
cp .env.example .env
```

Open `.env` and replace the fake values with your two API keys and your database URL. Git ignores this file.

### 4. Add your CV

```bash
mkdir -p data
```

Save your CV as text in `data/cv.md`. Git ignores the whole `data/` folder. The CV is sent to the OpenAI API, so leave out details that are not needed, such as your address and phone number.

To search for other jobs, change `ROLES` and `MARKETS` in `src/job_agents/searcher.py`.

### 5. Do a small first run

```bash
python -m src.pipeline --limit 3
```

This is a real run and uses API credits. It extracts at most 3 new jobs and scores at most 3 jobs, but it still does the full search. The digest is saved in `data/digests/`.

After the first run, you can also use `--dry-run`. It searches and extracts but saves nothing. It still uses API credits.

### 6. Run the tests

```bash
python -m pytest
```

The tests do not call any API. Some of them need the database to be running, and they undo their changes at the end.

### 7. Set up the daily schedule (macOS)

launchd runs `scripts/run_pipeline.sh --limit 20` every day at 08:00. If the Mac is asleep, the run starts after it wakes up. If the Mac is off or you are logged out, that day's run is skipped.

**Install** (safe to run again; needed again if you move the project folder):

```bash
scripts/install_schedule.sh
```

**Test** (starts a real run now, which uses API credits):

```bash
launchctl kickstart gui/$(id -u)/com.hoshim.jobmarket
```

**Check** the state and the last exit code (0 means that the run finished), then the logs:

```bash
launchctl print gui/$(id -u)/com.hoshim.jobmarket | grep -E "state|runs|last exit code"
cat data/logs/launchd.log
tail -n 20 data/logs/pipeline_$(date +%Y-%m-%d).log
```

**Stop** the schedule and remove it (this also stops a run in progress):

```bash
scripts/uninstall_schedule.sh
```

## Known limits

- "Postgres" and "PostgreSQL" count as two skills in the statistics.
- The same job on two websites has two URLs, so it is saved twice.
- The AI scores can be wrong, and the project does not measure their accuracy yet.
- Old scores are not recalculated when the CV or the scoring rules change.
- The roles and markets (Latvia and remote Europe) are fixed in the code.
- The daily schedule works only on macOS.

## What I learned

I learned how to build AI agents, design a PostgreSQL database, test my code and run a pipeline on a daily schedule. What surprised me most was seeing the agents look through job posts and score them against my CV automatically. I also learned that this works best when each agent has one small task and plain Python moves the results from one step to the next.

## Next steps

- Group different names of the same skill, such as "Postgres" and "PostgreSQL".
- Recognise the same job on different websites.
- Measure how good the AI scores are by comparing them with my own ratings.
- Run the pipeline in the cloud with a hosted PostgreSQL database.

## License

This project is available under the [MIT License](LICENSE).
