#!/bin/bash
# Stops the daily schedule and deletes its file from ~/Library/LaunchAgents.
# If the pipeline is running at that moment, it is stopped too. Logs and data are kept.
#
# Usage: scripts/uninstall_schedule.sh

set -u  # Stop if a variable name is misspelled, instead of using empty text.

LABEL="com.hoshim.jobmarket"
DOMAIN="gui/$(id -u)"  # launchd's area for the logged-in user
MAX_WAIT_SECONDS=10    # how long to wait until the schedule is gone
INSTALLED="$HOME/Library/LaunchAgents/$LABEL.plist"

fail() {
    echo "ERROR: $*" >&2
    exit 1
}

is_loaded() {
    launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1
}

if is_loaded; then
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null
    waited=0
    while is_loaded; do
        (( waited >= MAX_WAIT_SECONDS )) && fail "The schedule is still loaded. Try again in a minute."
        sleep 1
        waited=$((waited + 1))
    done
    echo "Schedule stopped."
else
    echo "The schedule was not loaded."
fi

# -f means: no error if the file does not exist.
rm -f "$INSTALLED" || fail "Could not delete $INSTALLED"
echo "Uninstalled. The pipeline will not run automatically any more."
