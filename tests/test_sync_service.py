import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cuai-relay-deploy/scripts"))
import sync


class SyncServiceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.target = self.root / "site 10%"
        self.target.mkdir()
        self.target.joinpath(sync.AUTHORIZATION).write_text("{}")
        self.target.joinpath(sync.STATE).write_text(json.dumps({"last_success": "2026-12-10T00:00:00Z"}))
        self.units = self.root / "systemd"
        self.units.mkdir()
        name = "cuai-sync-" + hashlib.sha256(str(self.target).encode()).hexdigest()[:12]
        self.service = name + ".service"
        self.unit = self.units / self.service
        self.scripts = self.target / ".cuai-sync-runtime/scripts"
        self.scripts.mkdir(parents=True)
        for filename in ("sync.py", "onboard.py", "deploy.py"):
            self.scripts.joinpath(filename).write_text("old " + filename)
        self.origin = "http://127.0.0.1:8080"
        self.calls = []
        self.dropins = ""

        def path(value):
            return self.units if value == "/etc/systemd/system" else Path(value)

        def run(args, **kwargs):
            self.calls.append(args)
            output = (("LoadState=loaded\nFragmentPath=" + str(self.unit)
                       if self.unit.exists() else "LoadState=not-found\nFragmentPath=")
                      + "\nDropInPaths=" + self.dropins + "\n" if args[1] == "show" else "")
            return subprocess.CompletedProcess(args, 0, output, "")

        for context in (
            patch.object(sync, "Path", side_effect=path),
            patch.object(sync.os, "geteuid", return_value=0),
            patch.object(sync.shutil, "which", return_value="/usr/bin/systemctl"),
            patch.object(sync, "local_origin", return_value=self.origin),
            patch.object(sync.subprocess, "run", side_effect=run),
        ):
            context.start()
            self.addCleanup(context.stop)

    def legacy_unit(self, origin=None):
        return sync.sync_service_unit(self.target, "/opt/removed-python/bin/python3.9", 120, origin)

    def assert_runtime_untouched(self):
        for filename in ("sync.py", "onboard.py", "deploy.py"):
            self.assertEqual(self.scripts.joinpath(filename).read_text(), "old " + filename)
        self.assertFalse(any(call[1] in {"restart", "enable", "daemon-reload"} for call in self.calls))

    def test_new_install_reports_active_service_and_matching_runtime(self):
        output = io.StringIO()
        with patch.object(sync.sys, "argv", ["sync.py", "install-service", "--target", str(self.target)]), \
                contextlib.redirect_stdout(output):
            self.assertEqual(sync.main(), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["service"], self.service)
        self.assertTrue(result["active"])
        self.assertEqual(result["interval_seconds"], 10)
        self.assertEqual(self.unit.read_text(),
                         sync.sync_service_unit(self.target, sys.executable, 10, self.origin))
        self.assertEqual(result["runtime_sha256"], {
            name: hashlib.sha256(self.scripts.joinpath(name).read_bytes()).hexdigest()
            for name in ("sync.py", "onboard.py", "deploy.py")
        })
        self.assertIn(["systemctl", "is-active", "--quiet", self.service], self.calls)
        self.assertFalse(any("docker" in part for call in self.calls for part in call))

    def test_upgrades_generated_unit_without_old_origin_or_python(self):
        self.unit.write_text(self.legacy_unit())
        sync.install_service(self.target, 10)
        self.assertEqual(self.unit.read_text(),
                         sync.sync_service_unit(self.target, sys.executable, 10, self.origin))
        self.assertNotEqual(self.scripts.joinpath("sync.py").read_text(), "old sync.py")
        self.assertEqual(self.calls[0][1], "show")

    def test_updates_generated_origin_and_interval(self):
        self.unit.write_text(self.legacy_unit("https://old-site.example.invalid"))
        sync.install_service(self.target, 30)
        self.assertEqual(self.unit.read_text(),
                         sync.sync_service_unit(self.target, sys.executable, 30, self.origin))

    def test_rejects_custom_or_foreign_units_before_changing_runtime(self):
        generated = self.legacy_unit(self.origin)
        cases = {
            "extra command": generated.replace("[Service]\n", "[Service]\nExecStartPre=/bin/true\n"),
            "extra environment": generated.replace("[Install]\n", "Environment=CUSTOM=1\n[Install]\n"),
            "other target": generated.replace(str(self.target).replace("%", "%%"), "/other/site"),
            "other script": generated.replace("scripts/sync.py", "scripts/custom.py"),
            "shell executable": generated.replace("/opt/removed-python/bin/python3.9", "/bin/sh"),
            "invalid interval": generated.replace('"120"', '"0"'),
        }
        for name, value in cases.items():
            with self.subTest(name=name):
                self.calls.clear()
                self.unit.write_text(value)
                with self.assertRaisesRegex(RuntimeError, "未覆盖脚本"):
                    sync.install_service(self.target, 60)
                self.assertEqual(self.unit.read_text(), value)
                self.assert_runtime_untouched()

    def test_rejects_effective_dropins_before_changing_runtime(self):
        self.unit.write_text(self.legacy_unit())
        self.dropins = "/etc/systemd/system/" + self.service + ".d/custom.conf"
        with self.assertRaisesRegex(RuntimeError, "附加配置"):
            sync.install_service(self.target, 60)
        self.assert_runtime_untouched()

    def test_rejects_unit_symlink_before_changing_runtime(self):
        foreign = self.root / "foreign.service"
        foreign.write_text(self.legacy_unit())
        self.unit.symlink_to(foreign)
        with self.assertRaisesRegex(RuntimeError, "普通文件"):
            sync.install_service(self.target, 60)
        self.assert_runtime_untouched()
        self.assertTrue(self.unit.is_symlink())

    def test_rejects_same_service_from_other_directory_before_changing_runtime(self):
        def foreign(args, **kwargs):
            self.calls.append(args)
            return subprocess.CompletedProcess(args, 0,
                "LoadState=loaded\nFragmentPath=/run/systemd/system/" + self.service + "\nDropInPaths=\n", "")

        with patch.object(sync.subprocess, "run", side_effect=foreign):
            with self.assertRaisesRegex(RuntimeError, "其他位置"):
                sync.install_service(self.target, 60)
        self.assert_runtime_untouched()
        self.assertFalse(self.unit.exists())

    def test_staging_failure_preserves_existing_unit_and_runtime(self):
        original = self.legacy_unit()
        self.unit.write_text(original)
        copy = sync.shutil.copy2

        def fail_second(source, destination):
            if source.name == "onboard.py":
                raise OSError("fixture copy failure")
            return copy(source, destination)

        with patch.object(sync.shutil, "copy2", side_effect=fail_second):
            with self.assertRaisesRegex(OSError, "fixture copy failure"):
                sync.install_service(self.target, 60)
        self.assertEqual(self.unit.read_text(), original)
        self.assert_runtime_untouched()

    def test_restart_failure_does_not_report_success(self):
        def fail(args, **kwargs):
            if args[1] == "restart":
                raise subprocess.CalledProcessError(1, args)
            return subprocess.CompletedProcess(args, 0,
                "LoadState=not-found\nFragmentPath=\nDropInPaths=\n" if args[1] == "show" else "", "")

        with patch.object(sync.subprocess, "run", side_effect=fail):
            with self.assertRaises(subprocess.CalledProcessError):
                sync.install_service(self.target, 60)

    def test_inactive_service_does_not_report_success(self):
        def fail(args, **kwargs):
            if args[1] == "is-active":
                raise subprocess.CalledProcessError(3, args)
            return subprocess.CompletedProcess(args, 0,
                "LoadState=not-found\nFragmentPath=\nDropInPaths=\n" if args[1] == "show" else "", "")

        with patch.object(sync.subprocess, "run", side_effect=fail):
            with self.assertRaises(subprocess.CalledProcessError):
                sync.install_service(self.target, 60)


class SyncPollingCLITests(unittest.TestCase):
    def test_watch_defaults_to_ten_seconds_and_preserves_interval_override(self):
        for options, expected in (([], 10), (["--interval", "30"], 30)):
            with self.subTest(options=options):
                target = Path("/synthetic/relay")
                with patch.object(sync.sys, "argv", ["sync.py", "watch", "--target", str(target), *options]), \
                        patch.object(sync, "synchronize", return_value={"changes": []}) as synchronize, \
                        patch.object(sync.time, "sleep", side_effect=KeyboardInterrupt) as sleep, \
                        contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(KeyboardInterrupt):
                        sync.main()
                synchronize.assert_called_once_with(target.resolve())
                sleep.assert_called_once_with(expected)

    def test_interval_bounds_remain_ten_to_3600_seconds(self):
        for interval in (10, 3600):
            with self.subTest(interval=interval), \
                    patch.object(sync.sys, "argv", ["sync.py", "install-service", "--target", "/synthetic/relay",
                                                    "--interval", str(interval)]), \
                    patch.object(sync, "install_service", return_value={"active": True}) as install, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(sync.main(), 0)
                install.assert_called_once_with(Path("/synthetic/relay").resolve(), interval)
        for interval in (9, 3601):
            with self.subTest(interval=interval), \
                    patch.object(sync.sys, "argv", ["sync.py", "install-service", "--target", "/synthetic/relay",
                                                    "--interval", str(interval)]), \
                    patch.object(sync, "install_service") as install, \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    sync.main()
                self.assertEqual(error.exception.code, 2)
                install.assert_not_called()


if __name__ == "__main__":
    unittest.main()
