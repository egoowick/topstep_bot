import argparse
import asyncio
import logging
import os
import queue as threading_queue
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from topstep import Account, Order, OrderStatus
from topstep import Position as BrokerPosition

from bot import TopstepBroker
from instruments import get_instrument
from models import Candle, Position
from persistence import load_state, save_state
from risk_manager import RiskConfig, RiskManager


STATE_FILE_DEFAULT = "state.json"
STATE_FORMAT_VERSION = 1


# Tight risk profile for first-time live smoke testing on a Topstep account.
# Allows max 1 contract, $500/day loss cap, $300 max risk per trade so a
# 15-pt NQ stop ($300) is just within budget. R:R 2.0 is the strategy default.
SMOKE_RISK_CONFIG = RiskConfig(
    risk_per_trade_pct=0.002,
    max_risk_per_trade=300.0,
    max_daily_loss=500.0,
    max_trades_per_day=2,
    max_position_size=1,
    min_r_r_ratio=2.0,
)


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)


TERMINAL_ORDER_STATUSES = {
    OrderStatus.FILLED,
    OrderStatus.CANCELLED,
    OrderStatus.REJECTED,
    OrderStatus.EXPIRED,
}

ENTRY_FILL_TIMEOUT_SECONDS = 30
FILL_POLL_INTERVAL_SECONDS = 0.1


def _floor_to_period(ts: datetime, period_seconds: int) -> datetime:
    epoch = datetime(1970, 1, 1, tzinfo=ts.tzinfo) if ts.tzinfo else datetime(1970, 1, 1)
    elapsed = int((ts - epoch).total_seconds())
    floored = (elapsed // period_seconds) * period_seconds
    return epoch + timedelta(seconds=floored)


def aggregate_tick(
    candles,
    price: float,
    volume: float,
    timestamp: datetime,
    period_seconds: int = 60,
) -> None:
    """Append a new candle or extend the current one based on the period bucket.

    Mutates `candles` in place.
    """
    bucket = _floor_to_period(timestamp, period_seconds)
    if candles and _floor_to_period(candles[-1].timestamp, period_seconds) == bucket:
        last = candles[-1]
        last.high = max(last.high, price)
        last.low = min(last.low, price)
        last.close = price
        last.volume += volume
    else:
        candles.append(Candle(
            timestamp=bucket,
            open=price,
            high=price,
            low=price,
            close=price,
            volume=volume,
        ))


@dataclass
class BrokerState:
    """Mirror of the broker's view of our account/orders/positions.

    Updated only from broker callbacks. `TradingBot.position` is derived
    from `positions[contract_id]` — never set optimistically.
    """
    account_balance: float = 0.0
    positions: dict[str, BrokerPosition] = field(default_factory=dict)
    orders: dict[int, Order] = field(default_factory=dict)


class TradingBot:
    def __init__(
        self,
        username: str,
        api_key: str,
        account_id: int,
        contract_id: str,
        state_path: Optional[Path] = None,
        risk_config: Optional[RiskConfig] = None,
    ):
        if not contract_id:
            raise ValueError("contract_id is required")
        self.contract_id = contract_id
        self.username = username
        self.api_key = api_key
        self.account_id = account_id
        self.broker = TopstepBroker(username, api_key, account_id, contract_id)
        self.broker_state = BrokerState()
        self.risk_config = risk_config or RiskConfig()
        self.strategy = None
        self.strategy_name = ""
        self.risk: Optional[RiskManager] = None
        self.candles: deque = deque(maxlen=200)
        self.position: Optional[Position] = None
        self.running: bool = False
        self._paused: bool = False
        self.last_price: Optional[float] = None
        self._market_queue: Optional[asyncio.Queue] = None
        self._cmd_queue: threading_queue.Queue = threading_queue.Queue()
        self._first_market_data_logged = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._entry_in_flight: bool = False
        self._background_tasks: list[asyncio.Task] = []
        self.state_path: Path = Path(state_path or os.getenv("BOT_STATE_FILE", STATE_FILE_DEFAULT))

    def set_strategy(self, strategy_instance) -> None:
        self.strategy = strategy_instance
        self.strategy_name = strategy_instance.name
        log.info(f"Strategy loaded: {self.strategy_name}")

    async def start(self) -> None:
        self.running = True
        self._market_queue = asyncio.Queue(maxsize=500)
        self._loop = asyncio.get_running_loop()

        self.broker.on_market_data(self._handle_market_data)
        self.broker.on_order(self._handle_order_update)
        self.broker.on_position(self._handle_position_update)
        self.broker.on_account(self._handle_account_update)
        self.broker.on_user_reconnect(self._resync_state)
        await self.broker.connect()

        self.broker_state.account_balance = float(self.broker.account.balance)
        self.risk = RiskManager(
            self.risk_config,
            instrument=get_instrument(self.contract_id),
        )
        self._load_persisted_state()

        # Reconcile any pre-existing broker state
        for pos in await self.broker.get_open_positions():
            self.broker_state.positions[pos.contract_id] = pos
            if pos.contract_id == self.contract_id:
                log.warning(
                    f"Pre-existing position on {pos.contract_id}: size={pos.size}, "
                    f"avg={pos.average_price} — bot will not enter until this closes"
                )

        log.info(
            f"Bot started | Strategy: {self.strategy_name} | "
            f"Symbol: {self.contract_id} | Balance: ${self.broker_state.account_balance:,.2f}"
        )
        self._background_tasks = [
            asyncio.create_task(self._process_market_queue(), name="market_queue"),
            asyncio.create_task(self._process_commands(), name="commands"),
        ]

    # --- Callback handlers (typed) ---

    def _handle_market_data(self, price: float, volume: float) -> None:
        self.last_price = price
        try:
            self._market_queue.put_nowait({"price": price, "volume": volume})
        except asyncio.QueueFull:
            try:
                self._market_queue.get_nowait()
                self._market_queue.put_nowait({"price": price, "volume": volume})
            except (asyncio.QueueEmpty, asyncio.QueueFull):
                pass
        if not self._first_market_data_logged:
            log.info(f"first market tick received: price={price}")
            self._first_market_data_logged = True

    def _handle_order_update(self, order: Order) -> None:
        self.broker_state.orders[order.id] = order
        log.info(
            f"Order {order.id}: {order.status.name} {order.side.name} "
            f"size={order.size} filled={order.fill_volume}@{order.filled_price}"
        )

    def _handle_account_update(self, account: Account) -> None:
        # Updates can arrive for accounts other than ours (rare). Only react to ours.
        if account.id != self.account_id:
            return
        previous = self.broker_state.account_balance
        self.broker_state.account_balance = float(account.balance)
        if previous != account.balance:
            log.info(
                f"Account balance updated: ${previous:,.2f} -> ${account.balance:,.2f}"
            )

    def _handle_position_update(self, position: BrokerPosition) -> None:
        if position.size == 0:
            self.broker_state.positions.pop(position.contract_id, None)
            if position.contract_id == self.contract_id and self.position is not None:
                pnl = self._close_local_position()
                outcome = self._classify_outcome(pnl)
                if self.risk is not None:
                    self.risk.record_trade(pnl, outcome)
                    self._save_persisted_state()
                log.info(f"Position closed by broker: {outcome} PnL ~${pnl:.2f}")
        else:
            self.broker_state.positions[position.contract_id] = position

    # --- Candle processing & entry flow ---

    async def _process_market_queue(self) -> None:
        while self.running:
            try:
                data = await asyncio.wait_for(self._market_queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            try:
                aggregate_tick(
                    self.candles, data["price"], data["volume"], datetime.now()
                )
                await self._process_candle()
            except Exception:
                log.exception("Market queue processing error")

    async def _process_candle(self) -> None:
        if (
            self._paused
            or len(self.candles) < 10
            or self.risk is None
            or self.strategy is None
        ):
            return
        if self.position is not None:
            return  # broker brackets handle exits
        if self.contract_id in self.broker_state.positions:
            return  # broker has a position the bot didn't open — don't double up
        if self._entry_in_flight:
            return
        if not self.broker.is_connected:
            return  # don't trade while disconnected from broker
        if not self.risk.can_open_position():
            return

        candles_snapshot = list(self.candles)
        # NOTE: do not reset_state between passes. The strategy may need to remember
        # state across bars (e.g., A+ waits for sweep → reclaim across multiple bars).
        # State is reset after a position closes; cross-pass leakage is filtered by
        # the strategy's own direction checks.
        for direction in ("buy", "sell"):
            signal = self.strategy.on_candle(candles_snapshot, direction)
            if signal is None or not self.risk.validate_signal(signal):
                continue
            size = self.risk.calculate_position_size(
                signal, self.broker_state.account_balance
            )
            if size <= 0:
                log.warning(f"Sizing returned {size} — skipping signal")
                continue
            self._entry_in_flight = True
            try:
                await self._enter_position(direction, size, signal)
            finally:
                self._entry_in_flight = False
            return  # one attempt per candle

    async def _enter_position(self, direction: str, size: int, signal) -> None:
        try:
            order_id = await self.broker.place_bracket_order(
                side=direction.upper(),
                size=size,
                stop_loss_price=signal.stop_loss,
                take_profit_price=signal.target,
                entry_type="LIMIT",
                entry_price=signal.entry_price,
            )
        except Exception:
            log.exception(f"Failed to place {direction.upper()} order")
            return

        order = await self._wait_for_terminal(order_id, ENTRY_FILL_TIMEOUT_SECONDS)
        if order is None:
            log.warning(
                f"Order {order_id} not in terminal state after "
                f"{ENTRY_FILL_TIMEOUT_SECONDS}s — cancelling"
            )
            try:
                await self.broker.cancel_order(order_id)
            except Exception:
                log.exception("Failed to cancel pending order")
            return

        if order.status != OrderStatus.FILLED:
            log.warning(f"Order {order_id} terminal={order.status.name} — no fill")
            return

        broker_pos = self.broker_state.positions.get(self.contract_id)
        fill_price = (
            order.filled_price
            if order.filled_price is not None
            else (broker_pos.average_price if broker_pos else signal.entry_price)
        )
        fill_size = order.fill_volume or (broker_pos.size if broker_pos else size)

        self.position = Position(
            entry_price=fill_price,
            direction=signal.direction,
            size=fill_size,
            stop_loss=signal.stop_loss,
            target=signal.target,
            opened_at=signal.timestamp,
        )
        log.info(
            f"ENTRY CONFIRMED: {direction.upper()} {fill_size} {self.contract_id} "
            f"@ {fill_price:.2f} | SL {signal.stop_loss:.2f} TP {signal.target:.2f}"
        )

    async def _resync_state(self) -> None:
        """Re-fetch positions and orders from the broker after a reconnect.

        Detects positions closed while disconnected and records the trade locally.
        """
        log.info("Resyncing broker state after reconnect")
        try:
            positions = await self.broker.get_open_positions()
        except Exception:
            log.exception("Failed to fetch open positions during resync")
            return

        fresh_ids = {p.contract_id for p in positions}
        # Update / add fresh positions
        self.broker_state.positions = {p.contract_id: p for p in positions}

        # Detect our local position closing while disconnected
        if self.position is not None and self.contract_id not in fresh_ids:
            log.warning(
                f"Local position on {self.contract_id} is gone at broker — "
                f"recording close (PnL estimated from last_price)"
            )
            pnl = self._close_local_position()
            outcome = self._classify_outcome(pnl)
            if self.risk is not None:
                self.risk.record_trade(pnl, outcome)
                self._save_persisted_state()

        # Refresh open orders
        try:
            orders = await self.broker.get_open_orders()
        except Exception:
            log.exception("Failed to fetch open orders during resync")
            return
        for order in orders:
            self.broker_state.orders[order.id] = order

        log.info(
            f"Resync complete: {len(self.broker_state.positions)} positions, "
            f"{len(orders)} open orders"
        )

    async def _wait_for_terminal(self, order_id: int, timeout: float) -> Optional[Order]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            order = self.broker_state.orders.get(order_id)
            if order is not None and order.status in TERMINAL_ORDER_STATUSES:
                return order
            await asyncio.sleep(FILL_POLL_INTERVAL_SECONDS)
        return self.broker_state.orders.get(order_id)

    def _close_local_position(self) -> float:
        if self.position is None or self.last_price is None:
            pnl = 0.0
        else:
            self.position.update_pnl(self.last_price)
            pnl = self.position.pnl * self.broker.instrument.point_value
        self.position = None
        if self.strategy is not None:
            self.strategy.reset_state()
        return pnl

    def _classify_outcome(self, pnl: float) -> str:
        if pnl > 0:
            return "target_hit"
        if pnl < 0:
            return "stopped_out"
        return "scratch"

    # --- Persistence ---

    def _load_persisted_state(self) -> None:
        data = load_state(self.state_path)
        if data is None:
            log.info(f"No persisted state at {self.state_path} — starting fresh")
            return
        if data.get("version") != STATE_FORMAT_VERSION:
            log.warning(
                f"State file version {data.get('version')} != expected {STATE_FORMAT_VERSION} "
                f"— ignoring persisted state"
            )
            return
        risk_data = data.get("risk_state")
        if risk_data and self.risk is not None:
            try:
                self.risk.load_from_dict(risk_data)
                log.info(
                    f"Loaded persisted risk state from {self.state_path}: "
                    f"date={self.risk.state.trading_date} "
                    f"daily_pnl=${self.risk.state.daily_pnl:.2f} "
                    f"trades={self.risk.state.trades_today}"
                )
            except (KeyError, ValueError):
                log.exception("Failed to deserialize risk state — starting fresh")

    def _save_persisted_state(self) -> None:
        if self.risk is None:
            return
        try:
            save_state(self.state_path, {
                "version": STATE_FORMAT_VERSION,
                "saved_at": datetime.now().isoformat(),
                "risk_state": self.risk.to_dict(),
            })
        except OSError:
            log.exception(f"Failed to save state to {self.state_path}")

    # --- Command loop ---

    async def _process_commands(self) -> None:
        while self.running:
            try:
                cmd = await asyncio.to_thread(self._cmd_queue.get, True, 1.0)
            except threading_queue.Empty:
                continue
            try:
                await self._execute_command(cmd)
            except Exception:
                log.exception("Command processing error")

    async def _execute_command(self, cmd: str) -> None:
        stripped = cmd.strip().lower()
        if stripped in ("quit", "q", "exit"):
            log.info("Quit command received")
            self._paused = True
            await self.stop()
        elif stripped in ("pause", "p"):
            self._paused = True
            log.info("Bot PAUSED — type 'resume' to continue")
        elif stripped in ("resume", "r"):
            self._paused = False
            log.info("Bot RESUMED")
        elif stripped in ("metrics", "m"):
            self._print_metrics()
        elif stripped in ("status", "s"):
            state = "PAUSED" if self._paused else "RUNNING"
            print(
                f"\nStrategy: {self.strategy_name} | Bot {state} | "
                f"Candles: {len(self.candles)} | Open position: {'YES' if self.position else 'NO'}"
            )
        elif stripped in ("help", "h", "?"):
            print("\nCommands: status (s) | metrics (m) | pause (p) | resume (r) | quit (q)")
        else:
            print("Unknown command. Type 'help' for options.")

    def _print_metrics(self) -> None:
        balance = self.broker_state.account_balance or 0.0
        candles_count = len(self.candles)
        last = self.last_price
        strategy_name = self.strategy_name or "Unknown"

        daily_pnl = 0.0
        trades_today = 0
        if self.risk is not None:
            daily_pnl = self.risk.state.daily_pnl
            trades_today = self.risk.state.trades_today

        print(f"\n{'=' * 50}")
        print(f"  {strategy_name.upper()} BOT METRICS")
        print(f"{'=' * 50}")
        print(f"  Account Balance:  ${balance:,.2f}")
        print(f"  Daily P&L:        ${daily_pnl:,.2f}")
        print(f"  Trades Today:     {trades_today}")
        print(f"  Open Position:    {'YES' if self.position else 'NO'}")
        if self.position is not None:
            direction = "LONG" if self.position.direction.value == "bullish" else "SHORT"
            self.position.update_pnl(last or 0)
            last_display = last if last else 0.0
            delta = last_display - self.position.entry_price if last else 0.0
            pnl_dollars = self.position.pnl * self.broker.instrument.point_value
            print(f"  Position:         {direction} {self.position.size} @ {self.position.entry_price:.2f}")
            print(f"  Current P&L:      ${pnl_dollars:,.2f}")
            print(f"  Last / Δ:         {last_display:.2f}  ({delta:+.2f})")
        print(f"  Candles Loaded:   {candles_count}")
        print(f"  Last Price:       {last if last else 'N/A'}")
        print(f"{'=' * 50}\n")

    async def stop(self) -> None:
        self.running = False
        # Cancel background tasks immediately so shutdown doesn't wait the full
        # 1s timeout on the next queue.get() iteration.
        for task in self._background_tasks:
            if not task.done():
                task.cancel()
        for task in self._background_tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._background_tasks.clear()

        if self.position is not None:
            log.info("Closing open position on shutdown...")
            try:
                await self.broker.close_position()
            except Exception:
                log.exception("Failed to close position on shutdown")
        await self.broker.close()
        log.info("Bot stopped")


def _stdin_reader(cmd_queue: threading_queue.Queue) -> None:
    while True:
        try:
            line = input()
            cmd_queue.put(line)
        except (EOFError, OSError):
            cmd_queue.put("quit")
            break


async def main() -> None:
    parser = argparse.ArgumentParser(description="Topstep Trading Bot")
    parser.add_argument(
        "--strategy", "-s",
        default=os.getenv("BOT_STRATEGY", "aplus"),
        help="Strategy name (default: aplus)",
    )
    parser.add_argument(
        "--symbol",
        default=os.getenv("TOPSTEP_SYMBOL"),
        help="Contract symbol (env: TOPSTEP_SYMBOL)",
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="Use tight smoke-test risk profile (size=1, $500/day cap, max 2 trades)",
    )
    args = parser.parse_args()

    load_dotenv()

    from strategies import get_strategy

    username = os.getenv("TOPSTEP_USERNAME")
    api_key = os.getenv("TOPSTEP_API_KEY")
    account_id = os.getenv("TOPSTEP_ACCOUNT_ID")
    symbol = args.symbol or os.getenv("TOPSTEP_SYMBOL")

    missing = [
        name for name, val in [
            ("TOPSTEP_USERNAME", username),
            ("TOPSTEP_API_KEY", api_key),
            ("TOPSTEP_ACCOUNT_ID", account_id),
            ("TOPSTEP_SYMBOL", symbol),
        ]
        if not val
    ]
    if missing:
        log.error(f"Missing required environment variables: {', '.join(missing)}")
        return

    strategy_cls = get_strategy(args.strategy)
    strategy_instance = strategy_cls()

    risk_cfg = SMOKE_RISK_CONFIG if args.smoke else RiskConfig()
    if args.smoke:
        log.warning(
            "SMOKE risk profile enabled: size=1, max_risk_per_trade=$%.0f, "
            "max_daily_loss=$%.0f, max_trades_per_day=%d",
            risk_cfg.max_risk_per_trade,
            risk_cfg.max_daily_loss,
            risk_cfg.max_trades_per_day,
        )

    bot = TradingBot(
        username=username,
        api_key=api_key,
        account_id=account_id,
        contract_id=symbol,
        risk_config=risk_cfg,
    )
    bot.set_strategy(strategy_instance)

    reader_thread = threading.Thread(target=_stdin_reader, args=(bot._cmd_queue,), daemon=True)
    reader_thread.start()

    try:
        await bot.start()
        print(f"\nStrategy: {bot.strategy_name}")
        print("Commands: status | metrics | pause | resume | quit")
        print("Bot is LIVE — type 'quit' to stop\n")
        while bot.running:
            await asyncio.sleep(1)
    except KeyboardInterrupt:
        log.info("Shutdown signal received")
    finally:
        await bot.stop()


if __name__ == "__main__":
    asyncio.run(main())
