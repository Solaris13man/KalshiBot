# Kalshi weather bot — deploy automation (spec §11).
# Run from the dev machine. Set HOST to your VPS, e.g.:
#   just HOST=deploy@203.0.113.10 provision
#
# Assumes the repo is checked out at /opt/kalshi-bot on the VPS, a `kalshibot`
# service user exists, and /etc/kalshi-bot.env holds the environment (chmod 600).

HOST := "deploy@CHANGE-ME"
APP_DIR := "/opt/kalshi-bot"
KILL_FILE := "/opt/kalshi-bot/KILL"

# Copy systemd units, reload, enable+start the timer.
provision:
    scp deploy/systemd/kalshi-bot.service deploy/systemd/kalshi-bot.timer deploy/systemd/kalshi-bot-fail.service {{HOST}}:/tmp/
    ssh {{HOST}} 'sudo mv /tmp/kalshi-bot.service /tmp/kalshi-bot.timer /tmp/kalshi-bot-fail.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now kalshi-bot.timer'
    @just status

# Pull latest code and sync deps; show the next scheduled run.
deploy:
    ssh {{HOST}} 'cd {{APP_DIR}} && git pull --ff-only && uv sync --frozen'
    ssh {{HOST}} 'systemctl list-timers kalshi-bot.timer --no-pager'

# Trigger one immediate run.
run-once:
    ssh {{HOST}} 'sudo systemctl start kalshi-bot.service'

# Tail the most recent run logs.
logs:
    ssh {{HOST}} 'journalctl -u kalshi-bot.service -n 100 --no-pager'

# Service + timer status.
status:
    ssh {{HOST}} 'systemctl status kalshi-bot.timer --no-pager || true; echo; systemctl list-timers kalshi-bot.timer --no-pager'

# Engage the kill switch (next run becomes a no-op; timer keeps running).
kill:
    ssh {{HOST}} 'touch {{KILL_FILE}} && echo "kill switch engaged: {{KILL_FILE}}"'

# Remove the kill switch.
unkill:
    ssh {{HOST}} 'rm -f {{KILL_FILE}} && echo "kill switch removed"'

# Stop and disable the timer entirely.
stop:
    ssh {{HOST}} 'sudo systemctl disable --now kalshi-bot.timer'

# --- local dev ---------------------------------------------------------------

# Run the full single pass locally (uses local .env).
local-run:
    uv run python -m kalshi_bot.main --once

# Lint + tests.
check:
    uv run ruff check kalshi_bot tests
    uv run pytest
