"""The Mineflayer bridge as a child process of the extension.

The bridge (``bridge/minecraft_bridge.js``) is a small Node.js program that logs a bot into the
Minecraft server and answers the connector over HTTP on ``127.0.0.1``. The extension does not ship or
download Node.js and does not install its packages: it declares them (``[[requires.runtimes]]``) and
the Core provides the framework and the packages from the lockfile when the extension is installed,
so this module only starts, watches and stops the process.

* **Started on demand**, when she enters the world (or at start-up if the operator asked), never
  twice: a lock makes concurrent callers wait for the first launch and adopt it.
* **Adopted, not duplicated.** A bridge that answers ``/health`` with ``mineflayer: true`` is used
  as it is, even if its pid is not the one remembered (the state file may be gone after a crash).
* **Never left behind.** The child runs in its own process group; ``stop`` ends it, and a bridge the
  extension no longer tracks (an earlier run's) is found by its command line and ended before a
  new launch, so it cannot hold the port.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict

SCRIPT_NAME = "minecraft_bridge.js"
#: Heap ceiling of the bridge (mineflayer caches chunk columns) and the flag its chunk pruner needs.
NODE_OPTIONS = "--max-old-space-size=3072 --expose-gc"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = "8137"


class BridgeProcess:
    """Start, watch and stop the bridge."""

    def __init__(
        self,
        *,
        node: Path | None,
        script: Path,
        data_dir: Path,
        settings: Callable[[], Dict[str, str]],
        log: Any,
    ) -> None:
        self._node = node
        self._script = script
        self._data_dir = data_dir
        self._settings = settings
        self._log = log
        self._state_file = data_dir / "bridge.json"
        self._log_file = data_dir / "bridge.log"
        self._proc: asyncio.subprocess.Process | None = None
        self._lock: asyncio.Lock | None = None

    # ------------------------------------------------------------------ settings

    def environment(self) -> Dict[str, str]:
        """The whole environment of the bridge: nothing is inherited beyond the clean one the
        extension got, plus what the bridge reads."""
        values = self._settings()
        env = {
            key: os.environ[key]
            for key in ("PATH", "LANG", "LC_ALL", "HOME", "TMPDIR")
            if key in os.environ
        }
        env.update(
            {
                "BRIDGE_HOST": values.get("BRIDGE_HOST") or DEFAULT_HOST,
                "BRIDGE_PORT": values.get("BRIDGE_PORT") or DEFAULT_PORT,
                "MC_SERVER_HOST": values.get("MC_SERVER_HOST", "127.0.0.1"),
                "MC_SERVER_PORT": values.get("MC_SERVER_PORT", "44383"),
                "MC_BOT_USERNAME": values.get("MC_BOT_USERNAME", "Synth"),
                "MC_AUTH": "offline",
                # Empty: Mineflayer detects the version. Set it when the server announces one the
                # bundled minecraft-data does not know.
                "MC_VERSION": values.get("MC_VERSION", ""),
                "NODE_OPTIONS": NODE_OPTIONS,
            }
        )
        return env

    def host(self) -> str:
        return self.environment()["BRIDGE_HOST"]

    def port(self) -> int:
        try:
            return int(self.environment()["BRIDGE_PORT"])
        except (TypeError, ValueError):
            return int(DEFAULT_PORT)

    # --------------------------------------------------------------------- state

    def _read_state(self) -> Dict[str, Any]:
        try:
            if self._state_file.exists():
                return json.loads(self._state_file.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            self._log.warning(f"could not read the bridge state: {exc}")
        return {}

    def _write_state(self, state: Dict[str, Any]) -> None:
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            self._state_file.write_text(json.dumps(state), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            self._log.warning(f"could not write the bridge state: {exc}")

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False

    @staticmethod
    def _pid_runs_bridge(pid: int) -> bool:
        """Is ``pid`` really the bridge? After a container is recreated the pid in the state file
        is usually reused by something else, so the command line is what decides."""
        if pid <= 0:
            return False
        cmdline = Path("/proc") / str(pid) / "cmdline"
        if not cmdline.exists():
            return BridgeProcess._pid_alive(pid)
        try:
            raw = cmdline.read_bytes()
        except (ProcessLookupError, FileNotFoundError):
            return False
        except Exception:  # noqa: BLE001
            return BridgeProcess._pid_alive(pid)
        return SCRIPT_NAME in raw.replace(b"\x00", b" ").decode("utf-8", "replace")

    @staticmethod
    def _bridge_pids() -> list[int]:
        """Every process of this user whose command line runs the bridge (``/proc`` scan)."""
        root = Path("/proc")
        if not root.exists():
            return []
        found: list[int] = []
        try:
            entries = list(root.iterdir())
        except Exception:  # noqa: BLE001
            return []
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                raw = (entry / "cmdline").read_bytes()
            except Exception:  # noqa: BLE001
                continue
            if SCRIPT_NAME in raw.replace(b"\x00", b" ").decode("utf-8", "replace"):
                found.append(int(entry.name))
        return found

    def running_pid(self) -> int | None:
        if self._proc is not None and self._proc.returncode is None:
            return self._proc.pid
        pid = int(self._read_state().get("pid", 0) or 0)
        return pid if pid and self._pid_runs_bridge(pid) else None

    async def health(self) -> Dict[str, Any] | None:
        """``GET /health`` of a bridge listening on our port, or ``None``."""
        try:
            import aiohttp

            timeout = aiohttp.ClientTimeout(total=2)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    f"http://{self.host()}:{self.port()}/health"
                ) as resp:
                    return await resp.json()
        except Exception:  # noqa: BLE001
            return None

    async def _reap_orphans(self) -> bool:
        """End every bridge process we do not track (an earlier run's) so the port is free."""
        tracked = self.running_pid()
        orphans = [pid for pid in self._bridge_pids() if pid != tracked]
        for pid in orphans:
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:  # noqa: BLE001
                continue
        if orphans:
            for _ in range(20):
                if await self.health() is None:
                    break
                await asyncio.sleep(0.25)
            self._log.info(
                f"ended {len(orphans)} bridge process(es) left by an earlier run"
            )
        return bool(orphans)

    # ------------------------------------------------------------------- control

    async def start(self) -> Dict[str, Any]:
        """Start the bridge if it is not running (serialised: concurrent callers adopt the first)."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            return await self._start()

    async def _start(self) -> Dict[str, Any]:
        health = await self.health()
        if health is not None and health.get("mineflayer", False):
            return {"ok": True, "detail": "already running", "pid": self.running_pid()}
        if self._node is None or not (self._node / "bin" / "node").exists():
            return {
                "ok": False,
                "detail": "Node.js is not installed for this extension: reinstall it so the "
                "Core fetches it",
            }
        if not self._script.exists():
            return {
                "ok": False,
                "detail": f"the bridge script is missing ({self._script})",
            }
        if not (self._script.parent / "node_modules").is_dir():
            return {
                "ok": False,
                "detail": "the bridge's packages are not installed: reinstall the extension",
            }
        if health is not None:  # something answers but is not a working bridge
            await self._reap_orphans()
        await self._reap_orphans()
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            log_fh = open(self._log_file, "ab")  # noqa: SIM115 - kept open for the child
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "detail": f"failed to open the bridge log: {exc}"}
        try:
            self._proc = await asyncio.create_subprocess_exec(
                str(self._node / "bin" / "node"),
                str(self._script),
                cwd=str(self._data_dir),
                env=self.environment(),
                stdout=log_fh,
                stderr=log_fh,
                start_new_session=(sys.platform != "win32"),
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "detail": f"failed to start the bridge: {exc}"}
        finally:
            try:
                log_fh.close()
            except Exception:  # noqa: BLE001
                pass
        env = self.environment()
        self._write_state(
            {
                "pid": self._proc.pid,
                "started_at": time.time(),
                "bridge_host": env["BRIDGE_HOST"],
                "bridge_port": env["BRIDGE_PORT"],
            }
        )
        self._log.info(f"bridge started (pid={self._proc.pid})")
        return {"ok": True, "detail": "started", "pid": self._proc.pid}

    async def stop(self) -> Dict[str, Any]:
        """Stop the bridge (idempotent)."""
        pid = self.running_pid()
        if not pid:
            self._write_state({})
            return {"ok": True, "detail": "not running"}
        try:
            if self._proc is not None and self._proc.returncode is None:
                self._proc.terminate()
                try:
                    await asyncio.wait_for(self._proc.wait(), timeout=10)
                except asyncio.TimeoutError:
                    self._proc.kill()
            else:
                os.kill(pid, signal.SIGTERM)
                for _ in range(20):
                    if not self._pid_alive(pid):
                        break
                    await asyncio.sleep(0.5)
                if self._pid_alive(pid):
                    os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except Exception as exc:  # noqa: BLE001
            self._log.warning(f"error stopping the bridge: {exc}")
        self._proc = None
        self._write_state({})
        self._log.info("bridge stopped")
        return {"ok": True, "detail": "stopped"}

    def status(self) -> Dict[str, Any]:
        pid = self.running_pid()
        return {
            "ok": True,
            "running": bool(pid),
            "pid": pid,
            "started_at": self._read_state().get("started_at"),
            "installed": self._script.exists()
            and (self._script.parent / "node_modules").is_dir(),
        }

    def logs(self, lines: int = 100) -> Dict[str, Any]:
        lines = max(1, min(int(lines), 2000))
        if not self._log_file.exists():
            return {"ok": True, "lines": [], "detail": "no log file yet"}
        try:
            content = self._log_file.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "detail": f"failed to read the log: {exc}"}
        return {"ok": True, "lines": content.splitlines()[-lines:]}
