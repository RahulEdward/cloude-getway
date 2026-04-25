"""Per-user trade worker.

Run as a standalone subprocess spawned by InstanceManager:

    python -m mt5_gateway.workers.trade_worker

Required environment variables (set by InstanceManager):
    MT5_WORKER_USER_ID          user identifier
    MT5_WORKER_PATH             absolute path to the user's terminal64.exe
    MT5_WORKER_LOGIN            MT5 login (int)
    MT5_WORKER_PASSWORD_ENC     Fernet-encrypted password
    MT5_WORKER_SERVER           MT5 broker server

The worker:
    1. Opens the singleton MT5 connection for this process.
    2. Consumes trade requests from Redis list `mt5:trade:{user_id}`.
    3. Executes orders sequentially (no races per account).
    4. Publishes results to `mt5:result:{request_id}` with short TTL.
    5. Heartbeats `mt5:heartbeat:{user_id}` so the supervisor sees liveness.
"""
from __future__ import annotations

import os
import signal
import sys
import time
import traceback
from pathlib import Path

from ..config import settings
from ..logger import get_user_logger
from ..mt5_connector import Credentials, MT5ConnectionError, MT5Connector
from ..query_engine import QueryError, dispatch as query_dispatch
from ..redis_queue import TradeQueue
from ..security import decrypt
from ..trading_engine import TradeError, TradeRequest, TradingEngine

_STOP = False


def _signal_handler(signum, _frame):  # noqa: ANN001
    global _STOP
    _STOP = True


def _load_env() -> dict:
    required = [
        "MT5_WORKER_USER_ID",
        "MT5_WORKER_PATH",
        "MT5_WORKER_LOGIN",
        "MT5_WORKER_PASSWORD_ENC",
        "MT5_WORKER_SERVER",
    ]
    missing = [k for k in required if not os.getenv(k)]
    if missing:
        raise SystemExit(f"worker missing env: {missing}")
    return {k: os.environ[k] for k in required}


def main() -> int:
    env = _load_env()
    user_id = env["MT5_WORKER_USER_ID"]
    log = get_user_logger(user_id)
    log.info("worker starting pid=%s", os.getpid())

    signal.signal(signal.SIGTERM, _signal_handler)
    signal.signal(signal.SIGINT, _signal_handler)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _signal_handler)  # type: ignore[attr-defined]

    connector = MT5Connector(user_id, Path(env["MT5_WORKER_PATH"]))
    try:
        creds = Credentials(
            login=int(env["MT5_WORKER_LOGIN"]),
            password=decrypt(env["MT5_WORKER_PASSWORD_ENC"]),
            server=env["MT5_WORKER_SERVER"],
        )
    except Exception as exc:
        log.exception("credential decrypt failed: %s", exc)
        return 2

    try:
        connector.initialize(creds)
    except MT5ConnectionError as exc:
        log.error("initial login failed: %s", exc)
        return 3

    engine = TradingEngine(connector)
    queue = TradeQueue()

    queue.heartbeat(user_id)
    last_hb = time.time()

    while not _STOP:
        try:
            msg = queue.pop(user_id, block_s=settings.worker_block_s)
            now = time.time()
            if now - last_hb > max(1, settings.heartbeat_ttl_s // 3):
                queue.heartbeat(user_id)
                connector.ensure_alive()
                last_hb = now

            if not msg:
                continue

            req_id = msg.get("request_id")
            op = str(msg.get("op", "trade")).lower()

            # ---- Query/position-mgmt ops go through query_engine ----
            if op != "trade":
                try:
                    data = query_dispatch(op, msg.get("params") or msg)
                    payload = {"ok": True, "op": op, "data": data,
                               "request_id": req_id}
                except QueryError as exc:
                    log.warning("query %s failed: %s", op, exc)
                    payload = {"ok": False, "op": op, "message": str(exc),
                               "request_id": req_id}
                except Exception as exc:
                    log.exception("query %s crashed: %s", op, exc)
                    payload = {
                        "ok": False, "op": op,
                        "message": f"internal error: {exc}",
                        "request_id": req_id,
                        "traceback": traceback.format_exc(limit=3),
                    }
                if req_id:
                    queue.publish_result(req_id, payload)
                continue

            # ---- Trade op ----
            try:
                req = TradeRequest(
                    user_id=str(msg.get("user_id", user_id)),
                    symbol=str(msg["symbol"]),
                    action=str(msg["action"]),
                    lot=float(msg["lot"]),
                    sl=msg.get("sl"),
                    tp=msg.get("tp"),
                    deviation=msg.get("deviation"),
                    magic=msg.get("magic"),
                    comment=str(msg.get("comment", "gateway")),
                    request_id=req_id,
                )
            except (KeyError, ValueError, TypeError) as exc:
                log.error("invalid trade payload: %s (%s)", exc, msg)
                if req_id:
                    queue.publish_result(req_id, {
                        "ok": False, "message": f"invalid payload: {exc}",
                    })
                continue

            try:
                result = engine.execute(req)
                payload = result.to_dict()
            except TradeError as exc:
                log.error("trade error: %s", exc)
                payload = {"ok": False, "message": str(exc), "request_id": req_id}
            except Exception as exc:
                log.exception("unexpected trade error: %s", exc)
                payload = {
                    "ok": False,
                    "message": f"internal error: {exc}",
                    "request_id": req_id,
                    "traceback": traceback.format_exc(limit=3),
                }

            if req_id:
                queue.publish_result(req_id, payload)

        except Exception as exc:  # pragma: no cover — worker outer guard
            log.exception("worker loop error: %s", exc)
            time.sleep(1.0)

    log.info("worker shutting down")
    try:
        connector.shutdown()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
