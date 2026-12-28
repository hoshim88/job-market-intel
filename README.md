# Job Market Intelligence Pipeline

A multi-agent AI pipeline that finds new data jobs, extracts structured data, stores it in PostgreSQL, scores each job against my CV and writes a daily digest.

**Status: in progress**

## Daily schedule (macOS)

launchd runs `scripts/run_pipeline.sh --limit 20` every day at 08:00. If the Mac is asleep, the run starts after it wakes up. If the Mac is off or you are logged out, that day's run is skipped.

**Install** (safe to run again; needed again if you move the project folder):

```bash
scripts/install_schedule.sh
```

**Test** (starts a real run now, which uses API credits):

```bash
launchctl kickstart gui/$(id -u)/com.hoshim.jobmarket
```

**Check** the state and the last exit code (0 means success), then the logs:

```bash
launchctl print gui/$(id -u)/com.hoshim.jobmarket | grep -E "state|runs|last exit code"
cat data/logs/launchd.log
tail -n 20 data/logs/pipeline_$(date +%Y-%m-%d).log
```

**Stop** the schedule and remove it (this also stops a run in progress):

```bash
scripts/uninstall_schedule.sh
```
