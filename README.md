# Automated Trading Agent with Market Monitoring

*A project testing how well Anthropic's Claude can build an application that analyzes the
markets. The bot runs on real market data from Interactive Brokers; synthetic data is only
used in the automated tests.*

A rules-based day-trading bot for **Interactive Brokers** that trades **US stocks and crypto**,
supervised by an AI agent (Claude) that checks on it on a schedule.

> **Paper trading by default.** The bot refuses IBKR's live ports, and refuses to run when TWS
> is logged into a live account (paper account numbers start with **DU**), unless you
> explicitly set `ibkr.allow_live: true`. Nothing here is financial advice, and no strategy is
> guaranteed to make money. Backtest and paper trade for weeks before risking real funds.

## How it works

The work is split into two parts:

| Part | What it does | Runs |
|------|--------------|------|
| **Trading engine** (`tradebot run`) | Pulls bars from IBKR, computes signals, enforces risk limits, places orders, logs everything | Continuously, every `poll_seconds` |
| **Supervising agent** (Claude) | Reads the journal/report, summarizes performance, flags problems, proposes parameter changes within approved bounds | On a schedule (e.g. hourly or end of day) |

Trade decisions are made by deterministic code, **not** by the LLM. The agent watches and advises;
its limits are in [`CLAUDE.md`](CLAUDE.md).

```
IBKR TWS / Gateway (paper)
        │  bars, positions, fills
        ▼
┌────────────────── tradebot run ───────────────────┐
│ strategy.py  → entry/exit signals                 │
│ risk.py      → sizing, limits, kill switch        │
│ engine.py    → loop, market hours, orders         │
│ journal.py   → SQLite log (data/journal.sqlite)   │
└───────────────────────────────────────────────────┘
        │
        ▼
tradebot report → reports/YYYY-MM-DD.md → read by the agent
```

### Strategy (default)

- **Entry (long only):** the fast EMA (9) crosses above the slow EMA (21), bar volume is at least
  1.5× the recent average, and RSI is below 70.
- **Exit:** stop-loss (−1.5%), take-profit (+3%), or the fast EMA dropping back below the slow EMA.
- **Stocks** trade only during regular US hours (9:30–16:00 ET) and are flattened shortly before
  the close, so nothing is held overnight. New stock positions open only between **10:00 and
  15:00 ET** (`no_entry_minutes_after_open` / `no_entry_minutes_before_close`): the opening and
  closing volume spikes pass the volume filter every day without being real breakouts. Exits
  are allowed at any time. Backtests apply the same window.
- **Holidays and early closes** follow the official NYSE calendar: no stock trading on market
  holidays, and on 1:00 pm early-close days (Christmas Eve, the day after Thanksgiving) the
  entry window and the end-of-day flatten move earlier to match. **Crypto** (BTC, ETH via Paxos) trades 24/7.

Decisions are made only on **finished** 5-minute bars, the same bars the backtest uses, once
per bar. The bar that is still forming only sets the order's limit price. If the newest
finished bar is too old (a stalled data feed), the bot skips that symbol and logs a stale-data
warning.

All numbers are in `config.yaml`.

### Risk controls (enforced in code)

- **Total budget** (`max_total_budget_usd`): the most money that can be in open positions at
  once, counted at cost. When less than a full position's worth is left, new positions shrink
  to fit, and below 10% of a position no new ones open. **Only you can raise it.** A Claude Code
  hook (`.claude/hooks/guard_budget.py`) blocks the agent from raising or removing it.
- Max dollars per position and max number of open positions
- **Daily loss limit**: when breached, the bot stops opening positions and closes everything
- Max trades per day
- Pattern-day-trader guard for stocks (max day trades in 5 business days)
- **Kill switch**: create a file named `KILL` in the project folder and the bot flattens all
  positions and exits
- **Paper-account check**: on connecting, the bot reads the account number from IBKR and stops
  if it isn't a paper account (DU…). This catches logging into TWS with your real login.
- Orders are marketable **limit** orders (price ± `slippage_bps`), never unbounded market orders

Stop-loss and take-profit are checked by the bot each poll. They are **not** resting orders at
IBKR, so they only work while the bot is running.

## Setup

1. **IBKR paper account.** Log in to TWS or IB Gateway with your *paper* credentials.
2. **Enable the API.** In TWS: *File → Global Configuration → API → Settings*. Check
   *Enable ActiveX and Socket Clients* and note the port (TWS paper `7497`, Gateway paper `4002`).
   Add `127.0.0.1` to trusted IPs.
3. **Market data.** Stocks need a US market data subscription on the account (paper accounts share
   the live account's subscriptions). Crypto requires crypto trading permission (Paxos).
4. **Install** (Python 3.10+):

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e ".[dev]"
   ```

5. **Configure.** Edit `config.yaml` with your watchlist, position size and limits.

## Usage

```bash
tradebot check                  # connect to IBKR, print account value, positions and config
tradebot backtest data/SPY.csv  # backtest the strategy on a CSV of bars
tradebot backtest --ibkr SPY --market stocks --duration "30 D"   # or pull history from IBKR
tradebot test-order             # buy 1 paper share and sell it, to check orders work
tradebot run                    # start the trading loop (Ctrl+C to stop)
tradebot run --until-close      # trade today's session, then stop and write the report
tradebot report                 # write today's summary to reports/YYYY-MM-DD.md
touch KILL                      # emergency stop: flatten everything and exit
```

A backtest CSV needs the columns `date,open,high,low,close,volume`.

### A day's run: `--until-close`

`tradebot run --until-close` is the hands-off way to run one trading day:

- Start it any time before the close. Before 9:30 am ET it waits (no stock trades before the
  open), taking an equity snapshot each poll.
- At the close (4:00 pm ET, or 1:00 pm on early-close days) it stops by itself. Stocks are
  already flat from the flatten window; any crypto position is closed too, since nobody is
  watching overnight. It then writes `reports/YYYY-MM-DD.md` and prints the path.
- On a weekend or market holiday, or after the close, it exits right away without trading.

### Starting it automatically (Windows)

`scripts/windows/` has a scheduled task that runs a trading day every weekday:

```powershell
cd <path to this repo>
powershell -ExecutionPolicy Bypass -File scripts\windows\install-task.ps1
Start-ScheduledTask -TaskName "Tradebot trading day"   # optional: try it now
```

- It starts at 9:00 am ET (6:00 am on Pacific time), converted to the PC's time zone. Pass
  `-EasternStart "09:15"` to change it.
- It runs `tradebot run --until-close` and appends everything to `logs\run-YYYY-MM-DD.log`.
- If TWS isn't up yet, it retries every 2 minutes for up to an hour. A refused live account
  is never retried.
- It wakes the PC from sleep and runs late if the PC was off. Holidays need nothing: the bot
  exits right away.
- A leftover `KILL` file stops each day at once; the log warns about it.
- Remove it with `Unregister-ScheduledTask -TaskName "Tradebot trading day"`.

**TWS must be running and logged in** (paper) when the task starts. You stay logged in through
the week if TWS is set to restart rather than exit daily: *File → Global Configuration → Lock and
Exit*, choose *Auto restart* and set the time to after the close (e.g. 11:45 pm). IBKR still
asks for a fresh login once a week, on Sundays. Windows must also stay logged in (locked is
fine), and the PC's sleep settings must allow wake timers.

On macOS or Linux, schedule `tradebot --log-file logs/run.log run --until-close` with cron or
launchd instead.

### Without real-time stock data: `--delayed-data`

Without a real-time subscription, IBKR serves US stock bars about 15 minutes late. A normal run
treats them as stale and never trades. To test the bot anyway:

```bash
tradebot run --until-close --delayed-data
```

- Decisions use the newest bar that is complete in the delayed feed, about 16 minutes behind.
  A feed that falls further behind is still reported as stale.
- Limit prices get at least 1% of room (`slippage_bps` 100), since the market has moved since
  the price was made. Positions are sized on that limit, so the budget caps still hold.
- New positions need both the signal bar and the current time to be inside the entry window.
  The end-of-day flatten runs on the real clock.
- It refuses to start with `allow_live: true`, and the report is marked as a test run.
  **The P&L means nothing**: signals, stop-losses and take-profits all react 15 minutes late.
- Crypto is unaffected. Don't use the flag once you have real-time data.

### Checking that orders work: `tradebot test-order`

Buys one share of the first stock in `config.yaml` (or `tradebot test-order AAPL`) and sells it
again. Run it while the market is open and the bot is **not** running. It works with delayed
data from about 20 minutes after the open. Paper accounts only.

It obeys the risk limits and is written to the journal, so each successful test counts as one of
the `max_stock_day_trades_5d` day trades. If the sell doesn't fill, it says that you still hold
the share.

### Is the strategy any good? `tradebot history` and `tradebot analyze`

```bash
tradebot history --months 12   # download 5-minute bars for the stocks in config.yaml
tradebot analyze               # test the strategy and variations of it
```

`history` needs TWS open; it works while the market is closed and next to a running bot. Bars
go to `data/history/`, and running it again only fetches what is missing.

`analyze` simulates all stocks together under the live risk limits, with slippage and fees. It
tries the current settings, variations of them, and two other ideas (breakouts and buying dips).
It picks the best on the **older two thirds** of the data and judges it on the **newest third**,
which it hasn't seen. The report goes to `reports/analysis-YYYY-MM-DD.md`. It never changes
`config.yaml`, and the bot can only trade the EMA crossover; the other ideas are research.

### If TWS disconnects

The bot checks its connection to TWS before every poll. If TWS goes away (restart, network blip,
re-login), it logs one `disconnected` event, makes no trading decisions, and tries to reconnect
every `poll_seconds` until TWS is back, then logs `reconnected after N min`. After reconnecting it
checks again that the account is a paper account and stops if not. Positions are not touched
while disconnected (stop-losses can't be checked either, so a long outage shows up in the
report as `Disconnections from TWS`). The kill switch still works: the bot tries to reconnect
first so it can flatten, and if that fails it stops and logs that positions were **not** closed.

## Having an agent supervise it

With Claude Code, run the bot in one terminal and schedule the agent in another, for example:

```
/loop 60m Run `tradebot report`, read today's report and summarize it for me. Flag anything that breaks the rules in CLAUDE.md.
```

The agent's permissions (what it may and may not change) are in `CLAUDE.md`.

## Project layout

```
config.yaml            all parameters and hard limits
src/tradebot/
  config.py            config loading and validation (live-port guard)
  strategy.py          indicators and entry/exit signals
  risk.py              sizing, daily loss limit, trade caps, kill switch
  broker.py            IBKR connection (ib_async): contracts, bars, positions, orders
  engine.py            the main trading loop
  journal.py           SQLite journal
  report.py            daily markdown report for the agent
  backtest.py          historical simulation using the same strategy code
  cli.py               `tradebot` command
tests/                 unit tests (no IBKR connection needed)
```

## Tests

```bash
pytest
```
