"""Convert trading signals into MT5 orders."""
from __future__ import annotations

import time
from dataclasses import dataclass, asdict
from typing import Any, Dict, Optional

import MetaTrader5 as mt5  # type: ignore

from .config import settings
from .logger import get_user_logger
from .mt5_connector import MT5Connector


class TradeError(RuntimeError):
    pass


@dataclass
class TradeRequest:
    user_id: str
    symbol: str
    action: str            # "BUY" or "SELL"
    lot: float
    sl: Optional[float] = None
    tp: Optional[float] = None
    deviation: Optional[int] = None
    magic: Optional[int] = None
    comment: str = "gateway"
    request_id: Optional[str] = None

    def normalized_action(self) -> str:
        a = self.action.strip().upper()
        if a not in {"BUY", "SELL"}:
            raise TradeError(f"invalid action: {self.action}")
        return a


@dataclass
class TradeResult:
    ok: bool
    retcode: int
    message: str
    order: Optional[int] = None
    deal: Optional[int] = None
    price: Optional[float] = None
    volume: Optional[float] = None
    request_id: Optional[str] = None
    raw: Dict[str, Any] = None  # type: ignore[assignment]

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        return d


class TradingEngine:
    """Executes signals on the MT5 terminal owned by the given connector."""

    def __init__(self, connector: MT5Connector):
        self.connector = connector
        self.log = get_user_logger(connector.user_id)

    # ------------------------------------------------------------------
    def _ensure_symbol(self, symbol: str) -> None:
        info = mt5.symbol_info(symbol)
        if info is None:
            raise TradeError(f"symbol not found: {symbol}")
        if not info.visible:
            if not mt5.symbol_select(symbol, True):
                raise TradeError(f"failed to select symbol: {symbol}")

    # ------------------------------------------------------------------
    def _current_price(self, symbol: str, side: str) -> float:
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise TradeError(f"no tick data for {symbol}")
        return tick.ask if side == "BUY" else tick.bid

    # ------------------------------------------------------------------
    def execute(self, req: TradeRequest) -> TradeResult:
        if not self.connector.ensure_alive():
            raise TradeError("MT5 connection not available")

        side = req.normalized_action()
        self._ensure_symbol(req.symbol)
        price = self._current_price(req.symbol, side)

        order_type = mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL
        mt5_req: Dict[str, Any] = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": req.symbol,
            "volume": float(req.lot),
            "type": order_type,
            "price": price,
            "deviation": req.deviation or settings.default_deviation,
            "magic": req.magic or settings.default_magic,
            "comment": req.comment[:31],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._pick_filling(req.symbol),
        }
        if req.sl is not None:
            mt5_req["sl"] = float(req.sl)
        if req.tp is not None:
            mt5_req["tp"] = float(req.tp)

        last: Optional[Any] = None
        for attempt in range(1, settings.max_trade_attempts + 1):
            # Refresh price each attempt to avoid requotes
            mt5_req["price"] = self._current_price(req.symbol, side)
            self.log.info(
                "send order attempt=%d %s %s lot=%s price=%.5f sl=%s tp=%s",
                attempt, side, req.symbol, req.lot,
                mt5_req["price"], req.sl, req.tp,
            )
            result = mt5.order_send(mt5_req)
            last = result

            if result is None:
                code, msg = mt5.last_error()
                self.log.error("order_send returned None: %s %s", code, msg)
                time.sleep(0.3)
                continue

            if result.retcode == mt5.TRADE_RETCODE_DONE:
                self.log.info(
                    "order filled ticket=%s deal=%s price=%.5f vol=%s",
                    result.order, result.deal, result.price, result.volume,
                )
                return TradeResult(
                    ok=True,
                    retcode=result.retcode,
                    message="filled",
                    order=result.order,
                    deal=result.deal,
                    price=result.price,
                    volume=result.volume,
                    request_id=req.request_id,
                    raw=result._asdict(),
                )

            # Retry only on transient conditions
            if result.retcode in {
                mt5.TRADE_RETCODE_REQUOTE,
                mt5.TRADE_RETCODE_PRICE_CHANGED,
                mt5.TRADE_RETCODE_PRICE_OFF,
                mt5.TRADE_RETCODE_CONNECTION,
                mt5.TRADE_RETCODE_TIMEOUT,
            }:
                self.log.warning(
                    "transient retcode=%s (%s) — retrying",
                    result.retcode, getattr(result, "comment", ""),
                )
                time.sleep(0.4)
                continue

            # Non-retryable
            break

        retcode = getattr(last, "retcode", -1)
        msg = getattr(last, "comment", "order_send failed")
        self.log.error("order failed retcode=%s msg=%s", retcode, msg)
        return TradeResult(
            ok=False,
            retcode=retcode,
            message=msg,
            request_id=req.request_id,
            raw=last._asdict() if last else {},
        )

    # ------------------------------------------------------------------
    @staticmethod
    def _pick_filling(symbol: str) -> int:
        info = mt5.symbol_info(symbol)
        # filling_mode is a bitmask of allowed modes
        mode = getattr(info, "filling_mode", 0) if info else 0
        if mode & 1:  # FOK
            return mt5.ORDER_FILLING_FOK
        if mode & 2:  # IOC
            return mt5.ORDER_FILLING_IOC
        return mt5.ORDER_FILLING_RETURN
