#!/usr/bin/env bash
# Install cron jobs that run the email briefing at 10:00 AM and 10:00 PM daily.
# Usage: bash setup_cron.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Prefer a virtual-environment Python if one exists.
if [[ -x "$SCRIPT_DIR/venv/bin/python3" ]]; then
    PYTHON="$SCRIPT_DIR/venv/bin/python3"
elif command -v python3 &>/dev/null; then
    PYTHON="$(command -v python3)"
else
    echo "ERROR: python3 not found. Install Python 3 or create a venv first." >&2
    exit 1
fi

LOG_DIR="$SCRIPT_DIR/logs"
mkdir -p "$LOG_DIR"

CRON_AM="0 10 * * * cd \"$SCRIPT_DIR\" && \"$PYTHON\" email_briefing.py >> \"$LOG_DIR/briefing.log\" 2>&1"
CRON_PM="0 22 * * * cd \"$SCRIPT_DIR\" && \"$PYTHON\" email_briefing.py >> \"$LOG_DIR/briefing.log\" 2>&1"

# Add the two jobs, avoiding duplicates.
( crontab -l 2>/dev/null | grep -v "email_briefing.py" ; echo "$CRON_AM" ; echo "$CRON_PM" ) | crontab -

echo ""
echo "✓ Cron jobs installed (system timezone: $(timedatectl 2>/dev/null | grep 'Time zone' | awk '{print $3}' || date +%Z))"
echo ""
echo "  10:00 AM daily  →  email briefing"
echo "  10:00 PM daily  →  email briefing"
echo ""
echo "  Logs : $LOG_DIR/briefing.log"
echo "  Python: $PYTHON"
echo ""
echo "To verify:  crontab -l | grep email_briefing"
echo "To test now: $PYTHON $SCRIPT_DIR/email_briefing.py"
