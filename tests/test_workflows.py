import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/cuai-relay-deploy/scripts"
sys.path.insert(0, str(SCRIPTS))


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


deploy = load("deploy")
onboard = load("onboard")
audit_archive = load("audit_archive")


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        for name in ("urlopen", "build_opener"):
            network_guard = patch.object(deploy.urllib.request, name,
                                         side_effect=AssertionError("unexpected real request during deploy test"))
            network_guard.start()
            self.addCleanup(network_guard.stop)
        self.archive = self.base / "sample.zip"
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("release/compose.yaml", "services: {}\n")
        self.sha256 = deploy.digest(self.archive)
        self.target = self.base / "site"

    def tearDown(self):
        self.tmp.cleanup()

    def prepare(self):
        return deploy.prepare(self.target, "owner@example.com", None, None,
                              self.archive, self.sha256)

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        argv = ["deploy.py", *map(str, args), "--target", str(self.target)]
        with patch.object(deploy.sys, "argv", argv), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = deploy.main()
        return result, out.getvalue(), err.getvalue()

    def local_archive(self, files):
        archive = self.base / "backend192 local.zip"
        with zipfile.ZipFile(archive, "w") as z:
            for name, data in files.items():
                z.writestr(name, data)
        return archive, deploy.digest(archive)

    def test_repeat_preserves_private_credentials(self):
        _, values = self.prepare()
        original = (self.target / ".env").read_bytes()
        self.prepare()
        self.assertEqual(original, (self.target / ".env").read_bytes())
        self.assertEqual((self.target / ".env").stat().st_mode & 0o777, 0o600)
        self.assertEqual(len({values[k] for k in ["ADMIN_PASSWORD", "POSTGRES_PASSWORD",
                                                  "JWT_SECRET", "TOTP_ENCRYPTION_KEY"]}), 4)

    def test_new_site_tracks_future_authorized_pools_and_repeat_preserves_selection(self):
        self.prepare()
        selection = self.target / "cuai-relay-pools.json"
        self.assertEqual(json.loads(selection.read_text()), {
            "mode": "all_authorized", "excluded": [], "price_modes": {},
        })
        manual = {"enabled": ["svc_" + "a" * 24], "price_modes": {}}
        selection.write_text(json.dumps(manual))
        self.prepare()
        self.assertEqual(json.loads(selection.read_text()), manual)

    def test_foreign_directory_is_untouched(self):
        self.target.mkdir()
        sentinel = self.target / "existing.txt"
        sentinel.write_text("keep")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(sentinel.read_text(), "keep")
        self.assertEqual(list(self.target.iterdir()), [sentinel])

    def test_checksum_mismatch_leaves_no_site(self):
        self.sha256 = "0" * 64
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(self.target.exists())

    def test_traversal_cannot_escape_staging(self):
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("release/../../escaped.txt", "bad")
        self.sha256 = deploy.digest(self.archive)
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(self.target.exists())
        self.assertFalse((self.base / "escaped.txt").exists())

    def test_changed_identity_preserves_existing_site(self):
        self.prepare()
        original = (self.target / ".env").read_bytes()
        with self.assertRaises(ValueError):
            deploy.prepare(self.target, "different@example.com", None, None,
                           self.archive, self.sha256)
        self.assertEqual(original, (self.target / ".env").read_bytes())

    def test_custom_cli_prepare_repeat_deploy_and_status(self):
        self.target = self.base / ("backend192 site " + "x" * 140)
        archive, sha256 = self.local_archive({"backend192/compose.yaml": "services: {}\n"})
        with patch.object(deploy, "download_runtime") as download:
            rc, out, err = self.cli("prepare", "--admin-email", "owner@example.com",
                                    "--archive", archive, "--sha256", sha256.upper())
        download.assert_not_called()
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["release_sha256"], sha256)
        self.assertTrue(json.loads(out)["local_archive_verified"])
        original = (self.target / ".env").read_bytes()
        self.assertEqual((self.target / ".env").stat().st_mode & 0o777, 0o600)
        marker = json.loads((self.target / deploy.MARKER).read_text())
        self.assertLessEqual(len(marker["project_name"]), 44)
        self.assertEqual(self.cli("prepare", "--archive", archive, "--sha256", sha256)[0], 0)
        archive.unlink()
        self.assertEqual(self.cli("prepare")[0], 0)
        with patch.object(deploy, "docker_environment"), patch.object(deploy.subprocess, "run") as run:
            with patch.object(deploy, "health", return_value="http://127.0.0.1:8080/health"):
                rc, out, err = self.cli("deploy")
                self.assertEqual(rc, 0, err)
                self.assertTrue(json.loads(out)["containers_started"])
                self.assertEqual(run.call_args_list[-1].args[0][-3:], ["up", "-d", "--build"])
                rc, out, err = self.cli("status")
                self.assertEqual(rc, 0, err)
                self.assertEqual(json.loads(out)["release_sha256"], sha256)
                self.assertEqual(run.call_args.args[0][-1], "ps")
        self.assertEqual(original, (self.target / ".env").read_bytes())

    def test_custom_cli_requires_explicit_valid_digest(self):
        archive, _ = self.local_archive({"backend192/compose.yaml": "services: {}\n"})
        email = ["--admin-email", "owner@example.com"]
        for args in (["--archive", archive], ["--archive", archive, "--sha256", "x"],
                     ["--archive", archive, "--sha256", "0" * 64], ["--sha256", "a" * 64]):
            with self.subTest(args=args):
                rc, _, _ = self.cli("prepare", *email, *args)
                self.assertEqual(rc, 1)
                self.assertFalse(self.target.exists())

    def test_fresh_prepare_and_deploy_use_pinned_runtime_without_archive_flags(self):
        for action in ("prepare", "deploy"):
            with self.subTest(action=action):
                self.target = self.base / action
                with patch.object(deploy, "download_runtime", return_value=(self.archive, self.sha256)) as download, \
                        patch.object(deploy, "docker_environment") as docker, \
                        patch.object(deploy.subprocess, "run") as run, \
                        patch.object(deploy, "health", return_value="http://127.0.0.1:8080/health"):
                    rc, out, err = self.cli(action, "--admin-email", "owner@example.com")
                self.assertEqual(rc, 0, err)
                download.assert_called_once()
                self.assertEqual(json.loads(out)["release_sha256"], self.sha256)
                self.assertTrue((self.target / "compose.yaml").is_file())
                if action == "prepare":
                    docker.assert_not_called()
                    run.assert_not_called()
                else:
                    docker.assert_called_once()
                    self.assertTrue(json.loads(out)["containers_started"])
                    self.assertEqual(run.call_args.args[0][-3:], ["up", "-d", "--build"])

    def test_repeat_uses_existing_runtime_and_credentials_without_download(self):
        with patch.object(deploy, "download_runtime", return_value=(self.archive, self.sha256)):
            rc, _, err = self.cli("prepare", "--admin-email", "owner@example.com")
        self.assertEqual(rc, 0, err)
        original = (self.target / ".env").read_bytes()
        with patch.object(deploy, "download_runtime") as download, patch.object(deploy, "docker_environment"), \
                patch.object(deploy.subprocess, "run") as run, patch.object(deploy, "health", return_value="health"):
            self.assertEqual(self.cli("prepare")[0], 0)
            self.assertEqual(self.cli("deploy")[0], 0)
        download.assert_not_called()
        self.assertEqual(run.call_args.args[0][-3:], ["up", "-d", "--build"])
        self.assertEqual((self.target / ".env").read_bytes(), original)

    def test_runtime_download_uses_only_the_fixed_github_asset_and_pinned_digest(self):
        tag, name = "vfixture", "reviewed-runtime.zip"
        directory = self.base / "download"
        directory.mkdir()
        content = self.archive.read_bytes()
        with patch.object(deploy, "OFFICIAL_RUNTIME", (tag, name, self.sha256)), \
                patch.object(deploy.urllib.request, "build_opener") as builder:
            open_url = builder.return_value.open
            open_url.return_value = io.BytesIO(content)
            path, digest = deploy.download_runtime(directory)
        open_url.assert_called_once()
        request = open_url.call_args.args[0]
        self.assertEqual(getattr(request, "full_url", request),
                         f"https://github.com/XuanRuiii/cuai-relay-skill/releases/download/{tag}/{name}")
        self.assertEqual(digest, self.sha256)
        self.assertEqual(path.read_bytes(), content)

    def test_unpublished_runtime_does_not_make_network_requests(self):
        with patch.object(deploy, "OFFICIAL_RUNTIME", None), \
                patch.object(deploy.urllib.request, "build_opener") as builder, \
                patch.object(deploy, "docker_environment") as docker:
            rc, _, err = self.cli("prepare", "--admin-email", "owner@example.com")
        self.assertEqual(rc, 1)
        self.assertIn("自动部署暂不可用", err)
        builder.assert_not_called()
        docker.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_corrupt_runtime_download_uses_only_the_pinned_digest(self):
        with patch.object(deploy, "OFFICIAL_RUNTIME", ("vfixture", "reviewed-runtime.zip", self.sha256)), \
                patch.object(deploy.urllib.request, "build_opener") as builder, \
                patch.object(deploy, "docker_environment") as docker, patch.object(deploy.subprocess, "run") as run:
            open_url = builder.return_value.open
            open_url.return_value = io.BytesIO(b"corrupt payload")
            rc, _, err = self.cli("deploy", "--admin-email", "owner@example.com")
        self.assertEqual(rc, 1)
        self.assertIn("SHA-256 不匹配", err)
        open_url.assert_called_once()
        docker.assert_not_called()
        run.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_missing_runtime_asset_does_not_start_compose_or_print_redirect_details(self):
        signed_destination = "https://release-assets.githubusercontent.com/fixture?token=synthetic-query-token"
        with patch.object(deploy, "OFFICIAL_RUNTIME", ("vfixture", "reviewed-runtime.zip", self.sha256)), \
                patch.object(deploy.urllib.request, "build_opener") as builder, \
                patch.object(deploy, "docker_environment") as docker, patch.object(deploy.subprocess, "run") as run:
            open_url = builder.return_value.open
            open_url.side_effect = deploy.urllib.error.HTTPError(
                signed_destination, 404, "synthetic-server-message", {}, io.BytesIO(b"synthetic-response"))
            rc, _, err = self.cli("deploy", "--admin-email", "owner@example.com")
        self.assertEqual(rc, 1)
        for private in ("synthetic-query-token", "synthetic-server-message", "synthetic-response"):
            self.assertNotIn(private, err)
        open_url.assert_called_once()
        docker.assert_not_called()
        run.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_runtime_redirect_stays_on_github_https(self):
        redirect = deploy.RuntimeRedirect()
        original = deploy.urllib.request.Request("https://github.com/example/asset")
        allowed = "https://release-assets.githubusercontent.com/reviewed-runtime.zip"
        self.assertEqual(redirect.redirect_request(original, None, 302, "", {}, allowed).full_url, allowed)
        for blocked in ("https://release-assets.githubusercontent.com.example.invalid/reviewed-runtime.zip",
                        "http://release-assets.githubusercontent.com/reviewed-runtime.zip"):
            with self.subTest(blocked=blocked), self.assertRaises(RuntimeError):
                redirect.redirect_request(original, None, 302, "", {}, blocked)

    def test_setup_checks_healthy_deployment_before_starting_cuai_connect(self):
        events = []

        def health(*args):
            events.append("health")
            return "http://127.0.0.1:8080/health"

        def connect(target, *args, **kwargs):
            events.append("connect")
            self.assertEqual(target, self.target.resolve())
            self.assertTrue((target / "compose.yaml").is_file())
            return {"selected_groups": []}

        def catalog(target):
            events.append("catalog")
            self.assertEqual(target, self.target.resolve())
            return {"groups": []}

        with patch.object(deploy, "download_runtime", return_value=(self.archive, self.sha256)) as download, \
                patch.object(deploy, "docker_environment"), \
                patch.object(deploy.subprocess, "run") as run, \
                patch.object(deploy, "health", side_effect=health), patch("sync.connect", side_effect=connect) as cuai, \
                patch("sync.catalog", side_effect=catalog), \
                patch("sync.install_service", return_value={"service": "fixture.service"}) as service:
            rc, out, err = self.cli("setup", "--admin-email", "owner@example.com")
        self.assertEqual(rc, 0, err)
        self.assertTrue(json.loads(out)["containers_started"])
        self.assertEqual(events, ["health", "connect", "catalog"])
        self.assertEqual(run.call_args.args[0][-3:], ["up", "-d", "--build"])
        cuai.assert_called_once()
        download.assert_called_once()
        service.assert_called_once_with(self.target.resolve(), 60)
        self.assertEqual(json.loads(out)["auto_sync"], {"service": "fixture.service"})

    def test_setup_external_supervisor_option_does_not_install_systemd(self):
        with patch.object(deploy, "download_runtime", return_value=(self.archive, self.sha256)), \
                patch.object(deploy, "docker_environment"), patch.object(deploy.subprocess, "run"), \
                patch.object(deploy, "health", return_value="health"), \
                patch("sync.connect", return_value={"selected_groups": []}), \
                patch("sync.catalog", return_value={"groups": []}), \
                patch("sync.install_service") as service:
            rc, out, err = self.cli("setup", "--admin-email", "owner@example.com", "--no-auto-sync")
        self.assertEqual(rc, 0, err)
        service.assert_not_called()
        self.assertEqual(json.loads(out)["auto_sync"], {
            "installed": False, "requires_external_supervisor": True,
        })

    def test_setup_reports_service_failure_and_retains_prepared_site(self):
        with patch.object(deploy, "download_runtime", return_value=(self.archive, self.sha256)), \
                patch.object(deploy, "docker_environment"), patch.object(deploy.subprocess, "run"), \
                patch.object(deploy, "health", return_value="health"), \
                patch("sync.connect", return_value={"selected_groups": []}), \
                patch("sync.catalog", return_value={"groups": []}), \
                patch("sync.install_service", side_effect=RuntimeError("fixture service failure")):
            rc, _, err = self.cli("setup", "--admin-email", "owner@example.com")
        self.assertEqual(rc, 1)
        self.assertIn("fixture service failure", err)
        self.assertTrue((self.target / ".env").is_file())

    def test_setup_skips_cuai_connect_when_deployment_unhealthy(self):
        with patch.object(deploy, "download_runtime", return_value=(self.archive, self.sha256)), \
                patch.object(deploy, "docker_environment"), patch.object(deploy.subprocess, "run"), \
                patch.object(deploy, "health", side_effect=RuntimeError("健康检查失败")), patch("sync.connect") as cuai:
            rc, _, err = self.cli("setup", "--admin-email", "owner@example.com")
        self.assertEqual(rc, 1)
        self.assertIn("健康检查失败", err)
        cuai.assert_not_called()

    def test_historical_archive_cannot_be_prepared_or_deployed(self):
        with patch.object(deploy, "BLOCKED_ARCHIVE_SHA256", {self.sha256}):
            with patch.object(deploy, "docker_environment") as docker:
                for action in ("prepare", "deploy"):
                    with self.subTest(action=action):
                        rc, _, err = self.cli(action, "--admin-email", "owner@example.com",
                                              "--archive", self.archive, "--sha256", self.sha256)
                        self.assertEqual(rc, 1)
                        self.assertIn("历史问题版本", err)
            docker.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_archive_audit_detects_embedded_addresses_without_returning_values(self):
        host = "private-supplier.example.invalid"
        prefix = b"x" * (1024 * 1024 - 5)
        archive, _ = self.local_archive({
            "release/compose.yaml": "services: {}\n",
            "release/bin/server": prefix + host.upper().encode(),
            "release/frontend.js": host.replace(".", r"\.").encode(),
            "release/bin/encoded": host.encode("utf-16-le"),
        })
        inventory = self.base / "private-hosts"
        inventory.write_text(host + "\n")
        self.assertEqual(audit_archive.audit(archive, inventory), {
            "files_scanned": 4, "files_with_inventory_matches": 3,
        })
        self.assertEqual(audit_archive.audit(self.archive, inventory), {
            "files_scanned": 1, "files_with_inventory_matches": 0,
        })

    def test_historical_install_marker_blocks_deploy_even_with_verification(self):
        self.prepare()
        original = {p.name: p.read_bytes() for p in self.target.iterdir()}
        with patch.object(deploy, "BLOCKED_ARCHIVE_SHA256", {self.sha256}):
            with patch.object(deploy, "docker_environment") as docker:
                with patch.object(deploy.subprocess, "run") as run, patch.object(deploy, "health", return_value="health"):
                    rc, _, err = self.cli("deploy")
                    self.assertEqual(rc, 1)
                    self.assertIn("历史问题版本", err)
                    docker.assert_not_called()
                    run.assert_not_called()
                    rc, out, err = self.cli("status")
                    self.assertEqual(rc, 0, err)
                    self.assertIn("历史问题版本", err)
                    self.assertTrue(json.loads(out)["local_archive_verified"])
                    self.assertEqual(run.call_args.args[0][-1], "ps")
        self.assertEqual({p.name: p.read_bytes() for p in self.target.iterdir()}, original)

    def test_legacy_site_status_preserves_files_and_does_not_restart(self):
        self.prepare()
        path = self.target / deploy.MARKER
        legacy = json.loads(path.read_text())
        del legacy["local_archive_verified"]
        path.write_text(json.dumps(legacy))
        original = {p.name: p.read_bytes() for p in self.target.iterdir()}
        with patch.object(deploy, "docker_environment") as docker:
            with patch.object(deploy.subprocess, "run") as run, patch.object(deploy, "health", return_value="health"):
                rc, _, err = self.cli("deploy", "--archive", self.archive, "--sha256", self.sha256)
                self.assertEqual(rc, 1)
                self.assertIn("旧版技能", err)
                docker.assert_not_called()
                run.assert_not_called()
                rc, out, err = self.cli("status")
                self.assertEqual(rc, 0, err)
                self.assertIn("旧版技能", err)
                self.assertFalse(json.loads(out)["local_archive_verified"])
                self.assertEqual(run.call_args.args[0][-1], "ps")
        self.assertEqual(self.cli("prepare")[0], 0)
        self.assertEqual({p.name: p.read_bytes() for p in self.target.iterdir()}, original)

    def test_custom_cli_rejects_ambiguous_or_incomplete_archive(self):
        for files in (
            {"backend192/compose.yaml": "services: {}", "another/root.txt": "extra"},
            {"backend192/README.md": "no compose file"},
            {"backend192/compose.yaml": "services: {}", "backend192/../../escaped.txt": "bad"},
        ):
            with self.subTest(files=files):
                archive, sha256 = self.local_archive(files)
                rc, _, _ = self.cli("prepare", "--admin-email", "owner@example.com",
                                    "--archive", archive, "--sha256", sha256)
                self.assertEqual(rc, 1)
                self.assertFalse(self.target.exists())
                self.assertFalse((self.base / "escaped.txt").exists())

    def test_explicit_archives_cannot_replace_or_bypass_existing_verification(self):
        custom, sha256 = self.local_archive({"backend192/compose.yaml": "services: {}\n"})
        self.prepare()
        original = {p.name: p.read_bytes() for p in self.target.iterdir()}
        with self.assertRaisesRegex(ValueError, "其他发行版本"):
            deploy.prepare(self.target, None, None, None, custom, sha256)
        self.archive.write_text("malformed")
        with self.assertRaisesRegex(ValueError, "SHA-256 不匹配"):
            self.prepare()
        self.assertEqual({p.name: p.read_bytes() for p in self.target.iterdir()}, original)

        self.target = self.base / "new"
        rc, out, err = self.cli("prepare", "--admin-email", "owner@example.com",
                                "--archive", custom, "--sha256", sha256)
        self.assertEqual(rc, 0, err)
        original = {p.name: p.read_bytes() for p in self.target.iterdir()}
        custom.write_text("malformed")
        for args in (["--archive", custom, "--sha256", sha256], ["--archive", self.archive]):
            with self.subTest(args=args):
                self.assertEqual(self.cli("prepare", *args)[0], 1)
                self.assertEqual({p.name: p.read_bytes() for p in self.target.iterdir()}, original)

    def test_arm_engine_is_not_reported_supported(self):
        with patch.object(deploy.shutil, "which", return_value="/test/docker"):
            with patch.object(deploy.subprocess, "run") as run:
                run.return_value.stdout = "linux/aarch64\n"
                with self.assertRaises(ValueError):
                    deploy.docker_environment()


class CredentialToolsTests(unittest.TestCase):
    def test_retired_onboard_entry_cannot_provision_all_groups(self):
        import runpy

        with self.assertRaisesRegex(SystemExit, "全量开户入口已停用"):
            runpy.run_path(str(SCRIPTS / "onboard.py"), run_name="__main__")

    def test_redirect_is_rejected(self):
        self.assertIsNone(onboard.NoRedirect().redirect_request(
            None, None, 302, "Found", {}, "https://other.example/"))


if __name__ == "__main__":
    unittest.main()
