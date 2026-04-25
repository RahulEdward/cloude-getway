"""Per-user MT5 instance lifecycle management.

Responsibilities:
    * Clone the MT5_TEMPLATE directory to a per-user instance directory
    * Launch the MT5 terminal in *portable* mode as a background process
    * Spawn the dedicated Python worker process that owns that terminal's
      MT5 connection (see workers.trade_worker)
    * Track PIDs, restart crashed processes, and expose status
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional

import psutil

from .config import settings
from .logger import get_system_logger, get_user_logger
from .security import encrypt
from .wizard_killer import start_killer_thread

log = get_system_logger("instance_manager")

# Windows subprocess flags to hide window / detach
if os.name == "nt":
    CREATE_NO_WINDOW = 0x08000000
    DETACHED_PROCESS = 0x00000008
    CREATE_NEW_PROCESS_GROUP = 0x00000200
    _SPAWN_FLAGS = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
else:
    _SPAWN_FLAGS = 0


@dataclass
class Instance:
    user_id: str
    path: Path
    terminal_pid: Optional[int] = None
    worker_pid: Optional[int] = None
    status: str = "created"        # created | starting | running | stopped | crashed
    last_error: Optional[str] = None
    started_at: Optional[float] = None
    login: Optional[int] = None
    server: Optional[str] = None


class InstanceManager:
    """Thread-safe registry of running MT5 instances."""

    def __init__(self) -> None:
        self._instances: Dict[str, Instance] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # Provisioning
    # ------------------------------------------------------------------
    def _clone_template(self, user_id: str) -> Path:
        target = settings.instance_path(user_id)
        if target.exists():
            log.info("Instance dir already exists for user=%s", user_id)
            return target

        if not settings.template_dir.exists():
            raise FileNotFoundError(
                f"MT5 template not found at {settings.template_dir}. "
                "Install MT5, configure AutoTrading/AlgoTrading + DLL imports, "
                "then copy the entire portable folder there."
            )

        log.info("Cloning template -> %s", target)
        shutil.copytree(settings.template_dir, target, dirs_exist_ok=False)
        return target

    # ------------------------------------------------------------------
    # Process control
    # ------------------------------------------------------------------
    def _spawn_terminal(
        self,
        user_id: str,
        path: Path,
        login: int | None = None,
        password: str | None = None,
        server: str | None = None,
    ) -> int:
        """Launch MT5 terminal. If credentials are given, they're passed as
        CLI flags so the terminal auto-logs-in and skips the 'Open an Account'
        wizard that otherwise blocks IPC on first launch.
        """
        exe = path / settings.terminal_exe_name
        if not exe.exists():
            raise FileNotFoundError(f"terminal executable missing: {exe}")

        args = [str(exe), "/portable"]
        if login:
            args.append(f"/login:{login}")
        if server:
            args.append(f"/server:{server}")
        if password:
            args.append(f"/password:{password}")

        proc = subprocess.Popen(
            args,
            cwd=str(path),
            creationflags=_SPAWN_FLAGS,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        ulog = get_user_logger(user_id)
        ulog.info("Spawned terminal pid=%s (login=%s)",
                  proc.pid, login or "deferred")

        # Auto-dismiss the 'Open an Account' modal that MT5 pops on first
        # launch of a fresh portable instance. Without this, the modal blocks
        # IPC and mt5.initialize() times out.
        start_killer_thread(
            proc.pid,
            duration_s=45.0,
            on_closed=lambda titles: ulog.info("wizard killer closed: %s", titles),
        )

        time.sleep(settings.terminal_boot_wait_s)
        return proc.pid

    def _spawn_worker(
        self,
        user_id: str,
        path: Path,
        login: int,
        encrypted_password: str,
        server: str,
    ) -> int:
        env = os.environ.copy()
        env["MT5_WORKER_USER_ID"] = str(user_id)
        env["MT5_WORKER_PATH"] = str(path / settings.terminal_exe_name)
        env["MT5_WORKER_LOGIN"] = str(login)
        env["MT5_WORKER_PASSWORD_ENC"] = encrypted_password
        env["MT5_WORKER_SERVER"] = server

        proc = subprocess.Popen(
            [sys.executable, "-m", "mt5_gateway.workers.trade_worker"],
            cwd=str(settings.base_dir),
            env=env,
            creationflags=_SPAWN_FLAGS,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        get_user_logger(user_id).info("Spawned worker pid=%s", proc.pid)
        return proc.pid

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def connect(
        self,
        user_id: str,
        login: int,
        password: str,
        server: str,
    ) -> Instance:
        user_id = str(user_id)
        ulog = get_user_logger(user_id)

        with self._lock:
            existing = self._instances.get(user_id)
            if existing and self._procs_alive(existing):
                ulog.info("Reusing existing instance")
                return existing

            path = self._clone_template(user_id)
            inst = Instance(
                user_id=user_id,
                path=path,
                status="starting",
                login=login,
                server=server,
                started_at=time.time(),
            )
            self._instances[user_id] = inst

            try:
                inst.terminal_pid = self._spawn_terminal(
                    user_id, path, login=login, password=password, server=server,
                )
                inst.worker_pid = self._spawn_worker(
                    user_id, path, login, encrypt(password), server,
                )
                inst.status = "running"
                ulog.info(
                    "Instance ready: terminal_pid=%s worker_pid=%s",
                    inst.terminal_pid, inst.worker_pid,
                )
                return inst
            except Exception as exc:
                inst.status = "crashed"
                inst.last_error = str(exc)
                ulog.exception("connect failed: %s", exc)
                raise

    def disconnect(self, user_id: str) -> bool:
        user_id = str(user_id)
        with self._lock:
            inst = self._instances.get(user_id)
            if not inst:
                return False
            self._kill_pid(inst.worker_pid)
            self._kill_pid(inst.terminal_pid)
            inst.status = "stopped"
            get_user_logger(user_id).info("Instance stopped")
            return True

    def status(self, user_id: str) -> Optional[Instance]:
        user_id = str(user_id)
        with self._lock:
            inst = self._instances.get(user_id)
            if inst and not self._procs_alive(inst):
                inst.status = "crashed"
            return inst

    def all(self) -> Dict[str, Instance]:
        with self._lock:
            # refresh statuses
            for inst in self._instances.values():
                if inst.status == "running" and not self._procs_alive(inst):
                    inst.status = "crashed"
            return dict(self._instances)

    def restart_crashed(self) -> None:
        """Called by the API supervisor loop.

        We do NOT auto-respawn. Without the raw password we can't relogin, and
        spawning a bare terminal alongside a dead worker just leaks orphan
        processes (and triggers MT5 IPC contention on the next /connect).
        Instead we kill any stragglers and mark the user for manual /connect.
        """
        with self._lock:
            for user_id, inst in list(self._instances.items()):
                if inst.status != "crashed":
                    continue
                if inst.last_error and "re-issue /connect" in inst.last_error:
                    continue  # already handled, don't spam the log
                log.warning(
                    "Crashed instance user=%s — killing stragglers, "
                    "awaiting fresh /connect",
                    user_id,
                )
                self._kill_pid(inst.worker_pid)
                self._kill_pid(inst.terminal_pid)
                inst.terminal_pid = None
                inst.worker_pid = None
                inst.last_error = "instance crashed; re-issue /connect to restore login"

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _pid_alive(pid: Optional[int]) -> bool:
        if not pid:
            return False
        try:
            p = psutil.Process(pid)
            return p.is_running() and p.status() != psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return False

    def _procs_alive(self, inst: Instance) -> bool:
        return self._pid_alive(inst.terminal_pid) and self._pid_alive(inst.worker_pid)

    @staticmethod
    def _kill_pid(pid: Optional[int]) -> None:
        if not pid:
            return
        try:
            p = psutil.Process(pid)
            for child in p.children(recursive=True):
                try:
                    child.terminate()
                except psutil.NoSuchProcess:
                    pass
            p.terminate()
            try:
                p.wait(timeout=5)
            except psutil.TimeoutExpired:
                p.kill()
        except psutil.NoSuchProcess:
            pass


# Shared singleton
manager = InstanceManager()
