"""MT5 connection wrapper.

IMPORTANT: The `MetaTrader5` package is a per-process singleton — only one
terminal can be attached per Python process. This module is therefore meant to
be used inside a per-user worker process spawned by the InstanceManager.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import MetaTrader5 as mt5  # type: ignore

from .config import settings
from .logger import get_user_logger


class MT5ConnectionError(RuntimeError):
    pass


@dataclass
class Credentials:
    login: int
    password: str
    server: str


class MT5Connector:
    """Owns the singleton MT5 connection for one user's terminal."""

    def __init__(self, user_id: str, terminal_path: Path):
        self.user_id = str(user_id)
        self.terminal_path = terminal_path
        self.log = get_user_logger(self.user_id)
        self._initialized = False
        self._creds: Optional[Credentials] = None

    # ------------------------------------------------------------------
    def initialize(self, creds: Credentials) -> None:
        """Attach to the portable terminal and login, with retries.

        On success, asserts that the terminal is logged in and trade_allowed
        is True. Either failure raises MT5ConnectionError so the worker
        doesn't silently sit on a terminal that cannot actually trade.
        """
        self._creds = creds
        last_err: Optional[str] = None

        for attempt in range(1, settings.login_retries + 1):
            ok = mt5.initialize(
                path=str(self.terminal_path),
                login=creds.login,
                password=creds.password,
                server=creds.server,
                timeout=settings.login_timeout_ms,
                portable=True,
            )
            if ok:
                acct = mt5.account_info()
                term = mt5.terminal_info()
                if acct is None:
                    last_err = "account_info() is None after initialize"
                    self.log.warning(
                        "attempt %d/%d: %s", attempt,
                        settings.login_retries, last_err,
                    )
                else:
                    self._initialized = True
                    self.log.info(
                        "MT5 attached login=%s server=%s balance=%s leverage=%s currency=%s",
                        acct.login, acct.server, acct.balance,
                        acct.leverage, acct.currency,
                    )
                    if term is not None:
                        self.log.info(
                            "terminal connected=%s trade_allowed=%s "
                            "tradeapi_disabled=%s build=%s data_path=%s",
                            term.connected, term.trade_allowed,
                            term.tradeapi_disabled, term.build,
                            term.data_path,
                        )
                        if not term.trade_allowed:
                            raise MT5ConnectionError(
                                "terminal_info().trade_allowed is False — "
                                "Algo Trading is disabled in the terminal. "
                                "Verify template Config/common.ini has "
                                "[Experts] Enabled=1, Account=0, Profile=0."
                            )
                    return

            code, msg = mt5.last_error()
            last_err = f"{code}: {msg}"
            self.log.warning(
                "initialize attempt %d/%d failed: %s",
                attempt, settings.login_retries, last_err,
            )
            try:
                mt5.shutdown()
            except Exception:
                pass
            time.sleep(settings.login_retry_delay_s * attempt)

        raise MT5ConnectionError(f"MT5 initialize/login failed: {last_err}")

    # ------------------------------------------------------------------
    def ensure_alive(self) -> bool:
        """Health-check; transparently re-login on failure."""
        if not self._initialized:
            return False
        try:
            info = mt5.account_info()
            if info is not None:
                return True
        except Exception as exc:
            self.log.warning("account_info raised: %s", exc)

        self.log.warning("Connection lost — attempting re-login")
        try:
            mt5.shutdown()
        except Exception:
            pass
        self._initialized = False
        if self._creds:
            try:
                self.initialize(self._creds)
                return True
            except MT5ConnectionError as exc:
                self.log.error("Re-login failed: %s", exc)
        return False

    # ------------------------------------------------------------------
    def shutdown(self) -> None:
        if self._initialized:
            try:
                mt5.shutdown()
            except Exception as exc:
                self.log.warning("shutdown error: %s", exc)
            finally:
                self._initialized = False
                self.log.info("MT5 shutdown complete")

    # ------------------------------------------------------------------
    @property
    def initialized(self) -> bool:
        return self._initialized

    def terminal_info(self):
        return mt5.terminal_info()

    def account_info(self):
        return mt5.account_info()
