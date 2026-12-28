#!/bin/bash
# Installs the daily schedule: launchd runs the pipeline every day at 08:00.
# It does not start the pipeline. It is safe to run twice.
#
# Usage: scripts/install_schedule.sh

set -u  # Stop if a variable name is misspelled, instead of using empty text.

LABEL="com.hoshim.jobmarket"
DOMAIN="gui/$(id -u)"  # launchd's area for the logged-in user
MAX_WAIT_SECONDS=10    # how long to wait until the old version is gone

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)" || exit 1
TEMPLATE="$PROJECT_DIR/scripts/$LABEL.plist"
AGENTS_DIR="$HOME/Library/LaunchAgents"
INSTALLED="$AGENTS_DIR/$LABEL.plist"

fail() {
    echo "ERROR: $*" >&2
    exit 1
}

is_loaded() {
    launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1
}

is_running() {
    local info
    info="$(launchctl print "$DOMAIN/$LABEL" 2>/dev/null)"
    [[ "$info" == *"state = running"* ]]
}

# These characters have a special meaning in sed or in a plist file.
case "$PROJECT_DIR" in
    *[\&\<\>\|\\]*) fail "The project path contains one of these characters: & < > | \\" ;;
esac

[[ -f "$TEMPLATE" ]] || fail "Template not found: $TEMPLATE"

# Removing the old version would kill a run that is in progress.
is_running && fail "The pipeline is running now. Try again when it has finished."

mkdir -p "$PROJECT_DIR/data/logs" "$AGENTS_DIR" || fail "Could not create the folders."

# Prepare and check a temporary copy first, so a broken file never replaces a good one.
TEMP_FILE="$(mktemp)" || fail "Could not create a temporary file."
trap 'rm -f "$TEMP_FILE"' EXIT

sed "s|__PROJECT_DIR__|$PROJECT_DIR|g" "$TEMPLATE" > "$TEMP_FILE" || fail "Could not fill in the template."
plutil -lint "$TEMP_FILE" || fail "The plist file is not valid. Nothing was changed."

# launchctl bootout can return before the old version is really gone, so wait for it.
if is_loaded; then
    echo "Removing the old version."
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null
    waited=0
    while is_loaded; do
        (( waited >= MAX_WAIT_SECONDS )) && fail "The old version is still loaded. Try again in a minute."
        sleep 1
        waited=$((waited + 1))
    done
fi

cp "$TEMP_FILE" "$INSTALLED" || fail "Could not save $INSTALLED"
chmod 644 "$INSTALLED" || fail "Could not set the permissions of $INSTALLED"

launchctl bootstrap "$DOMAIN" "$INSTALLED" || fail "launchd could not load $INSTALLED"

echo "Installed. The pipeline will run every day at 08:00."
