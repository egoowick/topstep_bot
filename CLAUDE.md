# topstep_bot — context for future Claude sessions

Automated futures trading bot for **TopstepX** via the `topstep-client-py` SDK.
Single-instrument, single-strategy, asyncio-based. Built up from a starter
codebase through a 6-phase audit-and-fix arc (see "History" below).

**Current state:** 188 tests passing, pyflakes clean, all 30+ audit findings
resolved. Never run on a live account yet — see "Pending" section.

## Architecture (read in this order)

```
trading_bot.py     ← orchestration, BrokerState, fill-driven entry flow, CLI
  └─ bot.py        ← thin async wrapper around topstep-client-py SDK
       └─ topstep  ← third-party SDK (TopstepClient, Order, Position, Bracket…)

  └─ strategies/   ← signal generators (BaseStrategy interface)
       └─ aplus_strategy.py  ← the only working strategy: sweep→FVG→displacement

  └─ analyzer.py / detectors.py / models.py   ← market-structure primitives
  └─ risk_manager.py + instruments.py         ← sizing, daily caps, tick math
  └─ persistence.py                           ← atomic JSON state save/load

backtest/engine.py   ← historical replay; uses the SAME RiskManager+Instrument
                       as live, so backtest behavior == live behavior
```

### Key design rules (do NOT regress these)

1. **Broker is the source of truth for position state.** `TradingBot.position`
   is set ONLY after a broker fill callback confirms entry (see
   `_enter_position` → `_wait_for_terminal`). Never set optimistically.
2. **Stop-loss + take-profit are server-side brackets**, attached at order
   placement via `Bracket(ticks=N, type=int(OrderType.X))`. If the bot dies,
   positions still have SL/TP at the broker.
3. **Strategy state persists across bars within a single trade**, then
   `reset_state()` is called on position close. Do NOT add `reset_state` calls
   between buy/sell passes (this was the P2.11/P4 bug — see history).
4. **`instruments.py` is the single source of truth for tick/point/$/contract.**
   Broker reports tick_size/tick_value on connect; we assert they match.
5. **All paths through `RiskManager` use a clock — wall-clock by default, but
   backtest injects bar-time** so multi-day backtests roll the daily PnL/
   trade-count caps per trading day.

## Run / test / verify

```bash
# Install (editable)
pip install -e .
pip install -r requirements-dev.txt

# Tests
python -m pytest                # 188 tests, ~1.2s
python -m pyflakes bot.py trading_bot.py risk_manager.py analyzer.py \
    detectors.py models.py persistence.py instruments.py accounts.py \
    backtest/*.py strategies/*.py tests/*.py

# Live (needs .env with TOPSTEP_USERNAME / TOPSTEP_API_KEY /
# TOPSTEP_ACCOUNT_ID / TOPSTEP_SYMBOL)
python trading_bot.py --strategy aplus --symbol CON.F.US.MNQ.M26

# Backtest (CSV)
python -m backtest.run --csv data.csv --strategy aplus --contract CON.F.US.MNQ.M26

# Backtest (live API)
python -m backtest.run --strategy aplus --days 30
```

CLI commands inside the running bot: `status` / `metrics` / `pause` / `resume`
/ `quit` (single-letter aliases work too).

## State files

- `state.json` (configurable via `BOT_STATE_FILE` env var): risk state only —
  trading_date, daily_pnl, trades_today, trade history. Saved after every
  closed trade, atomically (write-tmp-rename). Position state intentionally
  NOT persisted — broker is the source of truth on restart.

## Test conventions

- pytest with `asyncio_mode = auto` in `pytest.ini`. Use `@pytest.mark.asyncio`
  for async tests (most strategy/backtest tests are sync though).
- Real SDK calls are mocked. `tests/test_bot.py::TestPlaceBracketOrder`
  patches `b._client.orders.place = AsyncMock(...)`.
- `tests/test_persistence.py` uses pytest's `tmp_path` fixture for filesystem
  side effects.
- `tests/test_backtest_e2e.py` exercises the full CSV→engine→reporter pipeline.
- **Don't add `hasattr(strategy, "reset_state")` guards** — `BaseStrategy`
  provides a default no-op. Adding the guard is the symptom of forgetting
  this guarantee.

## History (the 6-phase fixup arc)

Project was audited against an initial state with ~30 bugs spanning correctness,
risk, and architecture. Fix arc:

- **Phase 0 — Scaffolding**: pyproject.toml + py-modules list (don't forget
  this when adding a new top-level .py file!), requirements pinning,
  `instruments.py` for tick/value lookups.
- **Phase 1 — Pure-logic bugs**: `analyzer.list.high` AttributeError, FVG
  formula, RiskManager wrong tick value, candle aggregation `.minute`-only
  comparison, f-string syntax error.
- **Phase 2 — Big architectural rework**: `BrokerState` mirror of broker truth,
  server-side bracket orders via `Bracket(ticks=…)`, fill-driven entry that
  awaits broker confirmation before setting local position, `contracts.search_by_id`
  instead of hard-coded text search, account_id int coercion. *Single biggest
  change in the codebase.*
- **Phase 3 — Resilience**: reconnect tracking (`is_connected`, reconnect
  callbacks → `_resync_state`), persistence with atomic save/load, daily
  rollover that survives restarts.
- **Phase 4 — Cleanup**: `APlusStrategy` properly inherits `BaseStrategy`,
  dropped `sys.path.insert` hacks (project is properly installable now),
  pyflakes clean. **Also caught a Phase 2 bug**: `reset_state` between every
  buy/sell pass had been silently preventing multi-bar A+ setups.
- **Phase 5 — Backtester correctness**: open-at-EOF positions excluded from
  realized balance, Sharpe annualized by timeframe (lookup table for futures
  23-hr session), backtester now uses the SAME `RiskManager`+`Instrument` as
  live, RiskManager clock injected so daily caps roll per trading-day in data.
- **Phase 6 — Validation**: CSV E2E test, `on_account` wired (live balance
  updates → risk sizing), `stop()` cancels background tasks immediately
  instead of waiting 1s.

### Patterns learned (don't repeat)

- **My own self-review traps:** at the end of each phase I reviewed the work
  before moving on. Phases 2, 3, 4, 5 all caught a real bug in the review
  pass — but Phase 2's review missed the `reset_state`-between-passes bug
  that Phase 4 then caught. Lesson encoded in code: when adding a "fix" that
  asserts new behavior, *also* write a positive test for the prior intended
  behavior (here: a multi-bar setup forming).
- **A test that can't fail under the bug doesn't prove correctness.** Phase 5
  had a `test_daily_trade_limit_blocks_further_entries` test that passed under
  both the wall-clock and bar-time variants because all its bars were within
  "today." Always design tests where the bug's expected output ≠ the fix's
  expected output.
- **Whenever you add a new top-level `.py` file, add it to `pyproject.toml`'s
  `py-modules` list AND reinstall (`pip install -e .`).** Otherwise it works
  inside the project dir (cwd fallback) but breaks for any user who runs
  the bot from a different directory.

## Pending / known limitations

### Things only the user can do
1. **Live smoke test on Topstep demo.** Until this runs, the SDK wire-format
   assumptions (Bracket type encoding, SignalR payload schema) are educated
   guesses. See the procedure inline in conversation history.
2. **Real-data backtest.** `python -m backtest.run --strategy aplus --days 30`
   needs valid `.env` credentials. The mechanical pipeline works (188 tests
   prove it); whether A+ actually generates profitable signals on real MNQ
   price action is unknown.
3. **TopstepX rules thresholds** — exact account-stage drawdown limits and
   session cutoffs (typically 4:10 PM ET) vary by eval/funded/PA account; the
   user knows their own.

### Things deferred (we know about them, none are blockers)
- **Backtester uses `candle.close` for SL/TP touch detection** — should use
  `bar.high/low` for realistic intra-bar fill. Conservative bias (underreports
  exit frequency).
- **PnL on close estimated from `last_price`** instead of actual fill price
  from the trades stream. The brackets execute server-side so the broker
  knows the real fill; we could wire `on_trade` to capture it.
- **`state.json` default path is relative to cwd** — set `BOT_STATE_FILE`
  env var for absolute path. Documented but a footgun.
- **No CI workflow / no mypy** — would catch the next class of regressions
  earlier.
- **Only one strategy registered** (`aplus`). `strategies/template.py` is a
  copy-paste starter for a second one.
- **Credentials live in `.env`** (gitignored). Production deployment should
  use an OS keyring or env-only loading.

## Don't do (anti-patterns this repo has explicitly rejected)

- Don't put `sys.path.insert(...)` in submodules. Use `pip install -e .`
  and the `py-modules` list.
- Don't compute `risk = abs(entry-stop) * tick_value` — that's dimensionally
  wrong. Use `dollars_per_contract(entry, stop, instrument)` from
  `instruments.py`.
- Don't set `self.position = Position(...)` before awaiting broker fill
  confirmation. Use `_enter_position` → `_wait_for_terminal` flow.
- Don't send orders without `stop_loss_bracket` and `take_profit_bracket`
  attached. Naked orders + bot crash = blown eval.
- Don't add `reset_state` calls between buy and sell passes in
  `_process_candle`. The strategy needs cross-bar state.
- Don't compute Sharpe with hardcoded `sqrt(252)`. Use the `BARS_PER_YEAR`
  lookup in `backtest/engine.py`.
- Don't use `datetime.now()` in `RiskManager._roll_day_if_needed` for backtest
  — use the injected `clock` parameter, which the Backtester sets to
  current bar's timestamp.
