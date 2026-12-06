# BTC Analysis Bot

An objective market monitor for Bitcoin: regimes (rules-based and HMM), similar situations from the past, a
multi-timeframe compass (4h / 1d / 1w) and an out-of-sample check of patterns. **Purely descriptive: no buy or
sell signals.** Every pattern is tested on data the model never saw; as long as no pattern holds up, the dashboard
says so.

![Dashboard](docs/dashboard.png)

> **Disclaimer:** this project is for information and education only. It is not financial advice and it does not
> predict prices. Use it at your own risk.

## Install (Ubuntu or Debian)

```
git clone https://github.com/candlecompass/btc-analysebot.git
cd btc-analysebot
sudo ./install.sh
```

The script installs Python and the dependencies, copies the code to `/opt/btcbot`, creates its own virtual
environment, sets up the systemd services and timers and starts them. The dashboard is then available at
`http://<server>:8080`. Data: public Binance candles, funding rate and Fear & Greed index; no API keys needed.

**Note for the first run:** the collector fetches history from 2017, the biggest candles first. The 1-hour and
1-day data are in place after a few minutes; the 5-minute and 1-minute data are millions of rows and together take
roughly two hours (depending on your connection). You do not have to wait for that: as soon as the 1-hour data is
there you can start the analysis yourself with `sudo systemctl start btcbot-analysis` and then the monitor with
`sudo systemctl start btcbot-monitor`. The dashboard then shows the regime, the compass and the patterns. The
status line at the bottom stays on "no data" until the 1-minute series catches up. After that the analysis runs
every night at 04:10.

Notifications via Telegram or a webhook are optional: see "Setting up notifications".

## Components

| Service | What | When |
|---|---|---|
| `btcbot-collector.service` | fetches candles (1m/5m/1h/1d), funding, Fear & Greed and open interest | continuous |
| `btcbot-web.service` | dashboard and API (`/`, `/api/state`, `/health`) on port 8080 | continuous |
| `btcbot-monitor.timer` | refreshes regime A, the compass and composite conditions, sends notifications | every hour at :03 |
| `btcbot-analysis.timer` | full analysis: HMM (regime B), checks, patterns, transitions | every night at 04:10 |
| `btcbot-bot.service` | Telegram bot with a button menu (`/menu`), for your own chat only | continuous |

Regime A, the compass and the composite conditions are therefore refreshed every hour. Regime B (HMM), the
patterns and the validation results are only updated overnight; the dashboard then shows "model as of ...".

## Setting up notifications

The monitor sends a message when:

1. the **main trend of Regime A** flips (only after the new trend has held for 6 hours, to filter hourly flicker);
2. the **1d or 1w trend** in the compass flips;
3. a **special composite condition** becomes active: *Short squeeze setup*, *Long crowding*, *Panic bottom* or
   *Quiet breakout*. The message says this is a rare condition, not a buy or sell recommendation, and whether the
   pattern holds up in our check. The common states (dip/rally tension, overextended trend) are deliberately not
   notified;
4. **data falls more than 3 hours behind** (and a message when it is back in order);
5. the **nightly analysis fails or goes stale** (and when it recovers).

### Steps

1. Create `/opt/btcbot/.env` (the install script already does this, with empty values) from `.env.example` and
   restrict its permissions:

   ```bash
   cp /opt/btcbot/.env.example /opt/btcbot/.env
   chmod 600 /opt/btcbot/.env
   nano /opt/btcbot/.env
   ```

2. Fill in one or more channels:

   | Variable | Meaning |
   |---|---|
   | `BTCBOT_TELEGRAM_TOKEN` | token of your bot (from @BotFather) |
   | `BTCBOT_TELEGRAM_CHAT_ID` | chat id of your chat or group (both Telegram values are required) |
   | `BTCBOT_WEBHOOK_URL` | generic webhook: JSON POST `{"text": "..."}`. Discord webhook URLs automatically get `{"content": "..."}`. Home Assistant: a webhook automation with `trigger.json.text` |

3. Test the formatting and `.env` with a single message to your phone (from `/opt/btcbot`):

   ```bash
   cd /opt/btcbot
   ./venv/bin/python -m btcbot.run_analysis --test-telegram            # one short test message (formatting + .env)
   ./venv/bin/python -m btcbot.run_analysis --test-telegram all        # the three real templates, marked as EXAMPLE
   ./venv/bin/python -m btcbot.run_analysis --test-telegram trend      # or: condition | data
   ```

   This option does not run the analysis. (`python -m btcbot.monitor --test-telegram` does the same.)
4. Review the message texts as plain text without sending anything: `./venv/bin/python -m btcbot.monitor --preview`.

### Message formatting

Telegram receives HTML (`parse_mode=HTML`): bold headings and italic disclaimers. All values are escaped, and if
Telegram rejects the formatting anyway (HTTP 400) the same message is sent again as plain text, so a notification
is never lost. Webhooks always receive the plain-text version. There are three fixed templates:

| Template | When | Content |
|---|---|---|
| 🔄 Trend change | main trend of Regime A, or the 1d or 1w compass, flips | old ➔ new, volatility with percentile, BTC price, duration of the previous trend (with average), compass 4h/1d/1w, historical follow-up |
| ⚡ Special condition active | one of the four rare composite patterns | pattern, Regime A, key value (funding, 24h return or volume), BTC price, disclaimer that follows the real validation result |
| 🔴 Data warning | data is more than 3 hours behind | last candle, gaps in the last 24h |

Lines without available data (for example the duration of the previous trend) are left out instead of being filled
with an estimate. The duration of the previous trend is only mentioned when the old trend really was the trend
right before. There are also two short messages in the same style: data recovery and an analysis warning (with
recovery). Timestamps in messages are in UTC.

The monitor reads `.env` via systemd (`EnvironmentFile`). Without a configured channel everything keeps running
and the state is still tracked, so you do not get old notifications when you switch it on later.

### Anti-spam

- The last notified state per signal is stored in the `alert_state` table (SQLite): a restart or a second run never
  sends the same message again.
- The first time a signal is seen is a silent baseline.
- There are at least 6 hours between two trend notifications for the same signal, and 24 hours between two
  notifications for the same condition. A change that reverts within that time does not notify.
- If sending fails the state is kept and the next run tries again. Tokens and URLs never appear in the log.

## Telegram menu (buttons)

With `/start` or `/menu` the bot shows a short welcome and four buttons in a 2×2 grid. Each button updates the
message with the most recently computed data (same HTML formatting as the notifications) and keeps the menu below it:

| Button | Shows |
|---|---|
| 📊 Live Status | BTC price, Regime A (trend, volatility, duration versus average), Model B and the A↔B agreement |
| 🧭 Compass (4h/1d/1w) | status and duration per timeframe plus the summary sentence |
| ⚡ Special Conditions | which of the composite patterns are active now (or "none"), with funding percentile, relative volume and 24h return |
| 🩺 System & Data | age of the last 1h and 1d candle, gaps in the last 24h, last nightly analysis and monitor run |

The bot computes nothing itself: it reads what the monitor (every hour) and the analysis (every night) have already
stored, the same source as the dashboard. The figures are therefore at most an hour old (regime B and the checks
a day).

### Installing

Uses the same `.env` as the notifications (`BTCBOT_TELEGRAM_TOKEN` and `BTCBOT_TELEGRAM_CHAT_ID`); nothing extra
is needed. `install.sh` installs the service and enables it as soon as a token and chat id are in `.env`. Manually:

```bash
cp /opt/btcbot/deploy/btcbot-bot.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now btcbot-bot
```

Check:

```bash
cd /opt/btcbot && ./venv/bin/python -m btcbot.telegram_bot --check   # token ok? is a webhook set? (sends nothing)
systemctl status btcbot-bot
journalctl -u btcbot-bot -n 20 --no-pager
```

Then send `/menu` to your bot in Telegram. After changing `.env`, restart the bot:
`systemctl restart btcbot-bot`. If there is no token or chat id in `.env`, the bot exits cleanly and stays off.

### Security

- The bot only answers updates from `BTCBOT_TELEGRAM_CHAT_ID`. Messages and button presses from any other chat are
  ignored without a reply and without logging ids or content. They do not even get a reply to `/start`.
- The token never appears in the log; on an error only the name of the error is logged.
- The bot is read-only: it writes nothing to the database and cannot execute commands.
- On start it skips updates that piled up during downtime, so a restart does not produce a flood of old answers. A
  button you press during such a restart has to be pressed again.
- Use each bot token for one listener only. If another `getUpdates` loop is running, or a webhook is set for the
  same bot, Telegram returns a 409 and the bot reports it in the log (`--check` shows it too).

### Without systemd

A Docker container or `nohup` works too; the process is `python -m btcbot.telegram_bot` with the same environment
variables (`BTCBOT_DB`, `BTCBOT_TELEGRAM_TOKEN`, `BTCBOT_TELEGRAM_CHAT_ID`). It must run continuously; a cron job
is not suitable here.

## Health check

`GET /health` returns JSON; HTTP 200 for `ok`, 503 for `warning` (handy for a watchdog):

```json
{
  "status": "ok",
  "warnings": [],
  "candles": {"1h_age_min": 12.0, "1d_age_min": 372.0, "1m_age_min": 1.0},
  "analysis": {"last_run_ts": 1795000000000, "age_hours": 9.1, "ok": true, "error": null},
  "monitor": {"last_run_ts": 1795030000000, "age_min": 14.0}
}
```

Warning for: 1h data older than 3 hours, 1d data older than 27 hours (a daily candle is up to 24 hours "old"),
no analysis run yet, a failed analysis run (with the error message) or an analysis older than 36 hours. The age is
the time since the last stored candle closed. `monitor` is informational only.

## Deploying and managing

After a code change: copy the files to `/opt/btcbot` again (or run `sudo ./install.sh` once more, which is safe to
repeat and leaves `.env` and the database alone) and restart `btcbot-web` and `btcbot-bot`.

Useful commands:

```bash
systemctl list-timers 'btcbot-*'                          # when do the monitor and analysis run
journalctl -u btcbot-monitor -n 20 --no-pager             # latest monitor runs
journalctl -u btcbot-analysis -n 20 --no-pager            # latest nightly analysis
systemctl start btcbot-monitor                            # run now, manually
```

### Uninstalling

```bash
sudo systemctl disable --now btcbot-collector btcbot-web btcbot-bot btcbot-monitor.timer btcbot-analysis.timer
sudo rm -f /etc/systemd/system/btcbot-*.service /etc/systemd/system/btcbot-*.timer
sudo rm -rf /opt/btcbot        # note: this also deletes the database in /opt/btcbot/data
sudo systemctl daemon-reload
```

### Without systemd (cron)

```cron
3 * * * *  cd /opt/btcbot && BTCBOT_DB=/opt/btcbot/data/btc.db BTCBOT_ENV_FILE=/opt/btcbot/.env ./venv/bin/python -m btcbot.monitor
10 4 * * * cd /opt/btcbot && BTCBOT_DB=/opt/btcbot/data/btc.db ./venv/bin/python -m btcbot.run_analysis
```

The collector and the dashboard must keep running as services (`btcbot.run_collector`, `btcbot.web.app`).

## Tests

```bash
pip install pytest
python -m pytest -q    # 280+ tests, run offline
```

Research scripts in `scripts/`: `compare_confirmation.py`, `compare_trend_confirmation.py` and
`compare_filters_oos.py` (A/B check with null calibration). Design and decisions: `DESIGN.md`.

## What this dashboard is and is not

- It is a monitor for market insight. There are no buy or sell signals and no predictions.
- Regime A rests on hourly data (EMA200 = 200 hours); the compass classifies on its own 4h, 1d and 1w candles and
  can therefore differ. The volatility label of regime A is confirmed for 2 hours, the trend is not.
- Transition probabilities and durations are descriptive and sensitive to filtering. Patterns with fewer than 5
  completed periods or too few observations are flagged.
- In the out-of-sample check no pattern currently holds up. Searching for more patterns on the same data mainly
  increases the chance of flukes.

## License

See [LICENSE](LICENSE).
