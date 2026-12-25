#!/usr/bin/env python3
"""Fast zero-dependency CLI client for Beskar TV Remote (used by Mando & scripts)."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent


def get_config_dir() -> Path:
    override = os.environ.get("BESKAR_TV_CONFIG_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".config" / "beskar-tv-remote").resolve()


def get_socket_path() -> Path:
    return get_config_dir() / "daemon.sock"


def _send_raw(sock_path: Path, payload: dict[str, Any], timeout: float = 16.0) -> dict[str, Any]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(sock_path))
        sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            chunk = sock.recv(8192)
            if not chunk:
                break
            chunks.append(chunk)
            if b"\n" in chunk:
                break
    raw = b"".join(chunks).decode("utf-8").strip()
    if not raw:
        raise RuntimeError("Empty response from beskar-tv-daemon")
    return json.loads(raw)


def _find_daemon_command() -> tuple[list[str], str]:
    env_bin = os.environ.get("BESKAR_TV_DAEMON_BIN", "").strip()
    if env_bin and os.access(env_bin, os.X_OK):
        return ([env_bin], str(Path(env_bin).resolve().parent))

    resolved = Path(__file__).resolve()
    candidates = [
        resolved.parent.parent / "Resources" / "daemon-bundle" / "beskar-tv-daemon",
        Path("/Applications/BeskarTVRemote.app/Contents/Resources/daemon-bundle/beskar-tv-daemon"),
        Path.home() / "Applications" / "BeskarTVRemote.app" / "Contents" / "Resources" / "daemon-bundle" / "beskar-tv-daemon",
    ]
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return ([str(cand)], str(cand.parent))

    venv_py = REPO_ROOT / ".venv" / "bin" / "python"
    py_exe = str(venv_py if venv_py.exists() else Path(sys.executable))
    return ([py_exe, "-m", "daemon.server"], str(REPO_ROOT))


def ensure_daemon(sock_path: Path) -> None:
    if sock_path.exists():
        try:
            res = _send_raw(sock_path, {"action": "ping"}, timeout=1.5)
            if res.get("ok"):
                return
        except OSError:
            pass

    # Try launchctl first if plist is loaded, else spawn standalone/venv daemon
    uid = os.getuid()
    for label in ("com.arielkap.beskar-tv-daemon", "com.mando.beskar-tv-daemon"):
        subprocess.run(
            ["launchctl", "kickstart", "-k", f"gui/{uid}/{label}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )

    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        if sock_path.exists():
            try:
                res = _send_raw(sock_path, {"action": "ping"}, timeout=1.0)
                if res.get("ok"):
                    return
            except OSError:
                pass
        time.sleep(0.1)

    cmd, cwd = _find_daemon_command()
    log_dir = Path.home() / "Library" / "Logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "beskar-tv-daemon.log"

    with open(log_file, "ab") as lf:
        subprocess.Popen(
            cmd,
            cwd=cwd,
            stdout=lf,
            stderr=lf,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        if sock_path.exists():
            try:
                res = _send_raw(sock_path, {"action": "ping"}, timeout=1.0)
                if res.get("ok"):
                    return
            except OSError:
                pass
        time.sleep(0.1)

    raise RuntimeError(f"beskar-tv-daemon did not start on {sock_path}")


def rpc(payload: dict[str, Any], auto_start: bool = True) -> dict[str, Any]:
    sock_path = get_socket_path()
    if auto_start:
        ensure_daemon(sock_path)
    return _send_raw(sock_path, payload)


def _exit_code_for_error(code: str) -> int:
    if code in ("INVALID_INPUT", "INVALID_JSON", "INVALID_REQUEST", "UNKNOWN_ACTION"):
        return 2
    if code in ("PAIRING_REQUIRED", "PAIR_REJECTED", "PAIR_NOT_ACTIVE"):
        return 3
    return 4


def _print_result(res: dict[str, Any], as_json: bool) -> int:
    if as_json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if res.get("ok"):
            return 0
        return _exit_code_for_error((res.get("error") or {}).get("code", ""))

    if not res.get("ok"):
        err = res.get("error") or {}
        print(f"[ERR:{err.get('code', 'ERROR')}] {err.get('message', 'Unknown error')}", file=sys.stderr)
        return _exit_code_for_error(err.get("code", ""))

    data = res.get("data") or {}
    if "devices" in data and "state" not in data:
        devices = data["devices"]
        if not devices:
            print("Brak wykrytych urządzeń Apple TV.")
            return 0
        for d in devices:
            mark = "*" if d.get("selected") else " "
            paired = ",".join(d.get("paired_protocols") or []) or "unpaired"
            print(f"{mark} {d.get('name')} [{d.get('model')}] id={d.get('id')} ({paired})")
        return 0

    if "apps" in data:
        for app in data["apps"]:
            print(f"- {app['name']} ({app['identifier']})")
        return 0

    if "state" in data and "playing" in data:
        sel = data.get("selected_device") or {}
        name = sel.get("name") or "(none)"
        print(f"Urządzenie: {name} | stan={data.get('state')} | zasilanie={data.get('power_state')}")
        app = data.get("app")
        if app:
            print(f"Aplikacja:  {app.get('name')} ({app.get('identifier')})")
        pl = data.get("playing")
        if pl and pl.get("title"):
            pos = pl.get("position")
            tot = pl.get("total_time")
            timing = f" [{pos}s/{tot}s]" if pos is not None and tot else ""
            print(f"Odtwarzane: {pl.get('title')} ({pl.get('device_state')}){timing}")
        if data.get("error"):
            err = data["error"]
            print(f"Uwaga:      [{err.get('code')}] {err.get('message')}")
        return 0

    if "executed" in data:
        print(f"OK: {data['executed']}")
        return 0

    if "launched" in data:
        print(f"OK: uruchomiono {data.get('name')} ({data.get('launched')})")
        return 0

    if "sent_chars" in data:
        print(f"OK: wysłano {data['sent_chars']} znaków ({data['mode']})")
        return 0

    if "caption_mode" in data and "audio" in data and "subtitles" in data:
        print(f"Napisy (Companion CC tryb): {data.get('caption_mode')}")
        audio_list = data.get("audio") or []
        sub_list = data.get("subtitles") or []
        if audio_list:
            print("Język audio: " + ", ".join(f"{'*' if a.get('selected') else ''}{a.get('label')}" for a in audio_list))
        else:
            note = "wymaga sparowania AirPlay" if not data.get("airplay_paired") else "brak aktywnych ścieżek"
            print(f"Język audio: ({note})")
        if sub_list:
            print("Ścieżki napisów: " + ", ".join(f"{'*' if s.get('selected') else ''}{s.get('label')}" for s in sub_list))
        return 0

    if "label" in data and ("caption_mode" in data or "source" in data):
        print(f"OK: {data['label']}")
        return 0

    print(json.dumps(data, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output raw JSON")

    p = argparse.ArgumentParser(prog="beskar-tv", description="Beskar TV Remote CLI", parents=[common])
    p.set_defaults(json=False)
    sub = p.add_subparsers(dest="subcmd", required=True)

    s_scan = sub.add_parser("scan", parents=[common], help="Scan LAN for Apple TVs")
    s_scan.add_argument("--all", action="store_true", help="Include HomePods and Macs")

    sub.add_parser("devices", parents=[common], help="List known devices")

    s_use = sub.add_parser("use", parents=[common], help="Select default Apple TV by name or ID")
    s_use.add_argument("target")

    s_pair = sub.add_parser("pair", parents=[common], help="Pair with Apple TV using 4-digit PIN")
    s_pair.add_argument("--device", default=None)
    s_pair.add_argument("--protocol", choices=("companion", "airplay"), default="companion")
    s_pair.add_argument("--pin", default=None, help="4-digit PIN (omit to prompt interactively)")

    sub.add_parser("status", parents=[common], help="Show connection, power, app, and Now Playing status")

    s_cmd = sub.add_parser("cmd", parents=[common], help="Send remote button command")
    s_cmd.add_argument("action")

    s_vol = sub.add_parser("vol", parents=[common], help="Adjust volume")
    s_vol.add_argument("direction", choices=("up", "down"))

    s_pwr = sub.add_parser("power", parents=[common], help="Turn Apple TV on or off")
    s_pwr.add_argument("state", choices=("on", "off"))

    sub.add_parser("apps", parents=[common], help="List installed apps on Apple TV")

    s_launch = sub.add_parser("launch", parents=[common], help="Launch app by alias or bundle ID")
    s_launch.add_argument("target")

    s_type = sub.add_parser("type", parents=[common], help="Send text to active Apple TV text field")
    s_type.add_argument("text")
    s_type.add_argument("--append", action="store_true")

    sub.add_parser("media-options", parents=[common], help="Show subtitle and audio language options")

    s_subs = sub.add_parser("subs", parents=[common], help="Cycle or set subtitles / closed captions")
    s_subs.add_argument("target", nargs="?", default="cycle", help="cycle | off | 1 | 2 | 3 | <track-id>")

    s_audio = sub.add_parser("audio", parents=[common], help="Switch audio language track (requires AirPlay pairing)")
    s_audio.add_argument("target", nargs="?", default="next", help="next | <track-id>")

    s_daemon = sub.add_parser("daemon", parents=[common], help="Inspect or ping local daemon")
    s_daemon.add_argument("op", choices=("ping", "status"))
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.subcmd == "scan":
            return _print_result(rpc({"action": "scan", "include_all": args.all}), args.json)
        if args.subcmd == "devices":
            return _print_result(rpc({"action": "devices"}), args.json)
        if args.subcmd == "use":
            return _print_result(rpc({"action": "select_device", "target": args.target}), args.json)
        if args.subcmd == "status":
            return _print_result(rpc({"action": "status"}), args.json)
        if args.subcmd == "cmd":
            return _print_result(rpc({"action": "command", "command": args.action}), args.json)
        if args.subcmd == "vol":
            cmd_name = "volume_up" if args.direction == "up" else "volume_down"
            return _print_result(rpc({"action": "command", "command": cmd_name}), args.json)
        if args.subcmd == "power":
            cmd_name = "turn_on" if args.state == "on" else "turn_off"
            return _print_result(rpc({"action": "command", "command": cmd_name}), args.json)
        if args.subcmd == "apps":
            return _print_result(rpc({"action": "apps"}), args.json)
        if args.subcmd == "launch":
            return _print_result(rpc({"action": "launch", "target": args.target}), args.json)
        if args.subcmd == "type":
            return _print_result(rpc({"action": "type_text", "text": args.text, "append": args.append}), args.json)
        if args.subcmd == "media-options":
            return _print_result(rpc({"action": "media_options"}), args.json)
        if args.subcmd == "subs":
            tgt = (args.target or "cycle").strip()
            if tgt == "cycle":
                return _print_result(rpc({"action": "set_subtitles"}), args.json)
            if tgt == "off":
                return _print_result(rpc({"action": "set_subtitles", "disable": True}), args.json)
            if tgt in ("1", "2", "3"):
                return _print_result(rpc({"action": "set_subtitles", "caption_mode": int(tgt)}), args.json)
            return _print_result(rpc({"action": "set_subtitles", "identifier": tgt}), args.json)
        if args.subcmd == "audio":
            tgt = (args.target or "next").strip()
            payload: dict[str, Any] = {"action": "set_audio_language"}
            if tgt != "next":
                payload["identifier"] = tgt
            return _print_result(rpc(payload), args.json)
        if args.subcmd == "daemon":
            if args.op == "ping":
                return _print_result(rpc({"action": "ping"}), args.json)
            return _print_result(rpc({"action": "status"}), args.json)
        if args.subcmd == "pair":
            start_res = rpc({"action": "pair_start", "device_id": args.device, "protocol": args.protocol})
            if not start_res.get("ok"):
                return _print_result(start_res, args.json)
            pin = args.pin
            if not pin:
                dev_name = (start_res.get("data") or {}).get("device_name", "Apple TV")
                pin = getpass.getpass(f"Wpisz 4-cyfrowy kod PIN z ekranu {dev_name} ({args.protocol}): ")
            fin_res = rpc({"action": "pair_submit", "pin": pin})
            return _print_result(fin_res, args.json)
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": {"code": "CLI_ERROR", "message": str(exc)}}))
        else:
            print(f"[ERR:CLI] {exc}", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
