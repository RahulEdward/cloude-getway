"""Redis queue abstraction for per-user trade signals.

Per-user lists keyed by `mt5:trade:{user_id}`. Workers consume with BLPOP.
Results are written to short-TTL keys `mt5:result:{request_id}` that the API
can poll or wait on with BRPOPLPUSH-style operations (here we use a simple
pub-style pattern: producer pushes a request with a request_id and awaits the
result key which the worker populates).
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any, Dict, Optional

import redis

from .config import settings
from .logger import get_system_logger

log = get_system_logger("redis_queue")


def _client() -> redis.Redis:
    return redis.Redis.from_url(settings.redis_url, decode_responses=True)


class TradeQueue:
    def __init__(self, client: Optional[redis.Redis] = None) -> None:
        self.r = client or _client()

    # ------------------------------------------------------------------
    def ping(self) -> bool:
        try:
            return bool(self.r.ping())
        except redis.RedisError as exc:
            log.error("redis ping failed: %s", exc)
            return False

    # ------------------------------------------------------------------
    def enqueue(self, user_id: str, payload: Dict[str, Any]) -> str:
        """Push a trade request onto the user's queue. Returns request_id."""
        req_id = payload.get("request_id") or uuid.uuid4().hex
        payload["request_id"] = req_id
        payload["enqueued_at"] = time.time()
        self.r.rpush(settings.queue_key(user_id), json.dumps(payload))
        log.info("enqueued user=%s request_id=%s", user_id, req_id)
        return req_id

    # ------------------------------------------------------------------
    def pop(self, user_id: str, block_s: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Blocking pop for a single user (worker-side)."""
        block = settings.worker_block_s if block_s is None else block_s
        resp = self.r.blpop(settings.queue_key(user_id), timeout=block)
        if not resp:
            return None
        _, raw = resp
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            log.error("malformed message dropped: %r", raw)
            return None

    # ------------------------------------------------------------------
    def publish_result(self, request_id: str, result: Dict[str, Any], ttl_s: int = 300) -> None:
        key = settings.result_key(request_id)
        self.r.set(key, json.dumps(result), ex=ttl_s)

    def wait_for_result(self, request_id: str, timeout_s: float = 15.0) -> Optional[Dict[str, Any]]:
        """Poll the result key with short sleeps until timeout_s."""
        deadline = time.time() + timeout_s
        key = settings.result_key(request_id)
        while time.time() < deadline:
            raw = self.r.get(key)
            if raw:
                try:
                    return json.loads(raw)
                except json.JSONDecodeError:
                    return None
            time.sleep(0.1)
        return None

    # ------------------------------------------------------------------
    def heartbeat(self, user_id: str) -> None:
        self.r.set(settings.heartbeat_key(user_id), str(time.time()),
                   ex=settings.heartbeat_ttl_s)

    def last_heartbeat(self, user_id: str) -> Optional[float]:
        val = self.r.get(settings.heartbeat_key(user_id))
        return float(val) if val else None

    def queue_length(self, user_id: str) -> int:
        return int(self.r.llen(settings.queue_key(user_id)))


trade_queue = TradeQueue()
