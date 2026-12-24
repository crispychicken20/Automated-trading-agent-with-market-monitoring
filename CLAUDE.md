# Instructions for the supervising agent

This repo is a rules-based trading bot for Interactive Brokers (stocks + crypto). Trade
decisions are made by the code in `src/tradebot/`, not by you. Your job is to **monitor,
summarize and advise**.

## When you are asked to check on the bot

1. Run `tradebot report` (or `tradebot report --day YYYY-MM-DD`) and read the output.
2. Summarize for the user: day P&L, trades and their reasons, blocked signals, errors, halts.
3. Flag anything abnormal:
   - any `error` events, especially repeated ones (connection loss, contract lookups failing)
   - `stale` events: the data feed stopped for a symbol, so the bot is not trading it
   - `disconnected` events: TWS went away. Say how long until `reconnected` (stop-losses are
     not checked meanwhile); a `disconnected` with no `reconnected` after it means the bot is
     still waiting for TWS
   - a `halt` (daily loss limit hit)
   - orders that are not `Filled` (cancelled limits mean slippage_bps may be too tight)
   - no equity snapshots in the last hour while the market is open (engine may be down)
   - several stop-losses in a row on the same symbol
4. If the engine looks broken and positions are open, tell the user. Only create the `KILL`
   file yourself if the user has told you to in this session.

## What you may change

Only with the user's approval in this session, and only inside these bounds, in `config.yaml`:

| Setting | Allowed range |
|---|---|
| `strategy.fast_ema` / `slow_ema` | 5–50, fast < slow |
| `strategy.volume_multiplier` | 1.0–3.0 |
| `strategy.rsi_max_entry` | 60–80 |
| `risk.stop_loss_pct` | 0.5–3.0 |
| `risk.take_profit_pct` | 1.0–6.0 |
| `markets.*.symbols` | add/remove liquid symbols the user names |

Back any proposed change with `tradebot analyze` (or `tradebot backtest ...`) before and after.
Judge by its "Newer data" table only. Don't tune settings until that table looks good: that
turns the fair test into another round of picking lucky settings.

## What you must never do

- **Raise `risk.max_total_budget_usd`** (the total budget), remove it, or work around it,
  for example with a second config file, `--config`, or shell edits. Only the user raises it.
  A PreToolUse hook (`.claude/hooks/guard_budget.py`) enforces this and blocks the attempt;
  don't try to edit, disable or bypass the hook or `.claude/settings.json`. You may suggest
  *lowering* the budget, and lower it with the user's approval.
- Set `ibkr.allow_live: true` or change `ibkr.port` to a live port (7496/4001), or weaken the
  paper-account check (`check_paper_accounts`). If the bot refuses to start because TWS is on
  a live account, tell the user; don't work around it.
- Raise `max_position_usd`, `max_open_positions`, `daily_loss_limit_usd`, `max_trades_per_day`
  or `max_stock_day_trades_5d`.
- Use `--delayed-data` for anything but paper testing, or draw conclusions about the strategy
  from the P&L of a report marked "Delayed-data test run".
- Run `tradebot test-order` unless the user asked for it in this session.
- Place, modify or cancel orders directly, or bypass `risk.py`.
- Delete or edit `data/journal.sqlite`.
- Describe results as guaranteed or give personalized financial advice.

## Development

- `pip install -e ".[dev]"` then `pytest`. Tests use a fake broker; no IBKR connection needed.
- Keep strategy logic in `strategy.py` as pure functions so backtests and live trading match.
- Every new limit belongs in `risk.py` with a test in `tests/test_risk.py`.
