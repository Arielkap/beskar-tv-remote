"""Protocol definitions, input validation, and state machine for Beskar TV Remote."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any

MAX_TEXT_LEN = 512
MAX_REQUEST_BYTES = 65536
MIN_TIMEOUT_SEC = 1.0
MAX_TIMEOUT_SEC = 15.0
DEFAULT_TIMEOUT_SEC = 6.0

_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9:._-]{2,128}$")
_PIN_RE = re.compile(r"^\d{4}$")

ALLOWED_COMMANDS: dict[str, tuple[str, str]] = {
    # Navigation
    "up": ("remote_control", "up"),
    "down": ("remote_control", "down"),
    "left": ("remote_control", "left"),
    "right": ("remote_control", "right"),
    "select": ("remote_control", "select"),
    "menu": ("remote_control", "menu"),
    "home": ("remote_control", "home"),
    "home_hold": ("remote_control", "home_hold"),
    "top_menu": ("remote_control", "top_menu"),
    "control_center": ("remote_control", "control_center"),
    "guide": ("remote_control", "guide"),
    "screensaver": ("remote_control", "screensaver"),
    # Media playback
    "play": ("remote_control", "play"),
    "pause": ("remote_control", "pause"),
    "play_pause": ("remote_control", "play_pause"),
    "stop": ("remote_control", "stop"),
    "next": ("remote_control", "next"),
    "previous": ("remote_control", "previous"),
    "skip_forward": ("remote_control", "skip_forward"),
    "skip_backward": ("remote_control", "skip_backward"),
    # Audio (HID volume keys via remote_control avoid CompanionAudio's 5s volume-event hang on HDMI-CEC/IR TVs)
    "volume_up": ("remote_control", "volume_up"),
    "volume_down": ("remote_control", "volume_down"),
    # Power
    "turn_on": ("power", "turn_on"),
    "turn_off": ("power", "turn_off"),
    "wakeup": ("remote_control", "wakeup"),
    "suspend": ("remote_control", "suspend"),
}

APP_ALIASES: dict[str, tuple[str, ...]] = {
    "swiftfin": ("org.jellyfin.swiftfin", "swiftfin"),
    "jellyfin": ("org.jellyfin.swiftfin", "swiftfin"),
    "youtube": ("com.google.ios.youtube", "youtube"),
    "netflix": ("com.netflix.netflix", "netflix"),
    "appletv": ("com.apple.tvwatchlist", "com.apple.tv", "apple tv", "tv"),
    "tv": ("com.apple.tvwatchlist", "com.apple.tv", "tv"),
    "infuse": ("com.firecore.infuse", "infuse"),
    "music": ("com.apple.tvmusic", "music"),
    "settings": ("com.apple.tvsettings", "settings", "ustawienia"),
    "photos": ("com.apple.tvphotos", "photos", "zdjęcia"),
    "appstore": ("com.apple.tvappstore", "app store"),
}


class ValidationError(ValueError):
    """Raised when incoming IPC or CLI input fails validation."""


class SessionState(str, Enum):
    DISCONNECTED = "disconnected"
    SCANNING = "scanning"
    PAIRING_PIN_REQUIRED = "pairing_pin_required"
    READY = "ready"
    ERROR = "error"


class RemoteAction(str, Enum):
    SCAN = "scan"
    PAIR_START = "pair_start"
    PAIR_SUBMIT = "pair_submit"
    STATUS = "status"
    COMMAND = "command"
    LAUNCH = "launch"
    TYPE_TEXT = "type_text"


def clamp_timeout(raw: float | int | None) -> float:
    """Clamp network timeout to [MIN_TIMEOUT_SEC, MAX_TIMEOUT_SEC]."""
    if raw is None:
        return DEFAULT_TIMEOUT_SEC
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Invalid timeout value") from exc
    if val != val:  # NaN check
        return DEFAULT_TIMEOUT_SEC
    return max(MIN_TIMEOUT_SEC, min(MAX_TIMEOUT_SEC, val))


def validate_device_id(value: Any) -> str:
    """Validate Apple TV identifier against strict safe charset."""
    if not isinstance(value, str):
        raise ValidationError("Device identifier must be a string")
    cleaned = value.strip()
    if ".." in cleaned or not _DEVICE_ID_RE.match(cleaned):
        raise ValidationError("Invalid device identifier format")
    return cleaned


def validate_text(value: Any) -> str:
    """Validate text sent to Apple TV keyboard (1..512 chars, no control chars)."""
    if not isinstance(value, str):
        raise ValidationError("Text must be a string")
    if not value:
        raise ValidationError("Text cannot be empty")
    if len(value) > MAX_TEXT_LEN:
        raise ValidationError(f"Text exceeds maximum length of {MAX_TEXT_LEN} characters")
    for ch in value:
        cp = ord(ch)
        if cp < 0x20 or cp == 0x7F:
            raise ValidationError("Text contains forbidden control characters")
    return value


def validate_pin(value: Any) -> str:
    """Validate 4-digit pairing PIN."""
    if not isinstance(value, str):
        raise ValidationError("PIN must be a string")
    cleaned = value.strip()
    if not _PIN_RE.match(cleaned):
        raise ValidationError("PIN must be exactly 4 digits")
    return cleaned


def validate_protocol(value: Any) -> str:
    """Validate pairing protocol name."""
    if not isinstance(value, str):
        raise ValidationError("Protocol must be a string")
    cleaned = value.strip().lower()
    if cleaned not in ("companion", "airplay"):
        raise ValidationError("Protocol must be 'companion' or 'airplay'")
    return cleaned


def validate_command(value: Any) -> str:
    """Validate remote control command against static whitelist."""
    if not isinstance(value, str):
        raise ValidationError("Command must be a string")
    cleaned = value.strip().lower()
    if cleaned not in ALLOWED_COMMANDS:
        raise ValidationError(f"Unsupported command: {cleaned}")
    return cleaned


def validate_app_target(value: Any) -> str:
    """Validate bundle ID or friendly app alias."""
    if not isinstance(value, str):
        raise ValidationError("App target must be a string")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 128 or ".." in cleaned:
        raise ValidationError("Invalid app target")
    for ch in cleaned:
        cp = ord(ch)
        if cp < 0x20 or cp == 0x7F:
            raise ValidationError("App target contains control characters")
    return cleaned


def is_apple_tv_device(model_str: str | None, os_name: str | None, has_companion_pairing: bool) -> bool:
    """Identify Apple TV devices while excluding Macs and standalone HomePods."""
    m = (model_str or "").lower()
    o = (os_name or "").lower()
    if "macos" in o or m.startswith("mac"):
        return False
    if "homepod" in m:
        return False
    if "appletv" in m or "tvos" in o:
        return True
    return has_companion_pairing


def action_allowed(state: SessionState, action: RemoteAction) -> bool:
    """Enforce state-machine invariant verified in BeskarTvRemote.lean."""
    if action in (RemoteAction.SCAN, RemoteAction.STATUS):
        return True
    if action == RemoteAction.PAIR_START:
        return state != SessionState.READY
    if action == RemoteAction.PAIR_SUBMIT:
        return state == SessionState.PAIRING_PIN_REQUIRED
    if action in (RemoteAction.COMMAND, RemoteAction.LAUNCH, RemoteAction.TYPE_TEXT):
        return state == SessionState.READY
    return False


@dataclass
class SessionTracker:
    """Tracks pairing/connection state transitions consistent with Lean invariants."""

    state: SessionState = SessionState.DISCONNECTED

    def begin_scan(self) -> None:
        if self.state in (SessionState.DISCONNECTED, SessionState.ERROR):
            self.state = SessionState.SCANNING

    def device_selected(self, has_credentials: bool) -> None:
        if self.state in (SessionState.SCANNING, SessionState.READY, SessionState.DISCONNECTED, SessionState.ERROR):
            self.state = SessionState.READY if has_credentials else SessionState.PAIRING_PIN_REQUIRED

    def pin_submitted(self, accepted: bool) -> None:
        if self.state == SessionState.PAIRING_PIN_REQUIRED:
            self.state = SessionState.READY if accepted else SessionState.PAIRING_PIN_REQUIRED

    def cancel_pair(self) -> None:
        if self.state == SessionState.PAIRING_PIN_REQUIRED:
            self.state = SessionState.DISCONNECTED

    def disconnect(self) -> None:
        self.state = SessionState.DISCONNECTED

    def fail(self) -> None:
        self.state = SessionState.ERROR
