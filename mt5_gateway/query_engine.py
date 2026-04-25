"""Read-side + position management operations against the attached MT5 terminal.

Runs inside the per-user worker process (singleton MT5 connection).
All functions return plain JSON-serializable dicts / lists.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import MetaTrader5 as mt5  # type: ignore

from .config import settings


# ---------------------------------------------------------------------------
# Timeframe map (string -> MT5 constant)
# ---------------------------------------------------------------------------
TIMEFRAMES: Dict[str, int] = {
    "M1":  mt5.TIMEFRAME_M1,
    "M2":  mt5.TIMEFRAME_M2,
    "M3":  mt5.TIMEFRAME_M3,
    "M4":  mt5.TIMEFRAME_M4,
    "M5":  mt5.TIMEFRAME_M5,
    "M6":  mt5.TIMEFRAME_M6,
    "M10": mt5.TIMEFRAME_M10,
    "M12": mt5.TIMEFRAME_M12,
    "M15": mt5.TIMEFRAME_M15,
    "M20": mt5.TIMEFRAME_M20,
    "M30": mt5.TIMEFRAME_M30,
    "H1":  mt5.TIMEFRAME_H1,
    "H2":  mt5.TIMEFRAME_H2,
    "H3":  mt5.TIMEFRAME_H3,
    "H4":  mt5.TIMEFRAME_H4,
    "H6":  mt5.TIMEFRAME_H6,
    "H8":  mt5.TIMEFRAME_H8,
    "H12": mt5.TIMEFRAME_H12,
    "D1":  mt5.TIMEFRAME_D1,
    "W1":  mt5.TIMEFRAME_W1,
    "MN1": mt5.TIMEFRAME_MN1,
}


class QueryError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _as_dict(obj: Any) -> Dict[str, Any]:
    if obj is None:
        return {}
    if hasattr(obj, "_asdict"):
        return dict(obj._asdict())
    return dict(obj)


def _ensure_symbol(symbol: str) -> None:
    info = mt5.symbol_info(symbol)
    if info is None:
        raise QueryError(f"symbol not found: {symbol}")
    if not info.visible:
        if not mt5.symbol_select(symbol, True):
            raise QueryError(f"failed to select symbol: {symbol}")


def _parse_ts(v: Any) -> int:
    """Accept unix seconds (int/float) or ISO 8601 string; return unix seconds."""
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str):
        s = v.strip()
        if s.isdigit():
            return int(s)
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return int(datetime.fromisoformat(s).timestamp())
    raise QueryError(f"invalid timestamp: {v!r}")


# ---------------------------------------------------------------------------
# Read operations
# ---------------------------------------------------------------------------
def get_account() -> Dict[str, Any]:
    acct = mt5.account_info()
    if acct is None:
        raise QueryError("account_info unavailable")
    return _as_dict(acct)


def list_symbols(group: Optional[str] = None) -> List[Dict[str, Any]]:
    syms = mt5.symbols_get(group) if group else mt5.symbols_get()
    if syms is None:
        return []
    out: List[Dict[str, Any]] = []
    for s in syms:
        out.append({
            "name":          s.name,
            "description":   s.description,
            "path":          s.path,
            "currency_base": s.currency_base,
            "currency_profit": s.currency_profit,
            "digits":        s.digits,
            "spread":        s.spread,
            "trade_mode":    s.trade_mode,
            "visible":       s.visible,
            "volume_min":    s.volume_min,
            "volume_max":    s.volume_max,
            "volume_step":   s.volume_step,
        })
    return out


def get_symbol_info(symbol: str) -> Dict[str, Any]:
    _ensure_symbol(symbol)
    info = mt5.symbol_info(symbol)
    if info is None:
        raise QueryError(f"symbol_info failed: {symbol}")
    return _as_dict(info)


def get_tick(symbol: str) -> Dict[str, Any]:
    _ensure_symbol(symbol)
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        raise QueryError(f"no tick for {symbol}")
    d = _as_dict(tick)
    d["symbol"] = symbol
    return d


def get_candles(
    symbol: str,
    timeframe: str,
    count: Optional[int] = None,
    from_ts: Optional[Any] = None,
    to_ts: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    _ensure_symbol(symbol)
    tf_key = timeframe.upper().strip()
    if tf_key not in TIMEFRAMES:
        raise QueryError(
            f"invalid timeframe: {timeframe}. Valid: {list(TIMEFRAMES.keys())}"
        )
    tf = TIMEFRAMES[tf_key]

    if from_ts is not None and to_ts is not None:
        rates = mt5.copy_rates_range(
            symbol, tf,
            datetime.fromtimestamp(_parse_ts(from_ts), tz=timezone.utc),
            datetime.fromtimestamp(_parse_ts(to_ts), tz=timezone.utc),
        )
    elif from_ts is not None and count:
        rates = mt5.copy_rates_from(
            symbol, tf,
            datetime.fromtimestamp(_parse_ts(from_ts), tz=timezone.utc),
            int(count),
        )
    else:
        n = int(count or 100)
        rates = mt5.copy_rates_from_pos(symbol, tf, 0, n)

    if rates is None:
        code, msg = mt5.last_error()
        raise QueryError(f"copy_rates failed: {code} {msg}")

    out: List[Dict[str, Any]] = []
    for r in rates:
        out.append({
            "time":         int(r["time"]),
            "open":         float(r["open"]),
            "high":         float(r["high"]),
            "low":          float(r["low"]),
            "close":        float(r["close"]),
            "tick_volume":  int(r["tick_volume"]),
            "spread":       int(r["spread"]),
            "real_volume":  int(r["real_volume"]),
        })
    return out


def get_ticks(
    symbol: str,
    from_ts: Any,
    count: int = 1000,
    flags: Optional[int] = None,
) -> List[Dict[str, Any]]:
    _ensure_symbol(symbol)
    f = flags if flags is not None else mt5.COPY_TICKS_ALL
    ticks = mt5.copy_ticks_from(
        symbol,
        datetime.fromtimestamp(_parse_ts(from_ts), tz=timezone.utc),
        int(count),
        f,
    )
    if ticks is None:
        code, msg = mt5.last_error()
        raise QueryError(f"copy_ticks failed: {code} {msg}")
    out: List[Dict[str, Any]] = []
    for t in ticks:
        out.append({
            "time":       int(t["time"]),
            "bid":        float(t["bid"]),
            "ask":        float(t["ask"]),
            "last":       float(t["last"]),
            "volume":     int(t["volume"]),
            "time_msc":   int(t["time_msc"]),
            "flags":      int(t["flags"]),
            "volume_real": float(t["volume_real"]),
        })
    return out


def list_positions(symbol: Optional[str] = None) -> List[Dict[str, Any]]:
    pos = mt5.positions_get(symbol=symbol) if symbol else mt5.positions_get()
    if pos is None:
        return []
    return [_as_dict(p) for p in pos]


def list_orders(symbol: Optional[str] = None) -> List[Dict[str, Any]]:
    orders = mt5.orders_get(symbol=symbol) if symbol else mt5.orders_get()
    if orders is None:
        return []
    return [_as_dict(o) for o in orders]


def history_deals(from_ts: Any, to_ts: Any) -> List[Dict[str, Any]]:
    deals = mt5.history_deals_get(
        datetime.fromtimestamp(_parse_ts(from_ts), tz=timezone.utc),
        datetime.fromtimestamp(_parse_ts(to_ts),   tz=timezone.utc),
    )
    if deals is None:
        return []
    return [_as_dict(d) for d in deals]


def history_orders(from_ts: Any, to_ts: Any) -> List[Dict[str, Any]]:
    orders = mt5.history_orders_get(
        datetime.fromtimestamp(_parse_ts(from_ts), tz=timezone.utc),
        datetime.fromtimestamp(_parse_ts(to_ts),   tz=timezone.utc),
    )
    if orders is None:
        return []
    return [_as_dict(o) for o in orders]


# ---------------------------------------------------------------------------
# Position management
# ---------------------------------------------------------------------------
def close_position(
    ticket: int,
    volume: Optional[float] = None,
    deviation: Optional[int] = None,
) -> Dict[str, Any]:
    pos_list = mt5.positions_get(ticket=int(ticket))
    if not pos_list:
        raise QueryError(f"position not found: {ticket}")
    p = pos_list[0]

    symbol = p.symbol
    _ensure_symbol(symbol)
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        raise QueryError(f"no tick for {symbol}")

    # Opposite side to close
    close_type = mt5.ORDER_TYPE_SELL if p.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
    price = tick.bid if close_type == mt5.ORDER_TYPE_SELL else tick.ask
    vol = float(volume) if volume else float(p.volume)

    info = mt5.symbol_info(symbol)
    fmode = getattr(info, "filling_mode", 0) if info else 0
    if fmode & 1:
        filling = mt5.ORDER_FILLING_FOK
    elif fmode & 2:
        filling = mt5.ORDER_FILLING_IOC
    else:
        filling = mt5.ORDER_FILLING_RETURN

    req = {
        "action":    mt5.TRADE_ACTION_DEAL,
        "symbol":    symbol,
        "volume":    vol,
        "type":      close_type,
        "position":  int(ticket),
        "price":     price,
        "deviation": int(deviation or settings.default_deviation),
        "magic":     p.magic or settings.default_magic,
        "comment":   "close"[:31],
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": filling,
    }
    result = mt5.order_send(req)
    if result is None:
        code, msg = mt5.last_error()
        raise QueryError(f"close order_send None: {code} {msg}")
    return {
        "ok":       result.retcode == mt5.TRADE_RETCODE_DONE,
        "retcode":  result.retcode,
        "comment":  result.comment,
        "order":    result.order,
        "deal":     result.deal,
        "price":    result.price,
        "volume":   result.volume,
    }


def modify_position(
    ticket: int,
    sl: Optional[float] = None,
    tp: Optional[float] = None,
) -> Dict[str, Any]:
    pos_list = mt5.positions_get(ticket=int(ticket))
    if not pos_list:
        raise QueryError(f"position not found: {ticket}")
    p = pos_list[0]

    req = {
        "action":   mt5.TRADE_ACTION_SLTP,
        "symbol":   p.symbol,
        "position": int(ticket),
        "sl":       float(sl) if sl is not None else float(p.sl),
        "tp":       float(tp) if tp is not None else float(p.tp),
        "magic":    p.magic or settings.default_magic,
    }
    result = mt5.order_send(req)
    if result is None:
        code, msg = mt5.last_error()
        raise QueryError(f"modify order_send None: {code} {msg}")
    return {
        "ok":      result.retcode == mt5.TRADE_RETCODE_DONE,
        "retcode": result.retcode,
        "comment": result.comment,
        "sl":      req["sl"],
        "tp":      req["tp"],
    }


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------
def dispatch(op: str, params: Dict[str, Any]) -> Any:
    """Single entry point used by the worker loop."""
    if op == "account":
        return get_account()
    if op == "symbols":
        return list_symbols(group=params.get("group"))
    if op == "symbol_info":
        return get_symbol_info(params["symbol"])
    if op == "tick":
        return get_tick(params["symbol"])
    if op == "candles":
        return get_candles(
            symbol=params["symbol"],
            timeframe=params["timeframe"],
            count=params.get("count"),
            from_ts=params.get("from"),
            to_ts=params.get("to"),
        )
    if op == "ticks":
        return get_ticks(
            symbol=params["symbol"],
            from_ts=params["from"],
            count=int(params.get("count", 1000)),
        )
    if op == "positions":
        return list_positions(symbol=params.get("symbol"))
    if op == "orders":
        return list_orders(symbol=params.get("symbol"))
    if op == "history_deals":
        return history_deals(from_ts=params["from"], to_ts=params["to"])
    if op == "history_orders":
        return history_orders(from_ts=params["from"], to_ts=params["to"])
    if op == "position_close":
        return close_position(
            ticket=int(params["ticket"]),
            volume=params.get("volume"),
            deviation=params.get("deviation"),
        )
    if op == "position_modify":
        return modify_position(
            ticket=int(params["ticket"]),
            sl=params.get("sl"),
            tp=params.get("tp"),
        )
    raise QueryError(f"unknown op: {op}")
