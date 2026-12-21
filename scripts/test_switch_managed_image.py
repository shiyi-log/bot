from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import switch_managed_image as handoff


TARGET = handoff.Target("bot-web-handoff", "bot.example.test")
CADDY = handoff.Container("c" * 64, "172.20.0.2", "e" * 64)
BRIDGE = handoff.Container("b" * 64, "172.20.0.3", "e" * 64)
PRIMARY = handoff.Container("a" * 64, "172.20.0.4", "e" * 64)
ORIGINAL = b"127.0.0.1 localhost\n::1 localhost v6\n172.20.0.2 caddy # bot"
VERSION = "2.6.8"


class SwitchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve() / "state"
        self.path = self.directory / "handoff.json"
        self.hosts = ORIGINAL
        self.nodes = [CADDY, BRIDGE, PRIMARY]
        self.enterContext(patch.object(handoff, "containers", return_value=self.nodes))
        self.enterContext(patch.object(handoff, "docker", side_effect=self.docker))
        self.enterContext(patch.object(handoff, "probe", side_effect=self.probe))
        self.enterContext(patch.object(handoff.time, "sleep"))
        self.enterContext(patch.object(handoff.time, "monotonic", side_effect=range(1000)))
        self.edits = []
        self.primary_version = VERSION
        self.interrupt = False
        self.busy = False
        self.unhealthy = False
        self.bridge_status = "running"
        self.enterContext(patch.object(
            handoff, "container", side_effect=lambda target, role: self.nodes[0 if role == "caddy" else 2],
        ))

    def docker(self, *args):
        if args[:2] == ("container", "ls"):
            self.assertIn("id=" + BRIDGE.id, args)
            return f"{BRIDGE.id} {self.bridge_status}".encode() if self.bridge_status else b""
        if "/proc/self/mountinfo" in args[-1]:
            self.assertEqual(args[:6], ("exec", "--user", "0", self.nodes[0].id, "sh", "-ec"))
            return self.hosts
        if args[0] == "exec" and "/proc/net/tcp" in args[-1]:
            return b"sl local_address rem_address st\n0: 00000000:07D0 00:00 " + (b"01" if self.busy else b"0A")
        self.assertEqual(args[:7], ("exec", "--user", "0", CADDY.id, "sh", "-ec", handoff.EDIT_HOSTS))
        digest, action, value = args[-3:]
        self.assertEqual(digest, handoff.sha256(self.hosts).hexdigest())
        self.edits.append(action)
        self.hosts = self.hosts + value.encode() if action == "pin" else self.hosts[:int(value)]
        if self.interrupt:
            raise handoff.SwitchError("写后未收到确认")

    def probe(self, target, ip=None):
        if not ip and self.unhealthy:
            raise handoff.SwitchError("代理暂时故障")
        if ip == BRIDGE.ip or (not ip and b"bot-handoff-" in self.hosts):
            return VERSION, target.bridge
        return self.primary_version, None

    def run_action(self, action):
        return handoff.switch(TARGET, self.directory, action)

    def test_rebuild_and_retry_preserve_exact_bytes(self):
        self.assertEqual(self.run_action("inspect"), {"pinned": False, "phase": "idle"})
        self.run_action("pin")
        self.run_action("pin")
        self.assertEqual(self.edits, ["pin"])
        self.assertTrue(self.hosts.startswith(ORIGINAL + b"\n172.20.0.3 bot # bot-handoff-"))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("localhost", self.path.read_text())
        self.nodes[-1] = replace(PRIMARY, id="d" * 64)
        with self.assertRaises(handoff.SwitchError):
            self.run_action("pin")
        self.assertTrue(self.run_action("unpin")["drained"])
        self.run_action("unpin")
        self.assertEqual(self.edits, ["pin", "unpin"])
        self.assertEqual(self.hosts, ORIGINAL)
        self.assertFalse(self.path.exists())

    def test_no_changes_for_foreign_alias_or_version(self):
        for alias in (b"BOT", b"bot.", b"alias bot # note"):
            self.hosts = ORIGINAL + b"\n127.0.0.1 " + alias
            with self.assertRaises(handoff.SwitchError):
                self.run_action("pin")
        self.hosts = ORIGINAL
        self.primary_version = "2.6.9"
        with self.assertRaises(handoff.SwitchError):
            self.run_action("pin")
        self.primary_version = VERSION
        self.run_action("pin")
        self.primary_version = "2.6.9"
        with self.assertRaises(handoff.SwitchError):
            self.run_action("unpin")
        self.assertEqual(self.edits, ["pin"])

    def test_refuses_to_truncate_a_changed_file_or_follow_a_replacement_bridge(self):
        self.run_action("pin")
        original = self.hosts
        journal = self.path.read_bytes()
        for modified in (original + b"extra", b"#" + original[1:], original[:-1]):
            self.hosts = modified
            with self.assertRaises(handoff.SwitchError):
                self.run_action("unpin")
            self.assertEqual(self.hosts, modified)
        self.hosts = original
        self.nodes[1] = replace(BRIDGE, id="f" * 64)
        with self.assertRaises(handoff.SwitchError):
            self.run_action("unpin")
        self.assertEqual(self.edits, ["pin"])
        self.assertEqual(self.path.read_bytes(), journal)

    def test_ambiguous_write_is_recoverable_in_either_direction(self):
        for action in ("pin", "unpin"):
            self.interrupt = True
            with self.assertRaises(handoff.SwitchError):
                self.run_action(action)
            self.assertTrue(self.path.exists())
            self.assertEqual(self.run_action("inspect")["pinned"], action == "pin")
            self.interrupt = False
            self.run_action(action)
        self.assertEqual(self.edits, ["pin", "unpin"])
        self.assertEqual(self.hosts, ORIGINAL)

    def test_old_connections_block_reclamation_and_proxy_failure_restores_bridge(self):
        self.busy = True
        with self.assertRaisesRegex(handoff.SwitchError, "排空"):
            self.run_action("pin")
        self.assertEqual(self.hosts, ORIGINAL)
        self.busy = False
        self.run_action("pin")
        pinned = self.hosts
        self.unhealthy = True
        with self.assertRaises(handoff.SwitchError):
            self.run_action("unpin")
        self.assertEqual(self.hosts, pinned)
        self.assertTrue(self.path.exists())

    def test_recovery_requires_saved_state_stopped_bridge_and_matching_primary(self):
        with self.assertRaises(handoff.SwitchError):
            self.run_action("recover")
        self.run_action("pin")
        for self.bridge_status in ("running", "restarting", "paused", "unknown"):
            with self.assertRaises(handoff.SwitchError):
                self.run_action("recover")
        self.bridge_status = "exited"
        self.primary_version = "2.6.9"
        with self.assertRaises(handoff.SwitchError):
            self.run_action("recover")
        self.primary_version = VERSION
        self.hosts += b"other"
        with self.assertRaises(handoff.SwitchError):
            self.run_action("recover")
        self.hosts = self.hosts[:-5]
        self.nodes[0] = replace(CADDY, id="f" * 64)
        with self.assertRaises(handoff.SwitchError):
            self.run_action("recover")
        self.assertEqual(self.edits, ["pin"])
        self.nodes[0] = CADDY
        self.assertTrue(self.run_action("recover")["recovered"])
        self.assertEqual(self.hosts, ORIGINAL)
        self.assertFalse(self.path.exists())

    def test_unconfirmed_recovery_keeps_journal_but_never_repins_lost_bridge(self):
        self.run_action("pin")
        self.bridge_status = ""
        self.unhealthy = True
        with self.assertRaises(handoff.SwitchError):
            self.run_action("recover")
        self.assertEqual(self.hosts, ORIGINAL)
        self.assertTrue(self.path.exists())
        self.unhealthy = False
        self.assertTrue(self.run_action("recover")["recovered"])
        self.assertEqual(self.edits, ["pin", "unpin"])
        self.assertFalse(self.path.exists())

    def test_exclusive_private_directory_and_failed_journal_write(self):
        with handoff.locked(self.directory):
            with self.assertRaisesRegex(handoff.SwitchError, "正在运行"):
                self.run_action("pin")
        self.directory.chmod(0o755)
        with self.assertRaisesRegex(handoff.SwitchError, "独占"):
            self.run_action("pin")
        self.directory.chmod(0o700)
        with patch.object(handoff.os, "replace", side_effect=OSError):
            with self.assertRaises(OSError):
                self.run_action("pin")
        self.assertEqual(self.edits, [])


class ValidationTests(unittest.TestCase):
    def test_wait_route_requires_consecutive_idle_checks_after_dns_refresh(self):
        expected = (VERSION, TARGET.bridge)
        with (
            patch.object(handoff, "probe", side_effect=[(VERSION, None)] + [expected] * 7) as probe,
            patch.object(handoff, "drained", side_effect=[True, True, False, True, True, True, True]),
            patch.object(handoff.time, "sleep"),
        ):
            handoff.wait_route(TARGET, expected, PRIMARY)
        self.assertEqual(probe.call_count, 8)

    def test_mount_preflight_rejects_read_only_hosts(self):
        with patch.object(handoff, "docker") as docker:
            handoff.read_hosts(CADDY)
        script = docker.call_args.args[-1].replace("/proc/self/mountinfo", "mountinfo").replace("/etc/hosts", "hosts")
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "hosts").write_bytes(ORIGINAL)
            for option in ("ro", "rw"):
                (Path(directory) / "mountinfo").write_text(f"1 2 1:1 / hosts {option},relatime - ext4 /dev/a rw\n")
                result = subprocess.run(["sh", "-ec", script], cwd=directory, capture_output=True)
                self.assertEqual(result.returncode, 1 if option == "ro" else 0)
                self.assertEqual(result.stdout, b"" if option == "ro" else ORIGINAL)

    def test_container_constraints(self):
        net = {"Aliases": [], "IPAddress": BRIDGE.ip, "NetworkID": BRIDGE.network}
        fields = [BRIDGE.id, True, "/" + TARGET.bridge, {}, net, "bot", "bot", "True"]

        def inspect(values):
            data = "\n".join(map(json.dumps, values)).encode()
            with patch.object(handoff, "docker", return_value=data):
                return handoff.container(TARGET, "bridge")

        self.assertEqual(inspect(fields), BRIDGE)
        for index, value in (
            (1, False), (3, {"2000/tcp": [{}]}), (4, dict(net, Aliases=["bot"])),
            (4, dict(net, IPAddress="127.0.0.1")), (5, "foreign"), (6, "other"), (7, "False"),
        ):
            with self.assertRaises(handoff.SwitchError):
                inspect(fields[:index] + [value] + fields[index + 1:])
        for params in ({"upstream": "a.b"}, {"network": '"}}'}, {"host": "a.b\nx"}, {"bridge": "-h"}):
            with self.assertRaises(handoff.SwitchError):
                replace(TARGET, **params)

    def test_proxy_uses_loopback_with_site_sni(self):
        context = Mock()
        context.verify_mode = 2
        with patch.object(handoff.socket, "create_connection") as connect:
            handoff.LocalHTTPS(TARGET.host, context=context, timeout=3).connect()
        connect.assert_called_once_with(("127.0.0.1", 443), 3)
        context.wrap_socket.assert_called_once_with(connect.return_value, server_hostname=TARGET.host)

    @unittest.skipUnless(shutil.which("sha256sum") and shutil.which("truncate"), "缺少容器内的系统命令")
    def test_shell_guard_uses_digest_before_every_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hosts"
            path.write_bytes(ORIGINAL)
            script = handoff.EDIT_HOSTS.replace("/etc/hosts", "hosts")

            def edit(data, action, value):
                return subprocess.run(
                    ["sh", "-ec", script, "sh", handoff.sha256(data).hexdigest(), action, value],
                    cwd=directory, capture_output=True,
                ).returncode

            self.assertEqual(edit(ORIGINAL, "pin", "\ntail\n"), 0)
            self.assertNotEqual(edit(ORIGINAL, "unpin", "0"), 0)
            self.assertEqual(path.read_bytes(), ORIGINAL + b"\ntail\n")
            self.assertEqual(edit(path.read_bytes(), "unpin", str(len(ORIGINAL))), 0)
            self.assertEqual(path.read_bytes(), ORIGINAL)


if __name__ == "__main__":
    unittest.main()
