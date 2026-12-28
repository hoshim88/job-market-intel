#!/bin/bash
# Runs the daily job pipeline and saves everything it prints in data/logs/.
#
# Usage: scripts/run_pipeline.sh [pipeline options, for example --limit 5]
#
# This script never reads .env and never prints environment variables, so no secrets reach the log.

set -u  # Stop if a variable name is misspelled, instead of using empty text.

WAIT_SECONDS=10       # time between two internet checks
MAX_WAIT_SECONDS=300  # give up after 5 minutes
TEST_URL="http://captive.apple.com/hotspot-detect.html"  # Apple's test page, it contains "Success"

# The project folder is one level above the folder of this script.
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)" || exit 1
cd "$PROJECT_DIR" || exit 1

PYTHON="$PROJECT_DIR/venv/bin/python"
LOG_DIR="$PROJECT_DIR/data/logs"
LOG_FILE="$LOG_DIR/pipeline_$(date +%Y-%m-%d).log"

mkdir -p "$LOG_DIR" || exit 1

# Add one line with the time to the log.
log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG_FILE"
}

# Write an error in the log and in the terminal, then stop with exit code 1.
fail() {
    log "ERROR: $*"
    echo "ERROR: $*" >&2
    exit 1
}

# True only if the real test page answers. A Wi-Fi login page does not contain "Success".
internet_works() {
    curl --silent --max-time 5 "$TEST_URL" 2>/dev/null | grep -q "Success"
}

wait_for_internet() {
    local started=$SECONDS  # bash counts the seconds since the script started
    until internet_works; do
        if (( SECONDS - started >= MAX_WAIT_SECONDS )); then
            fail "No internet after $MAX_WAIT_SECONDS seconds. The pipeline was not started."
        fi
        log "No internet yet. Next check in $WAIT_SECONDS seconds."
        sleep "$WAIT_SECONDS"
    done
}

log "===== START ====="
# From here on, write the end time and exit code whenever the script ends, also after an error.
trap 'code=$?; log "===== END, exit code $code ====="; exit "$code"' EXIT

echo "Log file: $LOG_FILE"

[[ -x "$PYTHON" ]] || fail "Python not found at $PYTHON. Create the virtual environment first."

wait_for_internet

# caffeinate -i keeps the Mac awake while the pipeline runs, and returns the pipeline's exit code.
# "$@" passes on all extra arguments. ">> file 2>&1" adds normal output and errors to the log.
caffeinate -i "$PYTHON" -m src.pipeline "$@" >> "$LOG_FILE" 2>&1
exit $?
