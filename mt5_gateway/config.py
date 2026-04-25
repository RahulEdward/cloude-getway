"""Central configuration loaded from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:  # dotenv optional — env can still be set externally
    pass


def _env(name: str, default: str | None = None, *, required: bool = False) -> str:
    val = os.getenv(name, default)
    if required and not val:
        raise RuntimeError(f"Required env var missing: {name}")
    return val  # type: ignore[return-value]


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    return int(raw) if raw else default


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # Paths
    base_dir: Path = Path(_env("MT5_BASE_DIR", r"C:\Users\Administrator\new-getway"))
    template_dir: Path = Path(_env("MT5_TEMPLATE_DIR", r"C:\MT5_TEMPLATE"))
    instances_dir: Path = Path(_env("MT5_INSTANCES_DIR", r"C:\MT5_INSTANCES"))
    logs_dir: Path = field(init=False)

    # MT5
    terminal_exe_name: str = _env("MT5_TERMINAL_EXE", "terminal64.exe")
    login_timeout_ms: int = _env_int("MT5_LOGIN_TIMEOUT_MS", 60000)
    login_retries: int = _env_int("MT5_LOGIN_RETRIES", 5)
    login_retry_delay_s: float = float(_env("MT5_LOGIN_RETRY_DELAY_S", "2.0"))
    terminal_boot_wait_s: float = float(_env("MT5_BOOT_WAIT_S", "6.0"))

    # Redis
    redis_url: str = _env("REDIS_URL", "redis://127.0.0.1:6379/0")
    queue_prefix: str = _env("MT5_QUEUE_PREFIX", "mt5:trade:")
    result_prefix: str = _env("MT5_RESULT_PREFIX", "mt5:result:")
    worker_block_s: int = _env_int("MT5_WORKER_BLOCK_S", 5)

    # API
    api_host: str = _env("API_HOST", "0.0.0.0")
    api_port: int = _env_int("API_PORT", 8080)
    api_keys: tuple = field(default_factory=lambda: tuple(
        k.strip() for k in _env("API_KEYS", "").split(",") if k.strip()
    ))

    # Security
    fernet_key: str = _env("FERNET_KEY", "")  # 32-byte urlsafe base64

    # Trading
    default_deviation: int = _env_int("MT5_DEFAULT_DEVIATION", 20)
    default_magic: int = _env_int("MT5_DEFAULT_MAGIC", 534001)
    max_trade_attempts: int = _env_int("MT5_MAX_TRADE_ATTEMPTS", 3)

    # Worker supervision
    heartbeat_ttl_s: int = _env_int("MT5_HEARTBEAT_TTL_S", 30)

    def __post_init__(self):
        object.__setattr__(self, "logs_dir", self.base_dir / "logs")
        self.instances_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)

    def instance_path(self, user_id: str) -> Path:
        return self.instances_dir / str(user_id)

    def terminal_exe(self, user_id: str) -> Path:
        return self.instance_path(user_id) / self.terminal_exe_name

    def queue_key(self, user_id: str) -> str:
        return f"{self.queue_prefix}{user_id}"

    def result_key(self, request_id: str) -> str:
        return f"{self.result_prefix}{request_id}"

    def heartbeat_key(self, user_id: str) -> str:
        return f"mt5:heartbeat:{user_id}"


settings = Settings()
