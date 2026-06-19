# Kalshi Weather Bot — Operator Runbook

A model-based directional bot for **Kalshi daily-high-temperature markets**. It
builds a probability distribution for each city's daily high from NWS forecasts,
compares it to market-implied prices, and buys only when the edge — **after fees
and half the spread** — clears `MIN_NET_EDGE`. It runs **once and exits** every
30 minutes under a systemd timer.

> **Safety:** with `LIVE_TRADING_ENABLED` anything other than the exact string
> `true`, the bot runs the full pipeline but is *incapable* of placing an order
> (the client hard-refuses). This is the dry-run / smoke-test mode.

---

## 1. Architecture at a glance

| Module | Responsibility |
|---|---|
| `config.py` / `secrets.py` | Env-driven settings; RSA key decoded in memory only |
| `auth.py` | RSA-PSS request signing (`timestamp+method+path`, path w/o query) |
| `client.py` | Wrapped Kalshi REST client, token-bucket limiter, 429 backoff |
| `weather.py` | NWS forecast fetch + pluggable day's-high distribution model |
| `strategy.py` | Fair value → net-edge → trade intents |
| `risk.py` | Caps + daily-loss circuit breaker + kill switch |
| `store.py` | Supabase persistence (`bot_runs`, `trade_log`) |
| `heartbeat.py` | healthchecks.io success/fail pings |
| `metrics.py` | Calibration / PnL report + scale-or-kill verdict |
| `main.py` | `--once` run-once entrypoint |

### Verified-at-build facts (re-verify if Kalshi changes)
- **Base URL:** `https://api.elections.kalshi.com/trade-api/v2`
- **Auth headers:** `KALSHI-ACCESS-KEY`, `KALSHI-ACCESS-TIMESTAMP` (ms),
  `KALSHI-ACCESS-SIGNATURE`; RSA-PSS SHA-256 / MGF1-SHA256, salt = 32 bytes.
  Sign the path **without** the query string.
- **Fee:** `ceil(0.07 · P · (1−P) · 100)/100` per contract (taker), in
  probability terms. Maker ≈ 25% of that.
- **Prices:** legacy integer-cent fields were removed (Mar 2026); we read the
  fixed-point `*_dollars` fields.
- **Settlement:** NWS Daily Climate Report for a specific station (e.g. `KNYC`),
  in **local standard time** (the high window shifts under DST).

> ⚠️ **Verify station IDs and series tickers** in `weather.py:CITY_CONFIGS`
> against each market's contract-terms PDF before trading live.

---

## 2. First-time VPS provisioning (Hetzner)

```bash
# On the VPS (as a sudo user):
sudo adduser --system --group kalshibot
sudo mkdir -p /opt/kalshi-bot && sudo chown kalshibot:kalshibot /opt/kalshi-bot
sudo -u kalshibot git clone <repo-url> /opt/kalshi-bot
cd /opt/kalshi-bot && sudo -u kalshibot uv sync --frozen

# Environment file (NOT in git). chmod 600 — contains the service-role key
# and the base64 RSA private key.
sudo cp /opt/kalshi-bot/.env.example /etc/kalshi-bot.env
sudo nano /etc/kalshi-bot.env          # fill in real values
sudo chmod 600 /etc/kalshi-bot.env
sudo chown kalshibot:kalshibot /etc/kalshi-bot.env
```

Apply the database migration once to a **dedicated** Supabase project (never the
Homestead Finder production DB):

```bash
# via the Supabase SQL editor or CLI:
supabase db push   # or paste supabase/migrations/0001_trading_tables.sql
```

Then, from your dev machine (edit `HOST` in the `justfile` first):

```bash
just HOST=deploy@<vm-ip> provision   # installs units, enables the timer
just HOST=deploy@<vm-ip> status      # confirm next run at :00 / :30
```

---

## 3. Everyday operations

| Action | Command |
|---|---|
| Deploy new code | `just HOST=… deploy` |
| Force one run now | `just HOST=… run-once` |
| View last run logs | `just HOST=… logs` |
| Service + timer status | `just HOST=… status` |
| **Engage kill switch** | `just HOST=… kill` |
| Release kill switch | `just HOST=… unkill` |
| Stop the bot entirely | `just HOST=… stop` |

The bot logs **structured JSON to stdout**, captured by journald — there are no
local log files.

---

## 4. The kill switch

`just kill` creates `/opt/kalshi-bot/KILL`. On the next tick the bot logs
`halted by kill switch`, pings the heartbeat **success** (so you don't get a
false down-alert), and exits `0` — placing no orders. **The timer keeps
running**, so removing the file with `just unkill` resumes trading on the next
tick. The bot also trips this switch automatically on a daily-loss breach.

---

## 5. Going live

1. Confirm dry-run looks right: `just run-once` then `just logs` — you should see
   `DRY-RUN intent` lines and a `bot_runs` row with `status=ok`.
2. Set `LIVE_TRADING_ENABLED=true` in `/etc/kalshi-bot.env`.
3. `just run-once` and watch `just logs` for `order placed`; confirm rows appear
   in `trade_log`.
4. Keep `MAX_*` caps small until `metrics.py` reports a positive verdict.

Calibration report (run after enough settled trades):

```bash
ssh deploy@<vm-ip> 'cd /opt/kalshi-bot && uv run python -c "
from kalshi_bot.config import get_settings
from kalshi_bot.store import SupabaseStore
from kalshi_bot.metrics import build_report
s=get_settings(); st=SupabaseStore.from_credentials(s.supabase_url, s.supabase_service_key)
print(build_report(st._c.table(\"trade_log\").select(\"*\").eq(\"status\",\"settled\").execute().data).render())
"'
```

---

## 6. First-failure debugging

1. **Heartbeat down alert** → `just logs`. Look for the JSON line with
   `"level":"ERROR"`.
2. **`MissingSecretError`** → a variable is absent in `/etc/kalshi-bot.env`; the
   message names it. Fix and `just run-once`.
3. **HTTP 401/403 from Kalshi** → key ID / signature mismatch. Confirm
   `KALSHI_KEY_ID` and that `KALSHI_PRIVATE_KEY_B64` decodes to the matching PEM.
   Signing uses the path **without** the query string — re-verify against Kalshi
   docs if they changed it.
4. **Repeated 429** → the limiter fell back to Basic tier; check
   `GET /account/limits`. Backoff is automatic.
5. **No intents ever** → forecasts may be failing (check `forecast failed`
   logs), or no market clears `MIN_NET_EDGE`. Lower the threshold only with care.
6. **`OnFailure` fired** → `kalshi-bot-fail.service` pinged `/fail` because the
   process crashed/timed out/OOM'd. `journalctl -u kalshi-bot.service` for the
   traceback; `systemctl status kalshi-bot.service` for the exit reason.

---

## 7. Hard rules (do not break)

- Kalshi only. No Polymarket, no other venues.
- No secrets in git. `.env`/`*.pem` are gitignored; `.env.example` has names
  only. The RSA key is base64, decoded only in memory.
- The bot is **incapable** of placing an order unless `LIVE_TRADING_ENABLED=true`.
- Unhandled errors exit non-zero and fire a `/fail` heartbeat.
- Local disk is ephemeral; all durable state lives in Supabase.
- Do not co-mingle trading tables with the Homestead Finder production DB.
