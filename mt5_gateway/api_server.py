"""FastAPI gateway — public HTTP surface for the Render backend."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator

from .config import settings
from .instance_manager import manager
from .logger import get_system_logger
from .redis_queue import trade_queue

log = get_system_logger("api")


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
async def require_api_key(x_api_key: Optional[str] = Header(default=None)) -> None:
    if not settings.api_keys:
        return  # open mode (dev only)
    if not x_api_key or x_api_key not in settings.api_keys:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid api key")


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class ConnectRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")
    login: int = Field(..., gt=0)
    password: str = Field(..., min_length=1, max_length=128)
    server: str = Field(..., min_length=1, max_length=128)


class TradeRequestModel(BaseModel):
    user_id: str = Field(..., pattern=r"^[A-Za-z0-9_\-]+$")
    symbol: str = Field(..., min_length=1, max_length=32)
    action: str
    lot: float = Field(..., gt=0)
    sl: Optional[float] = Field(None, ge=0)
    tp: Optional[float] = Field(None, ge=0)
    deviation: Optional[int] = Field(None, ge=0, le=10_000)
    magic: Optional[int] = Field(None, ge=0)
    comment: Optional[str] = Field(None, max_length=31)
    sync: bool = False
    timeout_s: float = Field(15.0, gt=0, le=60)

    @field_validator("action")
    @classmethod
    def _check_action(cls, v: str) -> str:
        up = v.strip().upper()
        if up not in {"BUY", "SELL"}:
            raise ValueError("action must be BUY or SELL")
        return up


class DisconnectRequest(BaseModel):
    user_id: str = Field(..., pattern=r"^[A-Za-z0-9_\-]+$")


class ClosePositionRequest(BaseModel):
    user_id: str = Field(..., pattern=r"^[A-Za-z0-9_\-]+$")
    ticket: int = Field(..., gt=0)
    volume: Optional[float] = Field(None, gt=0)
    deviation: Optional[int] = Field(None, ge=0, le=10_000)
    timeout_s: float = Field(15.0, gt=0, le=60)


class ModifyPositionRequest(BaseModel):
    user_id: str = Field(..., pattern=r"^[A-Za-z0-9_\-]+$")
    ticket: int = Field(..., gt=0)
    sl: Optional[float] = Field(None, ge=0)
    tp: Optional[float] = Field(None, ge=0)
    timeout_s: float = Field(15.0, gt=0, le=60)


# ---------------------------------------------------------------------------
# Query dispatch helper — enqueues an op on the user's worker and waits
# ---------------------------------------------------------------------------
async def _query(user_id: str, op: str, params: Dict[str, Any],
                 timeout_s: float = 15.0) -> Any:
    inst = manager.status(user_id)
    if not inst or inst.status != "running":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"no running instance for user_id={user_id}; call /connect first",
        )
    payload = {"op": op, "params": params, "user_id": user_id}
    req_id = await asyncio.to_thread(trade_queue.enqueue, user_id, payload)
    result = await asyncio.to_thread(
        trade_queue.wait_for_result, req_id, timeout_s,
    )
    if result is None:
        raise HTTPException(
            status.HTTP_504_GATEWAY_TIMEOUT,
            f"{op} timed out after {timeout_s}s",
        )
    if not result.get("ok"):
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            result.get("message", f"{op} failed"),
        )
    return result.get("data")


# ---------------------------------------------------------------------------
# Supervisor
# ---------------------------------------------------------------------------
async def _supervisor_loop():
    while True:
        try:
            manager.restart_crashed()
        except Exception as exc:
            log.exception("supervisor error: %s", exc)
        await asyncio.sleep(10)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not trade_queue.ping():
        log.error("Redis not reachable at %s", settings.redis_url)
    task = asyncio.create_task(_supervisor_loop())
    log.info("API started on %s:%s", settings.api_host, settings.api_port)
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="MT5 Gateway", version="1.0.0", lifespan=lifespan)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@app.get("/health")
async def health():
    return {
        "ok": True,
        "redis": trade_queue.ping(),
        "instances": len(manager.all()),
    }


@app.post("/connect", dependencies=[Depends(require_api_key)])
async def connect(body: ConnectRequest):
    try:
        inst = await asyncio.to_thread(
            manager.connect, body.user_id, body.login, body.password, body.server,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, str(exc))
    except Exception as exc:
        log.exception("/connect failed: %s", exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"connect failed: {exc}")

    return {
        "ok": True,
        "user_id": inst.user_id,
        "status": inst.status,
        "terminal_pid": inst.terminal_pid,
        "worker_pid": inst.worker_pid,
    }


@app.post("/trade", dependencies=[Depends(require_api_key)])
async def trade(body: TradeRequestModel):
    inst = manager.status(body.user_id)
    if not inst or inst.status != "running":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"no running instance for user_id={body.user_id}; call /connect first",
        )

    payload = body.model_dump(exclude_none=True)
    payload.pop("sync", None)
    payload.pop("timeout_s", None)

    req_id = await asyncio.to_thread(trade_queue.enqueue, body.user_id, payload)

    if not body.sync:
        return {"ok": True, "queued": True, "request_id": req_id}

    result = await asyncio.to_thread(
        trade_queue.wait_for_result, req_id, body.timeout_s,
    )
    if result is None:
        raise HTTPException(
            status.HTTP_504_GATEWAY_TIMEOUT,
            f"trade {req_id} timed out after {body.timeout_s}s",
        )
    return {"ok": result.get("ok", False), "request_id": req_id, "result": result}


@app.get("/status/{user_id}", dependencies=[Depends(require_api_key)])
async def status_(user_id: str):
    inst = manager.status(user_id)
    if not inst:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown user_id")
    hb = trade_queue.last_heartbeat(user_id)
    return {
        "user_id": inst.user_id,
        "status": inst.status,
        "terminal_pid": inst.terminal_pid,
        "worker_pid": inst.worker_pid,
        "last_error": inst.last_error,
        "started_at": inst.started_at,
        "server": inst.server,
        "login": inst.login,
        "last_heartbeat": hb,
        "queue_depth": trade_queue.queue_length(user_id),
    }


@app.get("/result/{request_id}", dependencies=[Depends(require_api_key)])
async def result(request_id: str):
    res = await asyncio.to_thread(trade_queue.wait_for_result, request_id, 0.1)
    if res is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "result not ready or expired")
    return res


@app.post("/disconnect", dependencies=[Depends(require_api_key)])
async def disconnect(body: DisconnectRequest):
    ok = await asyncio.to_thread(manager.disconnect, body.user_id)
    if not ok:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown user_id")
    return {"ok": True, "user_id": body.user_id, "status": "stopped"}


# ---------------------------------------------------------------------------
# Market data + account queries (all routed through per-user worker)
# ---------------------------------------------------------------------------
@app.get("/account/{user_id}", dependencies=[Depends(require_api_key)])
async def account(user_id: str):
    return {"ok": True, "data": await _query(user_id, "account", {})}


@app.get("/symbols/{user_id}", dependencies=[Depends(require_api_key)])
async def symbols(user_id: str, group: Optional[str] = Query(None)):
    data = await _query(user_id, "symbols", {"group": group}, timeout_s=30)
    return {"ok": True, "count": len(data), "data": data}


@app.get("/symbol/{user_id}/{symbol}", dependencies=[Depends(require_api_key)])
async def symbol_info(user_id: str, symbol: str):
    return {"ok": True, "data": await _query(
        user_id, "symbol_info", {"symbol": symbol})}


@app.get("/tick/{user_id}/{symbol}", dependencies=[Depends(require_api_key)])
async def tick(user_id: str, symbol: str):
    return {"ok": True, "data": await _query(
        user_id, "tick", {"symbol": symbol})}


@app.get("/candles/{user_id}/{symbol}", dependencies=[Depends(require_api_key)])
async def candles(
    user_id: str,
    symbol: str,
    timeframe: str = Query("M1"),
    count: Optional[int] = Query(None, ge=1, le=50_000),
    from_ts: Optional[str] = Query(None, alias="from"),
    to_ts: Optional[str] = Query(None, alias="to"),
):
    params: Dict[str, Any] = {"symbol": symbol, "timeframe": timeframe}
    if count is not None:
        params["count"] = count
    if from_ts is not None:
        params["from"] = from_ts
    if to_ts is not None:
        params["to"] = to_ts
    data = await _query(user_id, "candles", params, timeout_s=30)
    return {"ok": True, "count": len(data), "data": data}


@app.get("/ticks/{user_id}/{symbol}", dependencies=[Depends(require_api_key)])
async def ticks(
    user_id: str,
    symbol: str,
    from_ts: str = Query(..., alias="from"),
    count: int = Query(1000, ge=1, le=100_000),
):
    data = await _query(
        user_id, "ticks",
        {"symbol": symbol, "from": from_ts, "count": count},
        timeout_s=30,
    )
    return {"ok": True, "count": len(data), "data": data}


@app.get("/positions/{user_id}", dependencies=[Depends(require_api_key)])
async def positions(user_id: str, symbol: Optional[str] = Query(None)):
    data = await _query(user_id, "positions", {"symbol": symbol})
    return {"ok": True, "count": len(data), "data": data}


@app.get("/orders/{user_id}", dependencies=[Depends(require_api_key)])
async def orders(user_id: str, symbol: Optional[str] = Query(None)):
    data = await _query(user_id, "orders", {"symbol": symbol})
    return {"ok": True, "count": len(data), "data": data}


@app.get("/history/deals/{user_id}", dependencies=[Depends(require_api_key)])
async def history_deals(
    user_id: str,
    from_ts: str = Query(..., alias="from"),
    to_ts: str = Query(..., alias="to"),
):
    data = await _query(
        user_id, "history_deals", {"from": from_ts, "to": to_ts},
        timeout_s=30,
    )
    return {"ok": True, "count": len(data), "data": data}


@app.get("/history/orders/{user_id}", dependencies=[Depends(require_api_key)])
async def history_orders(
    user_id: str,
    from_ts: str = Query(..., alias="from"),
    to_ts: str = Query(..., alias="to"),
):
    data = await _query(
        user_id, "history_orders", {"from": from_ts, "to": to_ts},
        timeout_s=30,
    )
    return {"ok": True, "count": len(data), "data": data}


@app.post("/position/close", dependencies=[Depends(require_api_key)])
async def position_close(body: ClosePositionRequest):
    params = {"ticket": body.ticket}
    if body.volume is not None:
        params["volume"] = body.volume
    if body.deviation is not None:
        params["deviation"] = body.deviation
    data = await _query(body.user_id, "position_close", params,
                        timeout_s=body.timeout_s)
    return {"ok": True, "data": data}


@app.post("/position/modify", dependencies=[Depends(require_api_key)])
async def position_modify(body: ModifyPositionRequest):
    params = {"ticket": body.ticket}
    if body.sl is not None:
        params["sl"] = body.sl
    if body.tp is not None:
        params["tp"] = body.tp
    data = await _query(body.user_id, "position_modify", params,
                        timeout_s=body.timeout_s)
    return {"ok": True, "data": data}


@app.get("/instances", dependencies=[Depends(require_api_key)])
async def instances():
    return {
        uid: {
            "status": inst.status,
            "terminal_pid": inst.terminal_pid,
            "worker_pid": inst.worker_pid,
            "login": inst.login,
            "server": inst.server,
            "started_at": inst.started_at,
        }
        for uid, inst in manager.all().items()
    }


def run() -> None:
    import uvicorn

    uvicorn.run(
        "mt5_gateway.api_server:app",
        host=settings.api_host,
        port=settings.api_port,
        workers=1,  # IMPORTANT: single worker — instance registry lives in-process
        log_level="info",
    )


if __name__ == "__main__":
    run()
