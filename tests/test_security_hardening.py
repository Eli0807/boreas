"""Security regressions without root privileges or Unix socket bind permissions."""

import errno
import io
import json
import os
from pathlib import Path
import re
import shlex
import socketserver
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from boreas import aura, client, config, daemon, fans, gpu, hw

REPO = Path(__file__).resolve().parents[1]


class ScriptedSocket:
    """Socket reads advance a fake clock, honoring the last per-recv timeout."""

    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.now = 0
        self.timeout = None
        self.written = bytearray()

    def settimeout(self, timeout):
        self.timeout = timeout

    def recv(self, size):
        if not self.chunks:
            return b""
        delay, data = self.chunks.pop(0)
        if self.timeout is not None and delay > self.timeout:
            self.now += self.timeout
            raise TimeoutError()
        self.now += delay
        if len(data) > size:
            self.chunks.insert(0, (0, data[size:]))
        return data[:size]

    def sendall(self, data):
        self.written.extend(data)

    def makefile(self, *args):
        sock = self

        class Reader:
            def readline(self, limit):
                line = bytearray()
                while len(line) < limit:
                    data = sock.recv(1)
                    if not data:
                        break
                    line.extend(data)
                    if data == b"\n":
                        break
                return bytes(line)

            def close(self):
                pass

        return Reader()


class SocketLimitTests(unittest.TestCase):
    def handle(self, chunks):
        sock = ScriptedSocket(chunks)
        server = Mock()
        server.daemon_obj.handle.return_value = {}
        with patch.object(daemon.time, "monotonic", side_effect=lambda: sock.now):
            daemon.Handler(sock, None, server)
        return sock, server.daemon_obj.handle

    def server(self):
        server = daemon.Server("unused", daemon.Handler, bind_and_activate=False)
        self.addCleanup(server.server_close)
        server.finish_request = Mock()
        server.shutdown_request = Mock()
        server.handle_error = Mock()
        return server

    def test_configured_resource_limits(self):
        self.assertEqual(daemon.MAX_REQUEST, 64 * 1024)
        self.assertEqual(daemon.MAX_CLIENTS, 16)
        self.assertEqual(daemon.REQUEST_TIMEOUT, 10)
        self.assertEqual(daemon.Handler.timeout, 30)

    def test_dripping_request_has_a_total_deadline(self):
        # The first byte may arrive near the idle limit. Every later recv is quick,
        # but the complete line still takes more than ten seconds.
        sock, handle = self.handle([(29, b'{'), (2, b'"cmd":'), (2, b'"status"'),
                                    (2, b' '), (2, b' '), (2, b' '), (2, b'}\n')])
        handle.assert_not_called()
        self.assertEqual(sock.written, b"")
        self.assertLessEqual(sock.now, 39)

    def test_idle_budget_and_deadline_restart_for_each_request(self):
        sock, handle = self.handle([(29, b'{"cmd":'), (9, b'"status"}\n'),
                                    (29, b'{"cmd":'), (9, b'"status"}\n')])
        self.assertEqual(handle.call_count, 2)
        self.assertEqual(sock.written.count(b'"ok": true'), 2)

    def test_pipelined_lines_are_preserved(self):
        line = b'{"cmd":"status","padding":"' + b'x' * 40000 + b'"}\n'
        sock, handle = self.handle([(0, line * 2)])
        self.assertEqual(handle.call_count, 2)
        self.assertEqual(sock.written.count(b'"ok": true'), 2)

    def test_request_size_boundary(self):
        prefix, suffix = b'{"cmd":"status","padding":"', b'"}\n'
        line = prefix + b'x' * (65536 - len(prefix) - len(suffix)) + suffix
        sock, handle = self.handle([(0, line)])
        handle.assert_called_once()
        self.assertTrue(json.loads(sock.written)["ok"])
        sock, handle = self.handle([(0, line[:-1] + b' \n')])
        handle.assert_not_called()
        self.assertEqual(json.loads(sock.written), {"ok": False, "error": "Request too large"})

    def test_connection_limit_rejects_immediately_and_releases_after_errors(self):
        with patch.object(daemon, "MAX_CLIENTS", 2, create=True):
            server = self.server()
        requests = [Mock() for _ in range(5)]
        with patch.object(daemon.threading.Thread, "start") as start:
            for request in requests[:3]:
                server.process_request(request, None)
            self.assertEqual(start.call_count, 2)
            server.shutdown_request.assert_called_once_with(requests[2])
            requests[2].sendall.assert_called_once_with(daemon.TOO_MANY_CLIENTS)
            server.process_request_thread(requests[0], None)
            server.process_request(requests[3], None)
            self.assertEqual(start.call_count, 3)
            server.finish_request.side_effect = RuntimeError("handler failed")
            server.process_request_thread(requests[1], None)
            server.process_request(requests[4], None)
            self.assertEqual(start.call_count, 4)
            server.handle_error.assert_called_once_with(requests[1], None)

    def test_thread_start_failure_releases_slot(self):
        with patch.object(daemon, "MAX_CLIENTS", 1, create=True):
            server = self.server()
        with patch.object(daemon.threading.Thread, "start", side_effect=RuntimeError("no thread")):
            with self.assertRaises(RuntimeError):
                server.process_request(Mock(), None)
        with patch.object(daemon.threading.Thread, "start") as start:
            server.process_request(Mock(), None)
            start.assert_called_once()

    def test_descriptor_exhaustion_backs_off_and_rate_limits_logs(self):
        for code in (errno.EMFILE, errno.ENFILE):
            with self.subTest(errno=code):
                server = self.server()
                with patch.object(socketserver.UnixStreamServer, "get_request", side_effect=OSError(code, "fds")), \
                        patch.object(daemon.time, "monotonic", side_effect=[0, 0.1, 5]), \
                        patch.object(daemon.time, "sleep") as sleep, patch.object(daemon, "log") as log:
                    for _ in range(3):
                        with self.assertRaises(OSError):
                            server.get_request()
                    self.assertEqual(sleep.call_args_list, [unittest.mock.call(0.1)] * 3)
                    self.assertEqual(log.call_count, 2)

    def test_other_accept_errors_have_no_backoff(self):
        server = self.server()
        with patch.object(socketserver.UnixStreamServer, "get_request", side_effect=OSError(errno.EAGAIN, "retry")), \
                patch.object(daemon.time, "sleep") as sleep, patch.object(daemon, "log") as log:
            with self.assertRaises(OSError):
                server.get_request()
            sleep.assert_not_called()
            log.assert_not_called()


def gui_requests():
    """Exercise the GUI builders with all fans, power fields, CPU options and colors."""
    from PySide6.QtGui import QColor
    from boreas.gui import fans as F, lighting as L, profile as P
    requests = []

    def capture(cmd, **kw):
        requests.append({"cmd": cmd, **kw})
        return {}

    page = SimpleNamespace(
        mode_id=config.MAX_MODES - 1, edits=0, _set_status=Mock(),
        main=SimpleNamespace(status={"mode": config.MAX_MODES - 1}, call=capture),
        fans_apply=Mock(**{"isChecked.return_value": True}),
        power_apply=Mock(**{"isChecked.return_value": True}),
        sliders={k: Mock(slider=Mock(**{"value.return_value": 300}))
                 for k in (*hw.PPT_ATTRS, *hw.NV_ATTRS)},
        cpu_boost_cb=Mock(**{"currentData.return_value": max(hw.CPU_BOOST_MODES, key=len)}),
        cpu_governor_cb=Mock(**{"currentData.return_value": max(hw.CPU_GOVERNORS, key=len)}),
        cpu_temp=Mock(slider=Mock(**{"value.return_value": 95, "maximum.return_value": 96})),
        cpu_floor=Mock(slider=Mock(**{"value.return_value": 300, "minimum.return_value": 1})),
        editors={fan: SimpleNamespace(curve=[110] * fans.POINTS + [100] * fans.POINTS)
                 for fan in fans.FANS}, curve_ready=set(fans.FANS))
    with patch.object(F, "run_async", side_effect=lambda fn, cb: fn()):
        F.FansWindow._apply(page)
    def capture_lighting(cmd, hold=None, completed=None, **kw):
        return capture(cmd, **kw)

    color = QColor(255, 255, 255)
    window = SimpleNamespace(_show_color2=Mock(), _fit_content=Mock(),
                             main=SimpleNamespace(action=capture_lighting), status={}, color=color, color2=color,
                             profile_id=str(config.MAX_KBD_PROFILES),
                             zone_colors=[color] * L.AURA_ZONE_COUNT,
                             aura_speed=Mock(**{"currentData.return_value": "normal"}))
    window._shown_aura = lambda mode: P.ProfileEditor._shown_aura(window, mode)
    for mode in L.AURA_LABELS:
        window.aura_mode = Mock(**{"currentData.return_value": mode})
        P.ProfileEditor.set_aura(window)
    from boreas.keylayout import LAYOUTS
    P.ProfileEditor.apply_key_colors(window, {key: [255, 255, 255] for key in LAYOUTS["strix17"]["leds"]}, None)
    P.ProfileEditor._write_brightness(window, 3, window.profile_id)
    return requests


class RequestSizeTests(unittest.TestCase):
    def test_fully_populated_gui_requests_fit_comfortably(self):
        requests = gui_requests()
        update = requests[0]
        self.assertEqual(update["cmd"], "update_mode")
        self.assertEqual(set(update["data"]["ppt"]), set(hw.PPT_ATTRS))
        self.assertEqual(set(update["data"]["nv"]), set(hw.NV_ATTRS))
        for fan in fans.FANS:
            self.assertEqual(len(update["data"][f"fan_{fan}"]), 16)
        for request in requests[1:]:
            self.assertEqual(request["profile"], str(config.MAX_KBD_PROFILES))
        # A conservative combined envelope includes aura even though the GUI sends it separately.
        lighting = {"mode": max(aura.ALL_MODES, key=len), "color": [255] * 3,
                    "color2": [255] * 3, "speed": "normal", "zones": [[255] * 3] * aura.ZONE_COUNT}
        requests.append({**update, "data": {**update["data"], "aura": lighting}})
        for request in requests:
            with self.subTest(cmd=request["cmd"], mode=request.get("mode")):
                # Use the real client's serialization, including the newline and encoding.
                sock = Mock()
                sock.__enter__ = Mock(return_value=sock)
                sock.__exit__ = Mock(return_value=False)
                sock.recv.return_value = b'{"ok":true}\n'
                with patch.object(client.socket, "socket", return_value=sock):
                    client.call(**request)
                self.assertLess(len(sock.sendall.call_args.args[0]), 16 * 1024)


class InstallerIsolationTests(unittest.TestCase):
    def test_root_python_calls_are_isolated_except_explicit_source_directory(self):
        for path, expected in (("install.sh", 2), ("tools/install-reviewed.sh", 2)):
            commands = [line for line in (REPO / path).read_text().splitlines()
                        if not line.lstrip().startswith("#") and re.search(r"\bpython3(?:\s|$)", line)]
            isolated = 0
            for line in commands:
                if '(cd "$SRC" && python3' in line:
                    self.assertIn('(cd "$SRC" && python3 -m boreas.ryzen install-choice)', line)
                else:
                    self.assertRegex(line, r"\bpython3 -I -[cm]\b")
                    isolated += 1
            self.assertEqual(isolated, expected)

    def test_pyside_checks_ignore_cwd_and_pythonpath(self):
        script = (REPO / "install.sh").read_text()
        commands = re.findall(r'! (python3 [^\n]+?) 2>/dev/null; then', script)
        self.assertEqual(len(commands), 2)
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "executed"
            (Path(tmp) / "PySide6.py").write_text(f"open({str(marker)!r}, 'w').close()\n")
            for command in commands:
                result = subprocess.run(shlex.split(command), cwd=tmp,
                                        env={**os.environ, "PYTHONPATH": tmp}, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(marker.exists())


class SetupUmaskTests(unittest.TestCase):
    def test_umask_precedes_file_writes(self):
        script = (REPO / "data/boreas-setup").read_text()
        self.assertRegex(script, r"set -e\numask 022\n")
        self.assertLess(script.index("umask 022"), script.index('> "$MASKED"'))

    def test_setup_files_are_0644_under_umask_000(self):
        try:
            import test_install
        except ImportError:  # run from the repository root, not through discover -s tests
            from tests import test_install
        fixture = test_install.SetupTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        run = subprocess.run
        with patch.object(test_install.subprocess, "run", side_effect=lambda *a, **kw: run(*a, umask=0, **kw)):
            for command in ("enable", "disable"):
                result = fixture.run_setup(command)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(stat.S_IMODE(fixture.masked.stat().st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(fixture.off.stat().st_mode), 0o644)

    def test_setup_tightens_records_an_older_run_left_writable(self):
        try:
            import test_install
        except ImportError:
            from tests import test_install
        fixture = test_install.SetupTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.masked.parent.mkdir(parents=True, exist_ok=True)
        for path in (fixture.masked, fixture.off):
            path.write_text("")
            path.chmod(0o666)
        result = fixture.run_setup("enable", "--keep-off")
        self.assertEqual(result.returncode, 0, result.stderr)
        for path in (fixture.masked, fixture.off):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644, path)


class ProcessNameTests(unittest.TestCase):
    def test_comm_replaces_nonprintable_characters_and_limits_length(self):
        self.assertEqual(gpu.clean_comm("a\nb\tc\x00d\x1be\x7ff\u200bg\u202e"), "a?b?c?d?e?f?g?")
        self.assertEqual(gpu.clean_comm("<b>" + "x" * 30), "<b>" + "x" * 12)
        self.assertEqual(gpu.clean_comm("Türkçe"), "Türkçe")

    def test_proc_comm_removes_only_the_kernel_newline(self):
        with patch("builtins.open", return_value=io.StringIO("\n<b>\tname\n\n")):
            self.assertEqual(gpu._comm("123"), "?<b>?name?")

    def test_gui_tooltip_escapes_process_markup(self):
        from boreas.gui.app import gpu_users_summary
        line, tip = gpu_users_summary(["<b>&game(12)"])
        self.assertTrue(line)
        self.assertEqual(tip, "<qt>&lt;b&gt;&amp;game(12)</qt>")
        # without markup the list stays plain text: "&" and quotes show as written, no entities
        self.assertEqual(gpu_users_summary(["Baldur's Gate(7)", "a&b(8)"])[1],
                         "Baldur's Gate(7), a&b(8)")


class KeyboardCommandSecurityTests(unittest.TestCase):
    """Run real JSON dispatch without requiring permission to bind a Unix socket."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = config.Config(os.path.join(tmp.name, "config.json"))
        cfg.fresh = False
        self.service = daemon.Daemon(cfg)

    def exchange(self, requests):
        wire = b"".join((json.dumps(req) + "\n").encode() for req in requests)
        sock = ScriptedSocket([(0, wire)])
        with patch.object(daemon, "log"):
            daemon.Handler(sock, None, SimpleNamespace(daemon_obj=self.service))
        return [json.loads(line) for line in sock.written.splitlines()]

    def test_all_profile_commands_roundtrip_over_json(self):
        d = self.service
        d.cfg["aura"] = {"mode": "static", "color": [1, 2, 3]}
        with patch.object(d, "apply_aura"), patch.object(hw, "set_kbd_brightness"), \
                patch.object(daemon.games, "running_candidates", return_value=["game.exe"]):
            replies = self.exchange([
                {"cmd": "kbd_profile_save", "name": "Game"},
                {"cmd": "game_bind", "match": r"C:\Games\GAME.EXE", "profile": "1"},
                {"cmd": "processes"}, {"cmd": "kbd_profile_apply", "id": "1"},
                {"cmd": "game_unbind", "match": "GAME.EXE"},
                {"cmd": "kbd_profile_delete", "id": "1"}])
        self.assertEqual(replies, [{"ok": True, "id": "1"}, {"ok": True},
                                   {"ok": True, "processes": ["game.exe"]},
                                   {"ok": True}, {"ok": True}, {"ok": True}])
        self.assertEqual(config.Config(d.cfg.path)["kbd_profiles"], {})

    def test_missing_arguments_are_short_english_errors_not_faults(self):
        requests = [{"cmd": "kbd_profile_save"}, {"cmd": "kbd_profile_save", "name": "Game"},
                    {"cmd": "kbd_profile_apply"}, {"cmd": "kbd_profile_delete"},
                    {"cmd": "game_bind"}, {"cmd": "game_bind", "match": "game"},
                    {"cmd": "game_unbind"}]
        expected = ["Invalid keyboard profile name", "No keyboard lighting to save", "Unknown keyboard profile",
                    "Unknown keyboard profile", "Invalid game executable name", "Unknown keyboard profile",
                    "Invalid game executable name"]
        with patch.object(daemon, "log") as log:
            # exchange normally suppresses logs; inspect them here to detect fault tracebacks.
            sock = ScriptedSocket([(0, b"".join((json.dumps(r) + "\n").encode() for r in requests))])
            daemon.Handler(sock, None, SimpleNamespace(daemon_obj=self.service))
        self.assertEqual([json.loads(line) for line in sock.written.splitlines()],
                         [{"ok": False, "error": error} for error in expected])
        self.assertEqual(log.call_count, len(requests))
        self.assertTrue(all("Traceback" not in call.args[0] for call in log.call_args_list))

    def test_wrong_argument_types_are_value_errors_and_do_not_mutate_config(self):
        d = self.service
        d.cfg["aura"] = {"mode": "static", "color": [1, 2, 3]}
        before = json.dumps(d.cfg.data, sort_keys=True)
        requests = []
        for bad in (None, True, 1, [], {}):
            requests.extend((
                {"cmd": "kbd_profile_save", "name": bad},
                {"cmd": "kbd_profile_save", "name": "Game", "id": bad},
                {"cmd": "kbd_profile_apply", "id": bad},
                {"cmd": "kbd_profile_delete", "id": bad},
                {"cmd": "game_bind", "match": bad, "profile": "1"},
                {"cmd": "game_bind", "match": "game", "profile": bad},
                {"cmd": "game_unbind", "match": bad}))
        for request in requests:
            if request == {"cmd": "kbd_profile_apply", "id": None}:
                self.assertEqual(d.handle(request), {})
                self.assertEqual(json.dumps(d.cfg.data, sort_keys=True), before)
                continue
            with self.subTest(request=request), self.assertRaises(ValueError):
                d.handle(request)
        self.assertEqual(json.dumps(d.cfg.data, sort_keys=True), before)

    def test_profile_redesign_commands_roundtrip_and_reject_duplicate_names_over_json(self):
        d = self.service
        d.cfg["aura"] = {"mode": "static", "color": [1, 2, 3]}
        d.cfg["kbd_brightness"] = 2
        with patch.object(d, "apply_aura"), patch.object(hw, "set_kbd_brightness", return_value=0):
            replies = self.exchange([
                {"cmd": "kbd_profile_save", "name": "Desk"},
                {"cmd": "kbd_profile_rename", "id": "1", "name": "  Work  "},
                {"cmd": "kbd_profile_duplicate", "id": "1", "name": "Work copy"},
                {"cmd": "kbd_profile_save", "name": "  WORK  "},
                {"cmd": "kbd_profile_rename", "id": "2", "name": "work"},
                {"cmd": "kbd_profile_duplicate", "id": "1", "name": "WORK COPY"},
                {"cmd": "set_aura", "mode": "breathe", "color": [7, 8, 9], "speed": "fast"},
                {"cmd": "set_kbd", "brightness": 0},
                {"cmd": "kbd_profile_apply", "id": None}])
        collision = {"ok": False, "error": "A keyboard profile with this name already exists"}
        self.assertEqual(replies, [{"ok": True, "id": "1"}, {"ok": True}, {"ok": True, "id": "2"},
                                   collision, collision, collision, {"ok": True}, {"ok": True}, {"ok": True}])
        loaded = config.Config(d.cfg.path)
        self.assertIsNone(loaded["kbd_profile_active"])
        self.assertEqual(loaded["kbd_profiles"]["1"]["name"], "Work")
        self.assertEqual(loaded["kbd_profiles"]["1"]["aura"]["color"], [1, 2, 3])
        self.assertEqual(loaded["kbd_profiles"]["2"]["aura"]["mode"], "breathe")
        self.assertEqual(loaded["kbd_profiles"]["2"]["brightness"], 0)
        # "No profile" is back to the lighting from before the first profile
        self.assertEqual((loaded["aura"], loaded["kbd_brightness"]), ({"mode": "static", "color": [1, 2, 3]}, 2))

    def test_rename_duplicate_missing_and_wrong_arguments_are_errors_without_mutation(self):
        d = self.service
        d.cfg["aura"] = {"mode": "static", "color": [1, 2, 3]}
        d.handle({"cmd": "kbd_profile_save", "name": "Desk"})
        before = json.dumps(d.cfg.data, sort_keys=True)
        for command in ("kbd_profile_rename", "kbd_profile_duplicate"):
            requests = [{"cmd": command}, {"cmd": command, "id": "1"}]
            expected = ["Unknown keyboard profile", "Invalid keyboard profile name"]
            for bad in (None, True, 1, [], {}, "", "a\nb", "a\0b", "a\u202eb", "x" * 41):
                requests.append({"cmd": command, "id": "1", "name": bad})
                expected.append("Invalid keyboard profile name")
            for bad in (None, True, 1, [], {}, "", "99"):
                requests.append({"cmd": command, "id": bad, "name": "Valid"})
                expected.append("Unknown keyboard profile")
            with self.subTest(command=command):
                self.assertEqual(self.exchange(requests), [{"ok": False, "error": error} for error in expected])
                self.assertEqual(json.dumps(d.cfg.data, sort_keys=True), before)
                self.assertEqual(config.Config(d.cfg.path).data, d.cfg.data)

    def test_large_decimal_ids_load_sort_and_increment_without_int_limit_errors(self):
        d = self.service
        huge = "9" * 5000
        d.cfg["kbd_profiles"] = {huge: {"name": "Huge", "aura": {"mode": "static", "color": [1, 2, 3]},
                                       "brightness": None}}
        d.cfg.save()
        loaded = config.Config(d.cfg.path)
        self.assertIn(huge, loaded["kbd_profiles"])
        d.cfg = loaded
        d.cfg["aura"] = {"mode": "static", "color": [3, 2, 1]}
        next_id = d.handle({"cmd": "kbd_profile_save", "name": "Next"})["id"]
        self.assertEqual(next_id, "1" + "0" * 5000)
        with patch.object(hw, "get_attr", return_value=None), patch.object(hw, "temps", return_value={}), \
                patch.object(daemon.gpu, "supported", return_value=False), patch.object(d, "gpu_temp", return_value=None):
            self.assertEqual([p["id"] for p in d.status()["kbd_profiles"]], [huge, next_id])


if __name__ == "__main__":
    unittest.main()
