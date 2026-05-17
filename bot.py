import inspect
import logging
import math
from typing import Any, Awaitable, Callable, Optional, Union

from topstep import (
    Account,
    Bracket,
    Order,
    OrderSide,
    OrderType,
    PlaceOrderRequest,
    Position,
    TopstepClient,
)

from instruments import Instrument, get_instrument

log = logging.getLogger(__name__)


MarketCallback = Callable[[float, float], None]
OrderCallback = Callable[[Order], None]
PositionCallback = Callable[[Position], None]
AccountCallback = Callable[[Account], None]
ReconnectCallback = Callable[[], Union[None, Awaitable[None]]]


def _extract_payload(args: tuple) -> Optional[dict]:
    """Locate the model payload inside a SignalR *args tuple.

    Real events come through as e.g. (action, data_dict) or (data_dict,)
    or wrapped in {"action": "Insert", "data": {...}}.
    """
    for arg in args:
        if isinstance(arg, dict):
            inner = arg.get("data")
            if isinstance(inner, dict):
                return inner
            return arg
    return None


class TopstepBroker:
    """Thin async wrapper around topstep-client-py.

    Owns the SDK client, the selected account, the resolved contract,
    and the instrument spec. Parses SignalR payloads into typed models
    before invoking user callbacks.
    """

    def __init__(self, username: str, api_key: str, account_id: int, contract_id: str):
        if not username or not api_key:
            raise ValueError("username and api_key are required")
        if not contract_id:
            raise ValueError("contract_id is required")
        try:
            self.account_id = int(account_id)
        except (TypeError, ValueError) as e:
            raise ValueError(f"account_id must be an integer-like value, got {account_id!r}") from e

        self.username = username
        self.api_key = api_key
        self.contract_id = contract_id
        self.instrument: Instrument = get_instrument(contract_id)

        self._client: Optional[TopstepClient] = None
        self._account = None
        self._contract = None

        self._market_callback: Optional[MarketCallback] = None
        self._order_callback: Optional[OrderCallback] = None
        self._position_callback: Optional[PositionCallback] = None
        self._account_callback: Optional[AccountCallback] = None
        self._user_reconnect_callback: Optional[ReconnectCallback] = None
        self._market_reconnect_callback: Optional[ReconnectCallback] = None

        self._user_connected = False
        self._market_connected = False
        self._user_connected_once = False
        self._market_connected_once = False

    @property
    def account(self):
        return self._account

    @property
    def contract(self):
        return self._contract

    @property
    def is_connected(self) -> bool:
        return self._user_connected and self._market_connected

    async def connect(self) -> None:
        log.info(f"Connecting to TopstepX as {self.username}…")
        self._client = await TopstepClient.create(
            username=self.username,
            api_key=self.api_key,
        )

        accounts = await self._client.accounts.search()
        self._account = next((a for a in accounts if a.id == self.account_id), None)
        if self._account is None:
            ids = [a.id for a in accounts]
            raise ValueError(f"Account {self.account_id} not found (visible accounts: {ids})")
        log.info(f"Using account {self._account.name} (id={self._account.id}, balance=${self._account.balance:,.2f})")

        self._contract = await self._client.contracts.search_by_id(self.contract_id)
        log.info(f"Using contract {self._contract.id} | {self._contract.description}")

        if not math.isclose(self._contract.tick_size, self.instrument.tick_size, rel_tol=1e-9):
            raise ValueError(
                f"Tick-size mismatch for {self.instrument.symbol}: "
                f"broker={self._contract.tick_size}, local instruments.py={self.instrument.tick_size}. "
                f"Update instruments.py before trading."
            )
        if not math.isclose(self._contract.tick_value, self.instrument.tick_value, rel_tol=1e-9):
            raise ValueError(
                f"Tick-value mismatch for {self.instrument.symbol}: "
                f"broker=${self._contract.tick_value}, local instruments.py=${self.instrument.tick_value}. "
                f"Update instruments.py before trading."
            )

        # Wire callbacks before connecting hubs — SDK stores them as attributes,
        # dispatched lazily so order doesn't matter for correctness, but this is clearer.
        self._client.user.on_order(self._dispatch_order)
        self._client.user.on_position(self._dispatch_position)
        self._client.user.on_account(self._dispatch_account)
        self._client.user.on_open(self._handle_user_open)
        self._client.user.on_close(self._handle_user_close)
        await self._client.user.connect()
        await self._client.user.subscribe_all(account_id=self.account_id)

        self._client.market.on_trade(self._dispatch_market)
        self._client.market.on_quote(self._dispatch_market)
        self._client.market.on_open(self._handle_market_open)
        self._client.market.on_close(self._handle_market_close)
        await self._client.market.connect()
        await self._client.market.subscribe_all(self.contract_id)

        log.info("Broker connected and subscribed")

    async def close(self) -> None:
        if self._client is None:
            return
        log.info("Disconnecting from TopstepX")
        try:
            await self._client.user.stop()
        except Exception:
            log.exception("Error stopping user hub")
        try:
            await self._client.market.stop()
        except Exception:
            log.exception("Error stopping market hub")
        try:
            await self._client.close()
        except Exception:
            log.exception("Error closing client")

    # --- Callback registration ---

    def on_market_data(self, callback: MarketCallback) -> None:
        self._market_callback = callback

    def on_order(self, callback: OrderCallback) -> None:
        self._order_callback = callback

    def on_position(self, callback: PositionCallback) -> None:
        self._position_callback = callback

    def on_account(self, callback: AccountCallback) -> None:
        self._account_callback = callback

    def on_user_reconnect(self, callback: ReconnectCallback) -> None:
        """Fired on every user-hub reconnect AFTER the initial connect."""
        self._user_reconnect_callback = callback

    def on_market_reconnect(self, callback: ReconnectCallback) -> None:
        """Fired on every market-hub reconnect AFTER the initial connect."""
        self._market_reconnect_callback = callback

    # --- Order operations ---

    async def place_bracket_order(
        self,
        side: str,
        size: int,
        stop_loss_price: float,
        take_profit_price: float,
        entry_type: str = "MARKET",
        entry_price: Optional[float] = None,
    ) -> int:
        """Place an entry order with attached stop-loss and take-profit brackets.

        Bracket distances are computed in ticks from `entry_price` (the signal's
        intended entry) and applied by the broker relative to the actual fill.
        Returns the broker order id.
        """
        if size <= 0:
            raise ValueError(f"size must be positive, got {size}")

        side_upper = side.upper()
        if side_upper == "BUY":
            side_enum = OrderSide.BUY
        elif side_upper == "SELL":
            side_enum = OrderSide.SELL
        else:
            raise ValueError(f"side must be BUY or SELL, got {side!r}")

        entry_upper = entry_type.upper()
        if entry_upper == "MARKET":
            entry_type_enum = OrderType.MARKET
            reference_price = entry_price
            limit_price = None
        elif entry_upper == "LIMIT":
            if entry_price is None:
                raise ValueError("LIMIT orders require entry_price")
            entry_type_enum = OrderType.LIMIT
            reference_price = entry_price
            limit_price = entry_price
        else:
            raise ValueError(f"entry_type must be MARKET or LIMIT, got {entry_type!r}")

        if reference_price is None:
            raise ValueError("entry_price is required to size brackets (use the signal's intended entry)")

        sl_ticks = self._price_to_ticks(reference_price, stop_loss_price)
        tp_ticks = self._price_to_ticks(reference_price, take_profit_price)
        if sl_ticks <= 0:
            raise ValueError(f"stop_loss_price must differ from entry: {stop_loss_price} vs {reference_price}")
        if tp_ticks <= 0:
            raise ValueError(f"take_profit_price must differ from entry: {take_profit_price} vs {reference_price}")

        request = PlaceOrderRequest(
            account_id=self.account_id,
            contract_id=self.contract_id,
            type=entry_type_enum,
            side=side_enum,
            size=size,
            limit_price=limit_price,
            stop_loss_bracket=Bracket(ticks=sl_ticks, type=int(OrderType.STOP)),
            take_profit_bracket=Bracket(ticks=tp_ticks, type=int(OrderType.LIMIT)),
        )

        log.info(
            f"Placing {entry_upper} {side_upper} {size} {self.contract_id} "
            f"@ {reference_price} | SL {sl_ticks}t TP {tp_ticks}t"
        )
        order_id = await self._client.orders.place(request)
        log.info(f"Order accepted: id={order_id}")
        return order_id

    async def cancel_order(self, order_id: int) -> None:
        await self._client.orders.cancel(self.account_id, order_id)

    async def close_position(self) -> None:
        await self._client.positions.close(self.account_id, self.contract_id)

    async def get_open_positions(self) -> list[Position]:
        return await self._client.positions.search_open(self.account_id)

    async def get_open_orders(self) -> list[Order]:
        return await self._client.orders.search_open(self.account_id)

    # --- Internal dispatch ---

    def _price_to_ticks(self, ref_price: float, target_price: float) -> int:
        return round(abs(ref_price - target_price) / self.instrument.tick_size)

    def _dispatch_order(self, *args: Any) -> None:
        if self._order_callback is None:
            return
        payload = _extract_payload(args)
        if payload is None:
            log.warning(f"Order event with no parseable payload: {args!r}")
            return
        try:
            order = Order.model_validate(payload)
        except Exception:
            log.exception(f"Failed to parse Order from payload: {payload!r}")
            return
        try:
            self._order_callback(order)
        except Exception:
            log.exception("Order callback raised")

    def _dispatch_position(self, *args: Any) -> None:
        if self._position_callback is None:
            return
        payload = _extract_payload(args)
        if payload is None:
            log.warning(f"Position event with no parseable payload: {args!r}")
            return
        try:
            position = Position.model_validate(payload)
        except Exception:
            log.exception(f"Failed to parse Position from payload: {payload!r}")
            return
        try:
            self._position_callback(position)
        except Exception:
            log.exception("Position callback raised")

    def _dispatch_account(self, *args: Any) -> None:
        if self._account_callback is None:
            return
        payload = _extract_payload(args)
        if payload is None:
            log.warning(f"Account event with no parseable payload: {args!r}")
            return
        try:
            account = Account.model_validate(payload)
        except Exception:
            log.exception(f"Failed to parse Account from payload: {payload!r}")
            return
        try:
            self._account_callback(account)
        except Exception:
            log.exception("Account callback raised")

    def _dispatch_market(self, *args: Any) -> None:
        if self._market_callback is None:
            return
        price, volume = _parse_market_tick(args)
        if price is None:
            return
        try:
            self._market_callback(price, volume)
        except Exception:
            log.exception("Market callback raised")

    async def _handle_user_open(self) -> None:
        self._user_connected = True
        if not self._user_connected_once:
            self._user_connected_once = True
            return
        log.warning("User hub reconnected — resyncing")
        if self._user_reconnect_callback is not None:
            try:
                result = self._user_reconnect_callback()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                log.exception("User reconnect callback raised")

    def _handle_user_close(self) -> None:
        self._user_connected = False
        log.warning("User hub disconnected")

    async def _handle_market_open(self) -> None:
        self._market_connected = True
        if not self._market_connected_once:
            self._market_connected_once = True
            return
        log.warning("Market hub reconnected")
        if self._market_reconnect_callback is not None:
            try:
                result = self._market_reconnect_callback()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                log.exception("Market reconnect callback raised")

    def _handle_market_close(self) -> None:
        self._market_connected = False
        log.warning("Market hub disconnected")


def _parse_market_tick(args: tuple) -> tuple[Optional[float], float]:
    """Extract (price, volume) from a market SignalR event payload."""
    payload = None
    for arg in args:
        if isinstance(arg, dict):
            payload = arg
            break
        if hasattr(arg, "price"):
            payload = arg
            break

    if payload is None:
        return None, 0.0

    if isinstance(payload, dict):
        price = payload.get("price", payload.get("last"))
        volume = payload.get("volume", 0)
    else:
        price = getattr(payload, "price", None)
        volume = getattr(payload, "volume", 0)

    if price is None:
        return None, 0.0
    try:
        return float(price), float(volume or 0)
    except (TypeError, ValueError):
        return None, 0.0
