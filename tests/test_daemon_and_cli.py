"""Unit and adversarial tests for Beskar TV Remote daemon and CLI."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cli import beskar_tv
from daemon.protocol import (
    MAX_REQUEST_BYTES,
    MAX_TEXT_LEN,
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
from daemon.server import BeskarTvDaemon, handle_client
from daemon.store import CredentialStore, InstanceLock


def test_clamp_timeout_bounds():
    assert clamp_timeout(None) == 6.0
    assert clamp_timeout(-5) == 1.0
    assert clamp_timeout(0) == 1.0
    assert clamp_timeout(120) == 15.0
    assert clamp_timeout(float("nan")) == 6.0
    assert clamp_timeout(4.5) == 4.5
    with pytest.raises(ValidationError):
        clamp_timeout("fast")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_id",
    [
        "",
        "a",
        "../etc/passwd",
        "foo/bar",
        "foo\\bar",
        "device with spaces",
        "id\x00null",
        "x" * 129,
        123,
    ],
)
def test_validate_device_id_rejects_adversarial(bad_id):
    with pytest.raises(ValidationError):
        validate_device_id(bad_id)


def test_validate_device_id_accepts_valid():
    assert validate_device_id("AA:BB:CC:DD:EE:FF") == "AA:BB:CC:DD:EE:FF"
    assert validate_device_id("90FB7654-E0E4-4850-A5BB-78D17F1C4D38") == "90FB7654-E0E4-4850-A5BB-78D17F1C4D38"


@pytest.mark.parametrize(
    "bad_text",
    [
        "",
        "a" * (MAX_TEXT_LEN + 1),
        "hello\x00world",
        "line1\nline2",
        "escape\x1b[31m",
        "del\x7fchar",
        None,
    ],
)
def test_validate_text_rejects_adversarial(bad_text):
    with pytest.raises(ValidationError):
        validate_text(bad_text)


def test_validate_text_accepts_polish_utf8():
    txt = "Zażółć gęślą jaźń — Severance S02"
    assert validate_text(txt) == txt
    assert len(validate_text("x" * MAX_TEXT_LEN)) == MAX_TEXT_LEN


@pytest.mark.parametrize("bad_pin", ["", "123", "12345", "abcd", "12 3", "12-4", 1234])
def test_validate_pin_rejects_invalid(bad_pin):
    with pytest.raises(ValidationError):
        validate_pin(bad_pin)


def test_validate_pin_accepts_four_digits():
    assert validate_pin(" 0429 ") == "0429"


@pytest.mark.parametrize("bad_cmd", ["", "rm -rf /", "__import__", "reboot", "play;ls", None])
def test_validate_command_rejects_unknown(bad_cmd):
    with pytest.raises(ValidationError):
        validate_command(bad_cmd)


def test_validate_command_and_protocol():
    assert validate_command(" PLAY_PAUSE ") == "play_pause"
    assert validate_protocol(" Companion ") == "companion"
    assert validate_protocol("airplay") == "airplay"
    with pytest.raises(ValidationError):
        validate_protocol("dmap")


@pytest.mark.parametrize("bad_app", ["", "../swiftfin", "bad\napp", "a" * 129, 42])
def test_validate_app_target_rejects_adversarial(bad_app):
    with pytest.raises(ValidationError):
        validate_app_target(bad_app)


def test_is_apple_tv_device_filters_mac_and_homepod():
    assert is_apple_tv_device("Mac14,2", "MacOS", False) is False
    assert is_apple_tv_device("HomePod (gen 2)", "Unknown", False) is False
    assert is_apple_tv_device("AppleTV18,1", "Unknown", True) is True
    assert is_apple_tv_device("Unknown", "TvOS", False) is True


def test_state_machine_matches_lean_invariants():
    tracker = SessionTracker()
    assert tracker.state == SessionState.DISCONNECTED
    assert action_allowed(tracker.state, RemoteAction.COMMAND) is False
    assert action_allowed(tracker.state, RemoteAction.LAUNCH) is False
    assert action_allowed(tracker.state, RemoteAction.TYPE_TEXT) is False

    tracker.begin_scan()
    assert tracker.state == SessionState.SCANNING
    tracker.device_selected(has_credentials=False)
    assert tracker.state == SessionState.PAIRING_PIN_REQUIRED
    assert action_allowed(tracker.state, RemoteAction.PAIR_SUBMIT) is True
    assert action_allowed(tracker.state, RemoteAction.COMMAND) is False

    tracker.pin_submitted(accepted=False)
    assert tracker.state == SessionState.PAIRING_PIN_REQUIRED
    tracker.pin_submitted(accepted=True)
    assert tracker.state == SessionState.READY
    assert action_allowed(tracker.state, RemoteAction.COMMAND) is True


def test_store_permissions_and_flock(tmp_path: Path):
    cfg_dir = tmp_path / "cfg"
    store = CredentialStore(config_dir=cfg_dir)
    store.upsert_device("ATV-1", "Living Room", "AppleTV18,1", "127.0.0.1")
    store.save_credential("ATV-1", "companion", "secret-token")

    dir_mode = stat.S_IMODE(cfg_dir.stat().st_mode)
    file_mode = stat.S_IMODE(store.creds_path.stat().st_mode)
    assert dir_mode == 0o700
    assert file_mode == 0o600

    lock1 = InstanceLock(store.lock_path)
    lock2 = InstanceLock(store.lock_path)
    lock1.acquire()
    try:
        with pytest.raises(RuntimeError, match="already running"):
            lock2.acquire()
    finally:
        lock1.release()


def test_daemon_rpc_end_to_end_mocked(tmp_path: Path):
    async def _run():
        store = CredentialStore(config_dir=tmp_path / "cfg")
        daemon = BeskarTvDaemon(store=store)

        fake_svc_comp = SimpleNamespace(
            protocol=SimpleNamespace(name="Companion"),
            port=49153,
            pairing=SimpleNamespace(name="Mandatory"),
        )
        fake_cfg = MagicMock()
        fake_cfg.identifier = "ATV-TEST-1"
        fake_cfg.name = "Living Room TV"
        fake_cfg.address = "127.0.0.1"
        fake_cfg.device_info = SimpleNamespace(
            model_str="AppleTV18,1",
            operating_system=SimpleNamespace(name="TvOS"),
            version="27.2.1",
        )
        fake_cfg.services = [fake_svc_comp]
        fake_cfg.get_service.return_value = fake_svc_comp

        fake_pair_handler = MagicMock()
        fake_pair_handler.device_provides_pin = True
        fake_pair_handler.has_paired = True
        fake_pair_handler.service = SimpleNamespace(credentials="COMPANION_CRED_XYZ")
        fake_pair_handler.begin = AsyncMock()
        fake_pair_handler.finish = AsyncMock()
        fake_pair_handler.close = AsyncMock()

        fake_atv = MagicMock()
        fake_atv.remote_control.play_pause = AsyncMock()
        fake_atv.keyboard.text_set = AsyncMock()
        fake_atv.apps.app_list = AsyncMock(
            return_value=[SimpleNamespace(name="Swiftfin", identifier="org.jellyfin.swiftfin")]
        )
        fake_atv.apps.launch_app = AsyncMock()
        fake_atv.power.power_state = SimpleNamespace(name="On")
        fake_atv.metadata.app = SimpleNamespace(name="Swiftfin", identifier="org.jellyfin.swiftfin")
        fake_atv.metadata.playing = AsyncMock(
            return_value=SimpleNamespace(
                title="Test Episode",
                artist=None,
                series_name="Test Show",
                season_number=1,
                episode_number=2,
                device_state=SimpleNamespace(name="Playing"),
                media_type=SimpleNamespace(name="Video"),
                position=12,
                total_time=120,
            )
        )
        fake_atv.close = MagicMock()

        with (
            patch("daemon.server.pyatv.scan", AsyncMock(return_value=[fake_cfg])),
            patch("daemon.server.pyatv.pair", AsyncMock(return_value=fake_pair_handler)),
            patch("daemon.server.pyatv.connect", AsyncMock(return_value=fake_atv)),
        ):
            scan_res = await daemon.handle_request({"action": "scan"})
            assert scan_res["ok"] is True
            assert len(scan_res["data"]["devices"]) == 1

            # Command before pairing must fail with PAIRING_REQUIRED
            unpaired_cmd = await daemon.handle_request({"action": "command", "command": "play_pause"})
            assert unpaired_cmd["ok"] is False
            assert unpaired_cmd["error"]["code"] == "PAIRING_REQUIRED"

            # Pair start + submit
            ps = await daemon.handle_request({"action": "pair_start", "protocol": "companion"})
            assert ps["ok"] is True
            assert ps["data"]["device_provides_pin"] is True

            pf = await daemon.handle_request({"action": "pair_submit", "pin": "1234"})
            assert pf["ok"] is True
            assert pf["data"]["paired"] is True

            # Command, launch alias, type text, status
            cmd_res = await daemon.handle_request({"action": "command", "command": "play_pause"})
            assert cmd_res == {"ok": True, "data": {"executed": "play_pause"}}
            fake_atv.remote_control.play_pause.assert_awaited_once()

            launch_res = await daemon.handle_request({"action": "launch", "target": "swiftfin"})
            assert launch_res == {"ok": True, "data": {"launched": "org.jellyfin.swiftfin", "name": "Swiftfin"}}

            type_res = await daemon.handle_request({"action": "type_text", "text": "Andor"})
            assert type_res == {"ok": True, "data": {"sent_chars": 5, "mode": "set"}}

            bad_type = await daemon.handle_request({"action": "type_text", "text": "bad\nline"})
            assert bad_type["ok"] is False
            assert bad_type["error"]["code"] == "INVALID_INPUT"

            status_res = await daemon.handle_request({"action": "status"})
            assert status_res["ok"] is True
            assert status_res["data"]["playing"]["title"] == "Test Episode"

        await daemon.close()

    asyncio.run(_run())


def test_socket_client_rejects_oversized_and_bad_json(tmp_path: Path):
    import tempfile

    async def _run():
        store = CredentialStore(config_dir=tmp_path / "cfg")
        daemon = BeskarTvDaemon(store=store)
        with tempfile.TemporaryDirectory(prefix="btv_", dir="/tmp") as sdir:
            sock_path = Path(sdir) / "t.sock"
            server = await asyncio.start_unix_server(
                lambda r, w: handle_client(daemon, r, w),
                path=str(sock_path),
                limit=MAX_REQUEST_BYTES,
            )
            try:
                reader, writer = await asyncio.open_unix_connection(str(sock_path))
                writer.write(b"{not-json\n")
                await writer.drain()
                line = await reader.readline()
                resp = json.loads(line.decode("utf-8"))
                assert resp["ok"] is False
                assert resp["error"]["code"] == "INVALID_JSON"
                writer.close()
                await writer.wait_closed()

                reader2, writer2 = await asyncio.open_unix_connection(str(sock_path))
                writer2.write(b"x" * (MAX_REQUEST_BYTES + 10) + b"\n")
                await writer2.drain()
                line2 = await reader2.readline()
                resp2 = json.loads(line2.decode("utf-8"))
                assert resp2["ok"] is False
                assert resp2["error"]["code"] == "PAYLOAD_TOO_LARGE"
                writer2.close()
                await writer2.wait_closed()
            finally:
                server.close()
                await server.wait_closed()
                await daemon.close()

    asyncio.run(_run())


def test_pyatv_srp_auth_handler_step1_compatibility():
    """Guard against srptools >=2.0 breaking positional SRPClientSession args in pyatv."""
    from pyatv.auth.hap_srp import SRPAuthHandler

    srp = SRPAuthHandler()
    srp.initialize()
    srp.step1("0429")


def test_cli_exit_codes_and_json_output(capsys):
    assert beskar_tv._exit_code_for_error("INVALID_INPUT") == 2
    assert beskar_tv._exit_code_for_error("PAIRING_REQUIRED") == 3
    assert beskar_tv._exit_code_for_error("TIMEOUT") == 4

    with patch("cli.beskar_tv.rpc", return_value={"ok": True, "data": {"executed": "home"}}):
        rc = beskar_tv.main(["cmd", "home"])
        assert rc == 0
    captured = capsys.readouterr()
    assert "OK: home" in captured.out


def test_volume_commands_route_to_remote_control_without_audio_hang(tmp_path: Path):
    """volume_up / volume_down must use HID remote_control (no 5s CompanionAudio wait)."""

    async def _run():
        store = CredentialStore(config_dir=tmp_path / "cfg")
        store.upsert_device("ATV-VOL", "Living Room TV", "AppleTV18,1", "127.0.0.1")
        store.save_credential("ATV-VOL", "companion", "COMP_CRED")
        store.set_selected_device("ATV-VOL")

        daemon = BeskarTvDaemon(store=store)
        fake_cfg = MagicMock()
        fake_cfg.identifier = "ATV-VOL"
        fake_cfg.name = "Living Room TV"
        daemon._configs["ATV-VOL"] = fake_cfg

        fake_atv = MagicMock()
        fake_atv.remote_control.volume_up = AsyncMock()
        fake_atv.remote_control.volume_down = AsyncMock()
        fake_atv.audio.volume_up = AsyncMock(side_effect=AssertionError("must not call audio.volume_up"))
        fake_atv.audio.volume_down = AsyncMock(side_effect=AssertionError("must not call audio.volume_down"))
        fake_atv.close = MagicMock()

        with patch("daemon.server.pyatv.connect", AsyncMock(return_value=fake_atv)):
            up_res = await daemon.handle_request({"action": "command", "command": "volume_up"})
            down_res = await daemon.handle_request({"action": "command", "command": "volume_down"})

        assert up_res == {"ok": True, "data": {"executed": "volume_up"}}
        assert down_res == {"ok": True, "data": {"executed": "volume_down"}}
        fake_atv.remote_control.volume_up.assert_awaited_once()
        fake_atv.remote_control.volume_down.assert_awaited_once()
        await daemon.close()

    asyncio.run(_run())


def test_stale_queued_command_drops_with_busy_when_lock_held(tmp_path: Path):
    """Requests queued past timeout budget must return BUSY and never execute later."""

    async def _run():
        store = CredentialStore(config_dir=tmp_path / "cfg")
        daemon = BeskarTvDaemon(store=store)
        daemon.execute_command = AsyncMock(return_value={"executed": "volume_up"})  # type: ignore[method-assign]

        await daemon._op_lock.acquire()
        try:
            resp = await daemon.handle_request({"action": "command", "command": "volume_up", "timeout": 1.0})
        finally:
            daemon._op_lock.release()

        assert resp["ok"] is False
        assert resp["error"]["code"] == "BUSY"
        daemon.execute_command.assert_not_called()
        await daemon.close()

    asyncio.run(_run())


def test_companion_caption_toggle_and_mrp_language_tracks(tmp_path: Path):
    """Subtitles cycle Companion CC when MRP absent; MRP switches audio & subtitle tracks when present."""
    from pyatv.protocols.mrp import protobuf as mrp_protobuf

    async def _run():
        store = CredentialStore(config_dir=tmp_path / "cfg")
        store.upsert_device("ATV-SUB", "Living Room TV", "AppleTV18,1", "127.0.0.1")
        store.save_credential("ATV-SUB", "companion", "COMP_CRED")
        store.set_selected_device("ATV-SUB")

        daemon = BeskarTvDaemon(store=store)
        fake_cfg = MagicMock()
        fake_cfg.identifier = "ATV-SUB"
        fake_cfg.name = "Living Room TV"
        daemon._configs["ATV-SUB"] = fake_cfg

        fake_api = MagicMock()
        fake_api.mediacontrol_command = AsyncMock(
            side_effect=[
                {"_c": {"_mcs": 3}},  # media_options GetCaptionSettings
                {"_c": {"_mcs": 3}},  # set_subtitles GetCaptionSettings
                {"_c": {}},           # set_subtitles SetCaptionSettings(1)
            ]
        )
        fake_rc_inst = SimpleNamespace(api=fake_api)
        fake_atv = MagicMock()
        fake_atv.remote_control.instances = [fake_rc_inst]
        fake_atv.remote_control.main_instance = fake_rc_inst
        fake_atv.metadata.instances = []
        fake_atv.metadata.main_instance = SimpleNamespace()
        fake_atv.close = MagicMock()

        with patch("daemon.server.pyatv.connect", AsyncMock(return_value=fake_atv)):
            opts = await daemon.handle_request({"action": "media_options"})
            assert opts["ok"] is True
            assert opts["data"]["caption_mode"] == 3
            assert opts["data"]["mrp_available"] is False

            sub_cycle = await daemon.handle_request({"action": "set_subtitles"})
            assert sub_cycle["ok"] is True
            assert sub_cycle["data"]["source"] == "companion"
            assert sub_cycle["data"]["caption_mode"] == 1

            # Audio without AirPlay pairing returns AIRPLAY_PAIRING_REQUIRED
            no_airplay = await daemon.handle_request({"action": "set_audio_language"})
            assert no_airplay["ok"] is False
            assert no_airplay["error"]["code"] == "AIRPLAY_PAIRING_REQUIRED"

        # Now attach mocked MRP protocol with audio & subtitle tracks
        audio_en = mrp_protobuf.LanguageOption(type=0, languageTag="en", displayName="English", identifier="aud-en")
        audio_pl = mrp_protobuf.LanguageOption(type=0, languageTag="pl", displayName="Polski", identifier="aud-pl")
        sub_pl = mrp_protobuf.LanguageOption(type=1, languageTag="pl", displayName="Polski", identifier="sub-pl")

        pq_resp = mrp_protobuf.ProtocolMessage()
        pq_resp.type = mrp_protobuf.SET_STATE_MESSAGE
        ss = mrp_protobuf.extract_inner(pq_resp)
        item = ss.playbackQueue.contentItems.add()
        item.identifier = "item-1"
        item.currentLanguageOptions.append(audio_en)
        g_aud = item.availableLanguageOptions.add()
        g_aud.allowEmptySelection = False
        g_aud.languageOptions.extend([audio_en, audio_pl])
        g_sub = item.availableLanguageOptions.add()
        g_sub.allowEmptySelection = True
        g_sub.languageOptions.extend([sub_pl])

        cmd_ok = mrp_protobuf.ProtocolMessage()
        cmd_ok.type = mrp_protobuf.SEND_COMMAND_RESULT_MESSAGE
        res_inner = mrp_protobuf.extract_inner(cmd_ok)
        res_inner.sendError = mrp_protobuf.SendError.NoError
        res_inner.handlerReturnStatus = mrp_protobuf.HandlerReturnStatus.Success

        mock_mrp_proto = MagicMock()
        mock_mrp_proto.send_and_receive = AsyncMock(side_effect=[pq_resp, cmd_ok, pq_resp, cmd_ok, pq_resp])
        fake_psm = SimpleNamespace(protocol=mock_mrp_proto, playing=SimpleNamespace(location=0))
        fake_atv.metadata.instances = [SimpleNamespace(psm=fake_psm)]
        store.save_credential("ATV-SUB", "airplay", "AIRPLAY_CRED")

        with patch("daemon.server.pyatv.connect", AsyncMock(return_value=fake_atv)):
            aud_res = await daemon.handle_request({"action": "set_audio_language"})
            assert aud_res == {"ok": True, "data": {"source": "mrp", "selected": "aud-pl", "label": "Polski"}}
            sent_cmd_msg = mrp_protobuf.extract_inner(mock_mrp_proto.send_and_receive.call_args_list[1].args[0])
            assert sent_cmd_msg.options.contentItemID == "item-1"
            assert sent_cmd_msg.options.languageOption.startswith(b"bplist00")
            sub_res = await daemon.handle_request({"action": "set_subtitles"})
            assert sub_res == {"ok": True, "data": {"source": "mrp", "selected": "sub-pl", "label": "Polski"}}
            opts2 = await daemon.handle_request({"action": "media_options"})
            assert opts2["ok"] is True
            assert len(opts2["data"]["audio"]) == 2
            assert opts2["data"]["subtitles"][0]["identifier"] == "sub-pl"

        # If tvOS returns handlerReturnStatus=CommandFailed, daemon must report failure loudly.
        cmd_fail = mrp_protobuf.ProtocolMessage()
        cmd_fail.type = mrp_protobuf.SEND_COMMAND_RESULT_MESSAGE
        fail_inner = mrp_protobuf.extract_inner(cmd_fail)
        fail_inner.sendError = mrp_protobuf.SendError.NoError
        fail_inner.handlerReturnStatus = mrp_protobuf.HandlerReturnStatus.CommandFailed
        mock_mrp_proto.send_and_receive = AsyncMock(side_effect=[pq_resp, cmd_fail])
        with patch("daemon.server.pyatv.connect", AsyncMock(return_value=fake_atv)):
            fail_res = await daemon.handle_request({"action": "set_audio_language"})
            assert fail_res["ok"] is False
            assert fail_res["error"]["code"] == "COMMAND_FAILED"

        await daemon.close()

    asyncio.run(_run())
