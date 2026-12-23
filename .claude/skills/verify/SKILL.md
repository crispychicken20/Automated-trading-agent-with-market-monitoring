---
name: verify
description: Run the real tradebot CLI end to end against a stand-in TWS with a shifted, sped-up clock (Linux only).
---
Unit tests use FakeBroker, which hides how ib_async really behaves. Use this for changes to the
main loop, connection handling or orders. Never point it at a real TWS.

1. `gcc -shared -fPIC -o $W/ft.so faketime.c -ldl` in a scratch dir `$W`, outside the repo.
2. In `$W/run`, copy `config.yaml`; set `port` to a free one (e.g. 7601), `poll_seconds: 1`,
   and crypto off unless testing it. Journal, reports and KILL are relative to this folder.
3. Optional `state.json`: `{"pos": {"AAPL": [5, 100]}, "oid": 1}` for positions already held.
4. Clock, for both processes: `FT_BASE` = fake start (epoch), `FT_START` = `$(date +%s.%N)`,
   `FT_SCALE` = 60 (one real second is a minute).
5. `LD_PRELOAD=$W/ft.so python faketws.py DU1234567 7601 &`, then
   `LD_PRELOAD=$W/ft.so tradebot run --until-close`. `CROSS_AT` (epoch of a 5-minute bar start)
   makes NVDA give a buy signal when that bar closes. `DATA_DELAY_MIN=15` serves late bars. `NO_FILL=BUY` or `SELL` leaves
   that side unfilled.

Worth driving: kill -9 the stand-in and restart it; restart it as `U7654321` (must be refused);
KILL file with it up and down; drop it across the close; a holiday and an early close.
Wait for "engine started" in the output before breaking anything.
