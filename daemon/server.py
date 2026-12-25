"""Async UNIX-socket daemon wrapping pyatv for Beskar TV Remote."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import plistlib
import signal
import sys
import warnings
from pathlib import Path
from plistlib import UID
from typing import Any

import pyatv
from pyatv import const, exceptions, interface
from pyatv.protocols.companion.api import MediaControlCommand
from pyatv.protocols.mrp import messages as mrp_messages
from pyatv.protocols.mrp import protobuf as mrp_protobuf

from daemon.protocol import (
    ALLOWED_COMMANDS,
    APP_ALIASES,
    DEFAULT_TIMEOUT_SEC,
    MAX_REQUEST_BYTES,
    RemoteAction,
    SessionState,
    SessionTracker,
    ValidationError,
    action_allowed,
    clamp_timeout,
    is_apple_tv_device,
    validate_app_target,
    validate_command,
    validate_device_id,
    validate_pin,
    validate_protocol,
    validate_text,
)
from daemon.store import CredentialStore, InstanceLock

LOG = logging.getLogger("beskar-tv-daemon")

_PROTOCOL_MAP = {
    "companion": const.Protocol.Companion,
    "airplay": const.Protocol.AirPlay,
}


class DaemonError(Exception):
    """Structured error returned over the JSON-line socket."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class BeskarTvDaemon:
    """Manages Apple TV discovery, pairing, connection reuse, and IPC commands."""

    def __init__(self, store: CredentialStore | None = None) -> None:
        self.store = store or CredentialStore()
        self._configs: dict[str, interface.BaseConfig] = {}
        self._atv: interface.AppleTV | None = None
        self._connected_id: str | None = None
        self._pairing_handler: interface.PairingHandler | None = None
        self._pairing_device_id: str | None = None
        self._pairing_protocol: str | None = None
        self._tracker = SessionTracker()
        self._op_lock = asyncio.Lock()

    async def close(self) -> None:
        await self._close_pairing()
        await self._disconnect()

    async def _close_pairing(self) -> None:
        if self._pairing_handler is not None:
            try:
                await self._pairing_handler.close()
            except Exception:
                pass
            self._pairing_handler = None
            self._pairing_device_id = None
            self._pairing_protocol = None

    async def _disconnect(self) -> None:
        if self._atv is not None:
            try:
                self._atv.close()
            except Exception:
                pass
            self._atv = None
            self._connected_id = None
        if self._tracker.state == SessionState.READY:
            self._tracker.disconnect()

    def _sync_state_for_device(self, device_id: str | None) -> SessionState:
        if self._pairing_handler is not None and self._pairing_device_id == device_id:
            self._tracker.state = SessionState.PAIRING_PIN_REQUIRED
            return self._tracker.state
        if not device_id:
            self._tracker.state = SessionState.DISCONNECTED
            return self._tracker.state
        creds = self.store.get_credentials(device_id)
        if creds.get("companion"):
            self._tracker.state = SessionState.READY
        else:
            self._tracker.state = SessionState.PAIRING_PIN_REQUIRED
        return self._tracker.state

    def _apply_credentials(self, cfg: interface.BaseConfig, device_id: str) -> None:
        creds = self.store.get_credentials(device_id)
        for proto_name, cred in creds.items():
            proto = _PROTOCOL_MAP.get(proto_name)
            if proto is not None and cred:
                cfg.set_credentials(proto, cred)

    async def scan(self, include_all: bool = False, timeout: float = 4.0) -> list[dict[str, Any]]:
        loop = asyncio.get_running_loop()
        t = clamp_timeout(timeout)
        self._tracker.begin_scan()
        found = await pyatv.scan(loop, timeout=int(round(t)))
        results: list[dict[str, Any]] = []
        for cfg in found:
            dev_id = cfg.identifier
            if not dev_id:
                continue
            companion_svc = cfg.get_service(const.Protocol.Companion)
            has_comp_pair = bool(companion_svc and companion_svc.pairing != const.PairingRequirement.Unsupported)
            model_str = cfg.device_info.model_str or "Unknown"
            os_str = str(cfg.device_info.operating_system.name)
            apple_tv = is_apple_tv_device(model_str, os_str, has_comp_pair)
            if not include_all and not apple_tv:
                continue

            self._configs[dev_id] = cfg
            if apple_tv:
                self.store.upsert_device(dev_id, cfg.name or dev_id, model_str, str(cfg.address))

            stored_creds = self.store.get_credentials(dev_id)
            services_info = [
                {
                    "protocol": svc.protocol.name.lower(),
                    "port": svc.port,
                    "pairing": svc.pairing.name.lower(),
                }
                for svc in cfg.services
            ]
            results.append(
                {
                    "id": dev_id,
                    "name": cfg.name or dev_id,
                    "model": model_str,
                    "version": cfg.device_info.version or "",
                    "address": str(cfg.address),
                    "is_apple_tv": apple_tv,
                    "paired_protocols": sorted(k for k, v in stored_creds.items() if v),
                    "selected": dev_id == self.store.selected_device_id,
                    "services": services_info,
                }
            )
        if self.store.selected_device_id:
            self._sync_state_for_device(self.store.selected_device_id)
        else:
            self._tracker.disconnect()
        return results

    async def _resolve_config(self, device_id: str | None = None, timeout: float = DEFAULT_TIMEOUT_SEC) -> tuple[str, interface.BaseConfig]:
        target_id = validate_device_id(device_id) if device_id else self.store.selected_device_id
        if not target_id:
            await self.scan(include_all=False, timeout=min(timeout, 4.0))
            target_id = self.store.selected_device_id
        if not target_id:
            raise DaemonError("NO_DEVICE", "No Apple TV found on local network")

        cfg = self._configs.get(target_id)
        if cfg is None:
            loop = asyncio.get_running_loop()
            found = await pyatv.scan(loop, identifier=target_id, timeout=int(round(clamp_timeout(timeout))))
            if not found:
                # Fallback full scan in case identifier matched one of all_identifiers
                await self.scan(include_all=True, timeout=min(timeout, 4.0))
                cfg = self._configs.get(target_id)
            else:
                cfg = found[0]
                self._configs[target_id] = cfg

        if cfg is None:
            raise DaemonError("DEVICE_UNREACHABLE", f"Apple TV '{target_id}' not found on LAN")

        self._apply_credentials(cfg, target_id)
        return target_id, cfg

    async def _ensure_connected(self, device_id: str | None = None, timeout: float = DEFAULT_TIMEOUT_SEC) -> interface.AppleTV:
        target_id, cfg = await self._resolve_config(device_id, timeout)
        state = self._sync_state_for_device(target_id)
        if not action_allowed(state, RemoteAction.COMMAND):
            raise DaemonError("PAIRING_REQUIRED", f"Apple TV '{cfg.name}' requires Companion pairing first")

        if self._atv is not None and self._connected_id == target_id:
            return self._atv

        await self._disconnect()
        loop = asyncio.get_running_loop()
        try:
            self._atv = await asyncio.wait_for(pyatv.connect(cfg, loop), timeout=clamp_timeout(timeout))
            self._connected_id = target_id
            self._tracker.state = SessionState.READY
            return self._atv
        except asyncio.TimeoutError as exc:
            self._tracker.fail()
            raise DaemonError("TIMEOUT", f"Timed out connecting to {cfg.name}") from exc
        except Exception as exc:
            self._tracker.fail()
            raise DaemonError("CONNECTION_FAILED", f"Failed to connect to {cfg.name}: {exc}") from exc

    async def _run_on_atv(self, fn, timeout: float = DEFAULT_TIMEOUT_SEC):
        t = clamp_timeout(timeout)
        last_exc: Exception | None = None
        for attempt in range(2):
            atv = await self._ensure_connected(timeout=t)
            try:
                return await asyncio.wait_for(fn(atv), timeout=t)
            except asyncio.TimeoutError as exc:
                await self._disconnect()
                raise DaemonError("TIMEOUT", "Apple TV command timed out") from exc
            except DaemonError:
                raise
            except Exception as exc:
                last_exc = exc
                await self._disconnect()
                if attempt == 0:
                    continue
        raise DaemonError("COMMAND_FAILED", f"Command failed: {last_exc}")

    async def select_device(self, identifier_or_name: str, timeout: float = 4.0) -> dict[str, Any]:
        target = identifier_or_name.strip()
        if not target or len(target) > 128:
            raise ValidationError("Invalid device selector")

        known = self.store.list_devices()
        matched_id: str | None = None
        for d in known:
            if d["id"] == target or d["name"].lower() == target.lower():
                matched_id = d["id"]
                break

        if matched_id is None:
            scanned = await self.scan(include_all=False, timeout=timeout)
            for d in scanned:
                if d["id"] == target or d["name"].lower() == target.lower():
                    matched_id = d["id"]
                    break

        if matched_id is None:
            matched_id = validate_device_id(target)

        if matched_id != self._connected_id:
            await self._disconnect()
        self.store.set_selected_device(matched_id)
        state = self._sync_state_for_device(matched_id)
        return {
            "selected_device_id": matched_id,
            "state": state.value,
            "devices": self.store.list_devices(),
        }

    async def pair_start(self, device_id: str | None = None, protocol: str = "companion", timeout: float = 6.0) -> dict[str, Any]:
        proto_name = validate_protocol(protocol)
        await self._close_pairing()
        await self._disconnect()

        target_id, cfg = await self._resolve_config(device_id, timeout)
        self.store.set_selected_device(target_id)
        proto_enum = _PROTOCOL_MAP[proto_name]
        svc = cfg.get_service(proto_enum)
        if svc is None:
            raise DaemonError("PROTOCOL_UNSUPPORTED", f"Device '{cfg.name}' does not expose {proto_name}")

        loop = asyncio.get_running_loop()
        handler = await asyncio.wait_for(pyatv.pair(cfg, proto_enum, loop), timeout=clamp_timeout(timeout))
        try:
            await asyncio.wait_for(handler.begin(), timeout=clamp_timeout(timeout))
        except Exception as exc:
            await handler.close()
            raise DaemonError("PAIR_BEGIN_FAILED", f"Failed to start {proto_name} pairing: {exc}") from exc

        self._pairing_handler = handler
        self._pairing_device_id = target_id
        self._pairing_protocol = proto_name
        self._tracker.state = SessionState.PAIRING_PIN_REQUIRED

        LOG.info("pair_start: device=%s protocol=%s", target_id, proto_name)
        return {
            "device_id": target_id,
            "device_name": cfg.name,
            "protocol": proto_name,
            "device_provides_pin": bool(handler.device_provides_pin),
            "state": self._tracker.state.value,
        }

    async def pair_submit(self, pin: str, timeout: float = 15.0) -> dict[str, Any]:
        clean_pin = validate_pin(pin)
        if self._pairing_handler is None or not self._pairing_device_id or not self._pairing_protocol:
            raise DaemonError("PAIR_NOT_ACTIVE", "Brak aktywnej sesji parowania; kliknij Start Companion ponownie.")

        handler = self._pairing_handler
        dev_id = self._pairing_device_id
        proto_name = self._pairing_protocol
        t = max(10.0, clamp_timeout(timeout))

        try:
            LOG.info("pair_submit: device=%s protocol=%s", dev_id, proto_name)
            handler.pin(int(clean_pin))
            await asyncio.wait_for(handler.finish(), timeout=t)
            if not handler.has_paired:
                self._tracker.pin_submitted(False)
                raise DaemonError("PAIR_REJECTED", "Apple TV odrzuciło kod PIN")
            cred = handler.service.credentials
            if cred:
                self.store.save_credential(dev_id, proto_name, str(cred))
            await self._disconnect()
            self._tracker.pin_submitted(True)
            LOG.info("pair_submit succeeded: device=%s protocol=%s", dev_id, proto_name)
            return {
                "device_id": dev_id,
                "protocol": proto_name,
                "paired": True,
                "paired_protocols": sorted(self.store.get_credentials(dev_id).keys()),
                "state": self._sync_state_for_device(dev_id).value,
            }
        except DaemonError as exc:
            LOG.warning("pair_submit daemon error (%s): %s", exc.code, exc.message)
            raise
        except Exception as exc:
            self._tracker.pin_submitted(False)
            LOG.warning("pair_submit failed: %s", exc)
            raise DaemonError("PAIR_FAILED", f"Parowanie nieudane ({type(exc).__name__}): {exc}") from exc
        finally:
            await self._close_pairing()

    async def pair_cancel(self) -> dict[str, Any]:
        await self._close_pairing()
        self._tracker.cancel_pair()
        return {"cancelled": True, "state": self._sync_state_for_device(self.store.selected_device_id).value}

    async def status(self, timeout: float = DEFAULT_TIMEOUT_SEC) -> dict[str, Any]:
        dev_id = self.store.selected_device_id
        state = self._sync_state_for_device(dev_id)
        dev_info = self.store.get_device(dev_id) if dev_id else None
        creds = self.store.get_credentials(dev_id) if dev_id else {}

        base: dict[str, Any] = {
            "state": state.value,
            "selected_device": {
                "id": dev_id,
                "name": dev_info.get("name") if dev_info else None,
                "model": dev_info.get("model") if dev_info else None,
                "paired_protocols": sorted(creds.keys()),
            }
            if dev_id
            else None,
            "devices": self.store.list_devices(),
            "connected": False,
            "power_state": "unknown",
            "app": None,
            "playing": None,
        }

        if not dev_id or not creds.get("companion"):
            return base

        async def _fetch(atv: interface.AppleTV) -> dict[str, Any]:
            p_state = "unknown"
            try:
                p_state = atv.power.power_state.name.lower()
            except Exception:
                pass
            app_obj = None
            try:
                a = atv.metadata.app
                if a:
                    app_obj = {"name": a.name, "identifier": a.identifier}
            except Exception:
                pass
            playing_obj = None
            try:
                pl = await atv.metadata.playing()
                playing_obj = {
                    "title": pl.title,
                    "artist": pl.artist,
                    "series_name": pl.series_name,
                    "season_number": pl.season_number,
                    "episode_number": pl.episode_number,
                    "device_state": pl.device_state.name.lower() if pl.device_state else "unknown",
                    "media_type": pl.media_type.name.lower() if pl.media_type else "unknown",
                    "position": pl.position,
                    "total_time": pl.total_time,
                }
            except Exception:
                pass
            return {
                "connected": True,
                "power_state": p_state,
                "app": app_obj,
                "playing": playing_obj,
            }

        try:
            live = await self._run_on_atv(_fetch, timeout=timeout)
            base.update(live)
            base["state"] = SessionState.READY.value
        except DaemonError as exc:
            base["error"] = {"code": exc.code, "message": exc.message}
        return base

    async def execute_command(self, command: str, timeout: float = DEFAULT_TIMEOUT_SEC) -> dict[str, Any]:
        cmd = validate_command(command)
        iface_name, method_name = ALLOWED_COMMANDS[cmd]

        async def _run(atv: interface.AppleTV) -> None:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                iface = getattr(atv, iface_name)
                fn = getattr(iface, method_name)
                try:
                    await fn()
                except exceptions.NotSupportedError:
                    if cmd in ("volume_up", "volume_down") and iface_name != "audio":
                        await getattr(atv.audio, method_name)()
                    else:
                        raise

        await self._run_on_atv(_run, timeout=timeout)
        return {"executed": cmd}

    async def list_apps(self, timeout: float = DEFAULT_TIMEOUT_SEC) -> list[dict[str, str]]:
        async def _run(atv: interface.AppleTV) -> list[dict[str, str]]:
            apps = await atv.apps.app_list()
            return sorted(
                [{"name": a.name, "identifier": a.identifier} for a in apps if a.identifier],
                key=lambda x: x["name"].lower(),
            )

        return await self._run_on_atv(_run, timeout=timeout)

    async def launch_app(self, target: str, timeout: float = DEFAULT_TIMEOUT_SEC) -> dict[str, Any]:
        clean = validate_app_target(target)
        apps = await self.list_apps(timeout=timeout)
        low = clean.lower()

        resolved_id: str | None = None
        resolved_name: str | None = None

        candidates = list(APP_ALIASES.get(low, ())) + [clean]
        for cand in candidates:
            cand_low = cand.lower()
            for app in apps:
                if app["identifier"].lower() == cand_low or app["name"].lower() == cand_low:
                    resolved_id = app["identifier"]
                    resolved_name = app["name"]
                    break
            if resolved_id:
                break

        if not resolved_id:
            for app in apps:
                if low in app["name"].lower() or low in app["identifier"].lower():
                    resolved_id = app["identifier"]
                    resolved_name = app["name"]
                    break

        launch_id = resolved_id or clean

        async def _run(atv: interface.AppleTV) -> None:
            await atv.apps.launch_app(launch_id)

        await self._run_on_atv(_run, timeout=timeout)
        return {"launched": launch_id, "name": resolved_name or launch_id}

    async def type_text(self, text: str, append: bool = False, timeout: float = DEFAULT_TIMEOUT_SEC) -> dict[str, Any]:
        clean = validate_text(text)

        async def _run(atv: interface.AppleTV) -> None:
            if append:
                await atv.keyboard.text_append(clean)
            else:
                await atv.keyboard.text_set(clean)

        await self._run_on_atv(_run, timeout=timeout)
        return {"sent_chars": len(clean), "mode": "append" if append else "set"}

    @staticmethod
    def _companion_api(atv: interface.AppleTV):
        rc = getattr(atv, "remote_control", None)
        for inst in getattr(rc, "instances", []) if rc is not None else []:
            api = getattr(inst, "api", None)
            if api is not None and hasattr(api, "mediacontrol_command"):
                return api
        main_inst = getattr(rc, "main_instance", None)
        api = getattr(main_inst, "api", None)
        if api is not None and hasattr(api, "mediacontrol_command"):
            return api
        return None

    @staticmethod
    def _mrp_psm(atv: interface.AppleTV):
        meta = getattr(atv, "metadata", None)
        for inst in getattr(meta, "instances", []) if meta is not None else []:
            psm = getattr(inst, "psm", None)
            if psm is not None and getattr(psm, "protocol", None) is not None:
                return psm
        main_inst = getattr(meta, "main_instance", None)
        psm = getattr(main_inst, "psm", None)
        if psm is not None and getattr(psm, "protocol", None) is not None:
            return psm
        return None

    async def _fetch_caption_mode(self, atv: interface.AppleTV) -> int | None:
        api = self._companion_api(atv)
        if api is None:
            return None
        try:
            resp = await api.mediacontrol_command(MediaControlCommand.GetCaptionSettings)
            val = (resp or {}).get("_c", {}).get("_mcs")
            return int(val) if isinstance(val, int) else None
        except Exception:
            return None

    @staticmethod
    def _archive_language_option(opt: Any) -> bytes:
        """Encode MRP LanguageOption as NSKeyedArchiver binary plist expected by Apple MediaRemote."""
        pb_bytes = opt.SerializeToString()
        chars = [str(c) for c in (list(getattr(opt, "characteristics", []) or []))]
        objects: list[Any] = [
            "$null",
            {
                "$class": UID(9),
                "kMRLanguageOptionDisplayName": UID(3),
                "kMRLanguageOptionType": int(getattr(opt, "type", 0) or 0),
                "KMRLanguageOptionCharacteristics": UID(10) if chars else UID(0),
                "kMRLanguageOptionIdentifier": UID(4),
                "protobuf": UID(5),
                "kMRLanguageOptionLanguageTag": UID(2),
            },
            str(getattr(opt, "languageTag", "") or ""),
            str(getattr(opt, "displayName", "") or ""),
            str(getattr(opt, "identifier", "") or ""),
            {"data": UID(6), "$class": UID(8)},
            {"NS.data": pb_bytes, "$class": UID(7)},
            {"$classname": "NSMutableData", "$classes": ["NSMutableData", "NSData", "NSObject"]},
            {"$classname": "_MRLanguageOptionProtobuf", "$classes": ["_MRLanguageOptionProtobuf", "PBCodable", "NSObject"]},
            {"$classname": "MRLanguageOption", "$classes": ["MRLanguageOption", "NSObject"]},
        ]
        if chars:
            base_idx = 11
            objects.append(
                {
                    "NS.objects": [UID(base_idx + i) for i in range(len(chars))],
                    "$class": UID(base_idx + len(chars)),
                }
            )
            objects.extend(chars)
            objects.append(
                {"$classname": "NSMutableArray", "$classes": ["NSMutableArray", "NSArray", "NSObject"]}
            )
        payload = {
            "$version": 100000,
            "$archiver": "NSKeyedArchiver",
            "$top": {"root": UID(1)},
            "$objects": objects,
        }
        return plistlib.dumps(payload, fmt=plistlib.FMT_BINARY)

    async def _fetch_mrp_languages(
        self, atv: interface.AppleTV
    ) -> tuple[bool, Any, str | None, list[tuple[dict[str, Any], Any]], list[tuple[dict[str, Any], Any]]]:
        psm = self._mrp_psm(atv)
        if psm is None:
            return False, None, None, [], []

        location = getattr(getattr(psm, "playing", None), "location", 0) or 0
        req_msg = mrp_messages.playback_queue_request(location, width=-1, height=-1)
        req_inner = mrp_protobuf.extract_inner(req_msg)
        req_inner.includeLanguageOptions = True
        req_inner.includeMetadata = True

        resp = await psm.protocol.send_and_receive(req_msg)
        if not resp or not resp.HasField("type"):
            return True, None, None, [], []

        pq_inner = mrp_protobuf.extract_inner(resp)
        player_path = getattr(pq_inner, "playerPath", None)
        pq = pq_inner.playbackQueue
        items = list(getattr(pq, "contentItems", []) or [])
        if not items:
            return True, player_path, None, [], []
        idx = location if 0 <= location < len(items) else 0
        item = items[idx]
        item_id = getattr(item, "identifier", None) or None

        active_ids: set[str] = set()
        for cur in list(getattr(item, "currentLanguageOptions", []) or []):
            if cur.identifier:
                active_ids.add(cur.identifier)
            elif cur.displayName or cur.languageTag:
                active_ids.add(f"{cur.type}:{cur.languageTag}:{cur.displayName}")

        audio_tracks: list[tuple[dict[str, Any], Any]] = []
        subtitle_tracks: list[tuple[dict[str, Any], Any]] = []

        for group in list(getattr(item, "availableLanguageOptions", []) or []):
            allow_empty = bool(getattr(group, "allowEmptySelection", False))
            for opt in list(getattr(group, "languageOptions", []) or []):
                opt_key = opt.identifier or f"{opt.type}:{opt.languageTag}:{opt.displayName}"
                label = (opt.displayName or opt.languageTag or opt.identifier or "Unknown").strip()
                entry = {
                    "identifier": opt.identifier or opt_key,
                    "label": label,
                    "language_tag": opt.languageTag or "",
                    "selected": opt_key in active_ids,
                    "allow_empty": allow_empty,
                }
                if opt.type == 0:
                    audio_tracks.append((entry, opt))
                elif opt.type == 1:
                    subtitle_tracks.append((entry, opt))

        return True, player_path, item_id, audio_tracks, subtitle_tracks

    async def get_media_options(self, timeout: float = DEFAULT_TIMEOUT_SEC) -> dict[str, Any]:
        dev_id = self.store.selected_device_id
        airplay_paired = bool(dev_id and self.store.get_credentials(dev_id).get("airplay"))

        async def _run(atv: interface.AppleTV) -> dict[str, Any]:
            cap_mode = await self._fetch_caption_mode(atv)
            mrp_avail, _, _, audio_pairs, sub_pairs = await self._fetch_mrp_languages(atv)
            return {
                "caption_mode": cap_mode,
                "airplay_paired": airplay_paired,
                "mrp_available": mrp_avail,
                "audio": [e for e, _ in audio_pairs],
                "subtitles": [e for e, _ in sub_pairs],
            }

        return await self._run_on_atv(_run, timeout=timeout)

    async def _send_mrp_language_cmd(
        self,
        atv: interface.AppleTV,
        cmd_id: int,
        raw_opt: Any,
        player_path: Any = None,
        item_id: str | None = None,
    ) -> None:
        psm = self._mrp_psm(atv)
        if psm is None:
            raise DaemonError("NOT_SUPPORTED", "Brak aktywnego połączenia MRP")
        opts: dict[str, Any] = {"languageOption": self._archive_language_option(raw_opt)}
        if item_id:
            opts["contentItemID"] = item_id
            opts["nowPlayingContentItemID"] = item_id
        msg = mrp_messages.command(cmd_id, **opts)
        if player_path is not None and player_path.ByteSize() > 0:
            mrp_protobuf.extract_inner(msg).playerPath.CopyFrom(player_path)
        resp = await psm.protocol.send_and_receive(msg)
        inner = mrp_protobuf.extract_inner(resp)
        if inner.sendError != mrp_protobuf.SendError.NoError:
            raise DaemonError(
                "COMMAND_FAILED",
                f"Language command failed ({mrp_protobuf.SendError.Enum.Name(inner.sendError)})",
            )
        if getattr(inner, "handlerReturnStatus", 0) != mrp_protobuf.HandlerReturnStatus.Success:
            status_name = mrp_protobuf.HandlerReturnStatus.Enum.Name(inner.handlerReturnStatus)
            raise DaemonError("COMMAND_FAILED", f"Odtwarzacz odrzucił zmianę ({status_name})")

    async def set_subtitles(
        self,
        identifier: str | None = None,
        disable: bool = False,
        caption_mode: int | None = None,
        timeout: float = DEFAULT_TIMEOUT_SEC,
    ) -> dict[str, Any]:
        if caption_mode is not None and caption_mode not in (1, 2, 3):
            raise ValidationError("caption_mode must be 1, 2, or 3")

        async def _run(atv: interface.AppleTV) -> dict[str, Any]:
            api = self._companion_api(atv)
            if caption_mode is not None:
                if api is None:
                    raise DaemonError("NOT_SUPPORTED", "Companion audio/caption API unavailable")
                await api.mediacontrol_command(MediaControlCommand.SetCaptionSettings, {"_mcs": caption_mode})
                return {"source": "companion", "caption_mode": caption_mode, "label": f"Tryb CC {caption_mode}"}

            mrp_avail, player_path, item_id, _, sub_pairs = await self._fetch_mrp_languages(atv)
            if mrp_avail and sub_pairs:
                if disable:
                    active_opt = next((opt for e, opt in sub_pairs if e["selected"]), sub_pairs[0][1])
                    await self._send_mrp_language_cmd(
                        atv,
                        mrp_protobuf.CommandInfo_pb2.DisableLanguageOption,
                        active_opt,
                        player_path=player_path,
                        item_id=item_id,
                    )
                    return {"source": "mrp", "selected": None, "label": "Napisy wyłączone"}

                if identifier:
                    chosen = next(((e, opt) for e, opt in sub_pairs if e["identifier"] == identifier), None)
                    if chosen is None:
                        raise ValidationError(f"Unknown subtitle identifier: {identifier}")
                    await self._send_mrp_language_cmd(
                        atv,
                        mrp_protobuf.CommandInfo_pb2.EnableLanguageOption,
                        chosen[1],
                        player_path=player_path,
                        item_id=item_id,
                    )
                    return {"source": "mrp", "selected": chosen[0]["identifier"], "label": chosen[0]["label"]}

                # Cycle Off -> track[0] -> track[1] -> ... -> Off
                cur_idx = next((idx for idx, (e, _) in enumerate(sub_pairs) if e["selected"]), None)
                if cur_idx is None:
                    entry, opt = sub_pairs[0]
                    await self._send_mrp_language_cmd(
                        atv,
                        mrp_protobuf.CommandInfo_pb2.EnableLanguageOption,
                        opt,
                        player_path=player_path,
                        item_id=item_id,
                    )
                    return {"source": "mrp", "selected": entry["identifier"], "label": entry["label"]}
                if cur_idx + 1 < len(sub_pairs):
                    entry, opt = sub_pairs[cur_idx + 1]
                    await self._send_mrp_language_cmd(
                        atv,
                        mrp_protobuf.CommandInfo_pb2.EnableLanguageOption,
                        opt,
                        player_path=player_path,
                        item_id=item_id,
                    )
                    return {"source": "mrp", "selected": entry["identifier"], "label": entry["label"]}
                _, opt = sub_pairs[cur_idx]
                await self._send_mrp_language_cmd(
                    atv,
                    mrp_protobuf.CommandInfo_pb2.DisableLanguageOption,
                    opt,
                    player_path=player_path,
                    item_id=item_id,
                )
                return {"source": "mrp", "selected": None, "label": "Napisy wyłączone"}

            if api is None:
                raise DaemonError("NOT_SUPPORTED", "Urządzenie nie obsługuje przełączania napisów")
            current = await self._fetch_caption_mode(atv)
            # Cycle 1 -> 2 -> 3 -> 1 cleanly across all tvOS caption settings
            next_mode = {1: 2, 2: 3, 3: 1}.get(current or 1, 2)
            await api.mediacontrol_command(MediaControlCommand.SetCaptionSettings, {"_mcs": next_mode})
            return {"source": "companion", "caption_mode": next_mode, "label": f"Napisy (tryb {next_mode}/3)"}

        return await self._run_on_atv(_run, timeout=timeout)

    async def set_audio_language(
        self,
        identifier: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SEC,
    ) -> dict[str, Any]:
        dev_id = self.store.selected_device_id
        airplay_paired = bool(dev_id and self.store.get_credentials(dev_id).get("airplay"))

        async def _run(atv: interface.AppleTV) -> dict[str, Any]:
            mrp_avail, player_path, item_id, audio_pairs, _ = await self._fetch_mrp_languages(atv)
            if not mrp_avail:
                if not airplay_paired:
                    raise DaemonError(
                        "AIRPLAY_PAIRING_REQUIRED",
                        "Sparuj AirPlay, aby przełączać język audio z poziomu pilota.",
                    )
                raise DaemonError("NOT_SUPPORTED", "Kanał MRP nie jest aktywny dla tego odtwarzacza.")

            if not audio_pairs:
                raise DaemonError(
                    "NO_AUDIO_TRACKS",
                    "Aktywny ekran nie udostępnia listy ścieżek audio (w filmie użyj Strzałka ↓).",
                )

            if identifier:
                chosen = next(((e, opt) for e, opt in audio_pairs if e["identifier"] == identifier), None)
                if chosen is None:
                    raise ValidationError(f"Unknown audio identifier: {identifier}")
                await self._send_mrp_language_cmd(
                    atv,
                    mrp_protobuf.CommandInfo_pb2.EnableLanguageOption,
                    chosen[1],
                    player_path=player_path,
                    item_id=item_id,
                )
                return {"source": "mrp", "selected": chosen[0]["identifier"], "label": chosen[0]["label"]}

            cur_idx = next((idx for idx, (e, _) in enumerate(audio_pairs) if e["selected"]), -1)
            next_idx = (cur_idx + 1) % len(audio_pairs)
            entry, opt = audio_pairs[next_idx]
            await self._send_mrp_language_cmd(
                atv,
                mrp_protobuf.CommandInfo_pb2.EnableLanguageOption,
                opt,
                player_path=player_path,
                item_id=item_id,
            )
            return {"source": "mrp", "selected": entry["identifier"], "label": entry["label"]}

        return await self._run_on_atv(_run, timeout=timeout)

    async def handle_request(self, req: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(req, dict):
            return {"ok": False, "error": {"code": "INVALID_REQUEST", "message": "Request must be a JSON object"}}

        action = req.get("action")
        timeout = clamp_timeout(req.get("timeout"))
        lock_wait = (
            min(timeout, 2.0)
            if action in ("command", "status", "type_text", "launch", "media_options", "set_subtitles", "set_audio_language")
            else timeout
        )
        loop = asyncio.get_running_loop()
        started_at = loop.time()

        try:
            try:
                await asyncio.wait_for(self._op_lock.acquire(), timeout=lock_wait)
            except asyncio.TimeoutError:
                LOG.warning("busy dropping queued action=%s after %.2fs wait", action, lock_wait)
                return {
                    "ok": False,
                    "error": {"code": "BUSY", "message": "Daemon busy; stale request dropped"},
                }

            try:
                elapsed = loop.time() - started_at
                exec_timeout = max(1.0, timeout - elapsed)
                if action == "ping":
                    return {"ok": True, "data": {"pong": True, "pid": os.getpid()}}
                if action == "scan":
                    data = await self.scan(include_all=bool(req.get("include_all", False)), timeout=exec_timeout)
                    return {"ok": True, "data": {"devices": data}}
                if action == "devices":
                    return {"ok": True, "data": {"devices": self.store.list_devices(), "selected_device_id": self.store.selected_device_id}}
                if action == "select_device":
                    data = await self.select_device(str(req.get("target") or ""), timeout=exec_timeout)
                    return {"ok": True, "data": data}
                if action == "pair_start":
                    data = await self.pair_start(
                        device_id=req.get("device_id"),
                        protocol=req.get("protocol", "companion"),
                        timeout=exec_timeout,
                    )
                    return {"ok": True, "data": data}
                if action == "pair_submit":
                    data = await self.pair_submit(req.get("pin", ""), timeout=exec_timeout)
                    return {"ok": True, "data": data}
                if action == "pair_cancel":
                    data = await self.pair_cancel()
                    return {"ok": True, "data": data}
                if action == "status":
                    data = await self.status(timeout=exec_timeout)
                    return {"ok": True, "data": data}
                if action == "command":
                    data = await self.execute_command(req.get("command", ""), timeout=exec_timeout)
                    return {"ok": True, "data": data}
                if action == "apps":
                    data = await self.list_apps(timeout=exec_timeout)
                    return {"ok": True, "data": {"apps": data}}
                if action == "launch":
                    data = await self.launch_app(req.get("target", ""), timeout=exec_timeout)
                    return {"ok": True, "data": data}
                if action == "type_text":
                    data = await self.type_text(req.get("text", ""), append=bool(req.get("append", False)), timeout=exec_timeout)
                    return {"ok": True, "data": data}
                if action == "media_options":
                    data = await self.get_media_options(timeout=exec_timeout)
                    return {"ok": True, "data": data}
                if action == "set_subtitles":
                    raw_mode = req.get("caption_mode")
                    cap_mode = int(raw_mode) if raw_mode is not None else None
                    data = await self.set_subtitles(
                        identifier=req.get("identifier"),
                        disable=bool(req.get("disable", False)),
                        caption_mode=cap_mode,
                        timeout=exec_timeout,
                    )
                    return {"ok": True, "data": data}
                if action == "set_audio_language":
                    data = await self.set_audio_language(
                        identifier=req.get("identifier"),
                        timeout=exec_timeout,
                    )
                    return {"ok": True, "data": data}
                return {"ok": False, "error": {"code": "UNKNOWN_ACTION", "message": f"Unknown action: {action}"}}
            finally:
                self._op_lock.release()
        except ValidationError as exc:
            LOG.warning("validation error for action=%s: %s", action, exc)
            return {"ok": False, "error": {"code": "INVALID_INPUT", "message": str(exc)}}
        except DaemonError as exc:
            LOG.warning("daemon error for action=%s [%s]: %s", action, exc.code, exc.message)
            return {"ok": False, "error": {"code": exc.code, "message": exc.message}}
        except Exception as exc:
            LOG.exception("Unhandled error for action=%s", action)
            return {"ok": False, "error": {"code": "INTERNAL_ERROR", "message": str(exc)}}


async def handle_client(daemon: BeskarTvDaemon, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=15.0)
        except ValueError:
            resp = {"ok": False, "error": {"code": "PAYLOAD_TOO_LARGE", "message": "Request exceeds 64 KiB limit"}}
            writer.write((json.dumps(resp) + "\n").encode("utf-8"))
            await writer.drain()
            return
        if not raw:
            return
        if len(raw) > MAX_REQUEST_BYTES:
            resp = {"ok": False, "error": {"code": "PAYLOAD_TOO_LARGE", "message": "Request exceeds 64 KiB limit"}}
        else:
            try:
                req = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                resp = {"ok": False, "error": {"code": "INVALID_JSON", "message": f"Invalid JSON: {exc}"}}
            else:
                resp = await daemon.handle_request(req)
        writer.write((json.dumps(resp) + "\n").encode("utf-8"))
        await writer.drain()
    except (asyncio.TimeoutError, BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def serve() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    store = CredentialStore()
    lock = InstanceLock(store.lock_path)
    lock.acquire()

    sock_path = store.socket_path
    if sock_path.exists():
        sock_path.unlink()

    daemon = BeskarTvDaemon(store=store)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    old_umask = os.umask(0o077)
    try:
        server = await asyncio.start_unix_server(
            lambda r, w: handle_client(daemon, r, w),
            path=str(sock_path),
            limit=MAX_REQUEST_BYTES,
        )
        os.chmod(sock_path, 0o600)
    finally:
        os.umask(old_umask)

    LOG.info("beskar-tv-daemon listening on %s", sock_path)
    try:
        await stop_event.wait()
    finally:
        server.close()
        await server.wait_closed()
        await daemon.close()
        if sock_path.exists():
            sock_path.unlink()
        lock.release()
        LOG.info("beskar-tv-daemon stopped cleanly")


def main() -> int:
    try:
        asyncio.run(serve())
        return 0
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
