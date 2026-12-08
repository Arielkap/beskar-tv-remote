"""Local secure configuration, credential storage (0600), and flock locking."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from pathlib import Path
from typing import Any


def default_config_dir() -> Path:
    """Return user config directory for beskar-tv-remote."""
    override = os.environ.get("BESKAR_TV_CONFIG_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".config" / "beskar-tv-remote").resolve()


class InstanceLock:
    """Exclusive non-blocking flock guard preventing multiple daemon instances."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fd: int | None = None

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.lock_path.parent, 0o700)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            raise RuntimeError("Another beskar-tv-daemon instance is already running") from exc
        os.fchmod(fd, 0o600)
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        self._fd = fd

    def release(self) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None


class CredentialStore:
    """Atomic 0600 JSON store for selected Apple TV and pairing credentials."""

    def __init__(self, config_dir: Path | None = None) -> None:
        self.config_dir = config_dir or default_config_dir()
        self.config_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.config_dir, 0o700)
        self.creds_path = self.config_dir / "credentials.json"
        self.socket_path = self.config_dir / "daemon.sock"
        self.lock_path = self.config_dir / "daemon.lock"
        self._data: dict[str, Any] = self._load()

    def _empty_data(self) -> dict[str, Any]:
        return {
            "version": 1,
            "selected_device_id": None,
            "devices": {},
        }

    def _load(self) -> dict[str, Any]:
        if not self.creds_path.exists():
            return self._empty_data()
        os.chmod(self.creds_path, 0o600)
        try:
            raw = self.creds_path.read_text(encoding="utf-8")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict) or not isinstance(parsed.get("devices"), dict):
                return self._empty_data()
            return parsed
        except (OSError, json.JSONDecodeError):
            return self._empty_data()

    def _save(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        payload = json.dumps(self._data, indent=2, sort_keys=True) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".creds.", suffix=".tmp", dir=str(self.config_dir))
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_name, self.creds_path)
            os.chmod(self.creds_path, 0o600)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    @property
    def selected_device_id(self) -> str | None:
        val = self._data.get("selected_device_id")
        return val if isinstance(val, str) and val else None

    def set_selected_device(self, device_id: str) -> None:
        self._data["selected_device_id"] = device_id
        self._save()

    def upsert_device(self, device_id: str, name: str, model: str, address: str) -> None:
        devices = self._data.setdefault("devices", {})
        entry = devices.get(device_id, {})
        if not isinstance(entry, dict):
            entry = {}
        entry.update(
            {
                "id": device_id,
                "name": name,
                "model": model,
                "address": address,
                "credentials": entry.get("credentials", {}),
            }
        )
        devices[device_id] = entry
        if not self.selected_device_id:
            self._data["selected_device_id"] = device_id
        self._save()

    def get_device(self, device_id: str) -> dict[str, Any] | None:
        entry = self._data.get("devices", {}).get(device_id)
        return entry if isinstance(entry, dict) else None

    def list_devices(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for dev_id, entry in self._data.get("devices", {}).items():
            if not isinstance(entry, dict):
                continue
            creds = entry.get("credentials") or {}
            out.append(
                {
                    "id": dev_id,
                    "name": entry.get("name", dev_id),
                    "model": entry.get("model", "Unknown"),
                    "address": entry.get("address", ""),
                    "paired_protocols": sorted(k for k, v in creds.items() if v),
                    "selected": dev_id == self.selected_device_id,
                }
            )
        return out

    def get_credentials(self, device_id: str) -> dict[str, str]:
        entry = self.get_device(device_id)
        if not entry:
            return {}
        creds = entry.get("credentials") or {}
        return {str(k): str(v) for k, v in creds.items() if isinstance(k, str) and isinstance(v, str) and v}

    def save_credential(self, device_id: str, protocol: str, credential: str) -> None:
        devices = self._data.setdefault("devices", {})
        entry = devices.setdefault(device_id, {"id": device_id, "credentials": {}})
        creds = entry.setdefault("credentials", {})
        creds[protocol] = credential
        self._save()
