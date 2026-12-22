#!/usr/bin/env python3
"""Download, verify, and deploy the CUAI relay distribution."""
import argparse
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
from urllib.parse import urlsplit
import urllib.request
import zipfile

MARKER = ".cuai-install.json"
RELEASE_DOWNLOAD = "https://github.com/XuanRuiii/cuai-relay-skill/releases/download"
# The release maintainer sets (tag, asset filename, SHA-256) after artifact review.
# The bound archive has the single root directory cuai-relay-2.3.0-cny1/.
OFFICIAL_RUNTIME = (
    "v1.5.0",
    "cuai-relay-2.3.0-cny1-linux-amd64.zip",
    "4615fcb263a95a9f833f5a5b2a49c269380193085bc2ad453995ae2614b41a8c",
)
RUNTIME_MAX_BYTES = 512 * 1024 * 1024
DEPLOY_ENV = ("ADMIN_EMAIL", "ADMIN_PASSWORD", "POSTGRES_PASSWORD", "JWT_SECRET",
              "TOTP_ENCRYPTION_KEY", "PORT", "BIND_HOST")
LEGACY_ARCHIVE_NOTICE = "此站由旧版技能准备，安装记录缺少新版发行包校验标记。请先核查原发行包，再另行处理迁移。"
BLOCKED_ARCHIVE_NOTICE = "此发行包属于已识别的历史问题版本，禁止安装或启动。请核查原发行包并另行处理迁移。"
BLOCKED_ARCHIVE_SHA256 = frozenset({
    "1a4c1db65dc8d91fa4e9701d2941c8d66ad371888d86899ca78af043e89e1088",  # 2.0.0
    "1d942bd304bdc9f8e053f8bfb53ef99bed6bd368299658f0265072861d9eff4c",  # 2.0.0-docs1
    "bca8f701b674a30500ab2ee96e865959dc58aebf0a06befb1ef673ddbcf55fbe",  # 2.0.0-comments1
    "91d428cab6f7b59ca25210539e0d8655d280992b83ffd99c3238eb567c268ea5",  # 2.1.0-rc1
    "f799e2e0509420d67b895d8150c240af28f0a5f3e3dd4b9b4285aa5cd795ddfb",  # 2.1.0-rc2 local candidate
})


class RuntimeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlsplit(newurl)
        if (parts.scheme != "https" or parts.hostname not in {
            "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com",
        } or parts.username is not None or parts.port not in (None, 443)):
            raise RuntimeError("官方运行包下载被重定向到非 GitHub 下载地址。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_runtime(directory):
    if OFFICIAL_RUNTIME is None:
        raise RuntimeError("当前 Skill 尚未绑定通过审查的 CUAI 运行包，自动部署暂不可用。")
    tag, filename, expected = OFFICIAL_RUNTIME
    if expected in BLOCKED_ARCHIVE_SHA256:
        raise ValueError(BLOCKED_ARCHIVE_NOTICE)
    url = f"{RELEASE_DOWNLOAD}/{tag}/{filename}"
    archive = directory / filename
    try:
        with urllib.request.build_opener(RuntimeRedirect()).open(url, timeout=30) as response:
            with archive.open("xb") as output:
                size = 0
                for block in iter(lambda: response.read(1024 * 1024), b""):
                    size += len(block)
                    if size > RUNTIME_MAX_BYTES:
                        raise ValueError("官方运行包超过下载大小限制。")
                    output.write(block)
    except urllib.error.HTTPError as error:
        error.close()
        raise RuntimeError(f"官方运行包下载失败（HTTP {error.code}）。") from None
    except (urllib.error.URLError, TimeoutError, http.client.HTTPException):
        raise RuntimeError("官方运行包下载中断，请检查到 GitHub 的网络后重试。") from None
    return archive, expected


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def verify(path, sha256):
    path = Path(path).expanduser().resolve()
    if digest(path) != sha256:
        raise ValueError("发行包 SHA-256 不匹配，未安装或启动。")
    if sha256 in BLOCKED_ARCHIVE_SHA256:
        raise ValueError(BLOCKED_ARCHIVE_NOTICE)
    return path


def read_env(target, required=DEPLOY_ENV):
    values = dict(line.split("=", 1) for line in (target / ".env").read_text().splitlines()
                  if line and not line.startswith("#") and "=" in line)
    missing = [key for key in required if not values.get(key)]
    if missing:
        raise ValueError("现有 .env 缺少配置项 " + ", ".join(missing))
    return values


def installed(target, expected_sha256=None):
    marker = json.loads((target / MARKER).read_text())
    if (not isinstance(marker, dict)
            or not re.fullmatch(r"[0-9a-f]{64}", str(marker.get("release_sha256", "")))
            or not re.fullmatch(r"cuai-[a-z0-9-]+-[0-9a-f]{8}", str(marker.get("project_name", "")))
            or not (target / "compose.yaml").is_file()):
        raise ValueError("现有安装标记或部署文件无效。")
    if expected_sha256 is not None and marker["release_sha256"] != expected_sha256:
        raise ValueError("现有目录属于其他发行版本，不能直接覆盖升级。")
    return marker, read_env(target)


def prepare(target, email, port, bind, archive=None, sha256=None):
    if archive is not None or sha256 is not None:
        if archive is None or sha256 is None or not re.fullmatch(r"[0-9A-Fa-f]{64}", sha256):
            raise ValueError("请同时提供本地 --archive 和 64 位十六进制 --sha256。")
        sha256 = sha256.lower()
    if target.exists():
        if not (target / MARKER).is_file():
            raise ValueError("目标目录已存在且不属于本技能，请使用新的目录。")
        marker, values = installed(target, sha256)
        if archive is not None:
            verify(archive, sha256)
        for arg, key in [(email, "ADMIN_EMAIL"), (port, "PORT"), (bind, "BIND_HOST")]:
            if arg is not None and str(arg) != values[key]:
                raise ValueError("参数与现有配置不同；脚本不会覆盖账号或监听配置。")
        return marker, values
    if not email or "@" not in email or any(c.isspace() for c in email) or "=" in email:
        raise ValueError("首次配置需要有效的 --admin-email。")
    port = 8080 if port is None else port
    bind = "127.0.0.1" if bind is None else bind
    if not 1 <= port <= 65535 or ipaddress.ip_address(bind).version != 4:
        raise ValueError("需要有效端口和 IPv4 监听地址。")
    if archive is not None:
        return prepare_new(target, email, port, bind, archive, sha256)
    with tempfile.TemporaryDirectory(prefix="cuai-runtime-") as tmp:
        archive, sha256 = download_runtime(Path(tmp))
        return prepare_new(target, email, port, bind, archive, sha256)


def prepare_new(target, email, port, bind, archive, sha256):
    package = verify(archive, sha256)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".cuai-prepare-", dir=target.parent) as tmp:
        folder = Path(tmp) / "site"
        folder.mkdir()
        seen = set()
        with zipfile.ZipFile(package) as z:
            roots = {name.partition("/")[0] for name in z.namelist()}
            if len(roots) != 1 or roots.intersection({"", ".", ".."}):
                raise ValueError("本地发行包须包含单一根目录。")
            prefix = roots.pop() + "/"
            if prefix + "compose.yaml" not in z.namelist():
                raise ValueError("发行包根目录缺少 compose.yaml。")
            for entry in z.infolist():
                path = PurePosixPath(entry.filename)
                if (not entry.filename.startswith(prefix) or path.is_absolute()
                        or ".." in path.parts or "\\" in entry.filename
                        or stat.S_ISLNK(entry.external_attr >> 16) or entry.filename in seen):
                    raise ValueError("发行包包含不支持的路径或重复条目。")
                seen.add(entry.filename)
                relative = entry.filename[len(prefix):]
                if not relative:
                    continue
                dest = folder.joinpath(*PurePosixPath(relative).parts)
                if entry.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                with z.open(entry) as source, dest.open("xb") as output:
                    shutil.copyfileobj(source, output)
                dest.chmod(0o755 if (entry.external_attr >> 16) & 0o111 else 0o644)
        values = {
            "BIND_HOST": bind, "PORT": str(port), "ADMIN_EMAIL": email,
            "ADMIN_PASSWORD": secrets.token_urlsafe(24),
            "POSTGRES_PASSWORD": secrets.token_urlsafe(32),
            "JWT_SECRET": secrets.token_hex(32), "TOTP_ENCRYPTION_KEY": secrets.token_hex(32),
            "TZ": "Asia/Shanghai",
        }
        with open(folder / ".env", "x", opener=lambda p, f: os.open(p, f, 0o600)) as output:
            output.write("# Private site configuration; do not commit or share.\n")
            output.writelines(k + "=" + v + "\n" for k, v in values.items())
        slug = re.sub(r"[^a-z0-9]+", "-", target.name.lower()).strip("-")[:30] or "relay"
        suffix = hashlib.sha256(str(target).encode()).hexdigest()[:8]
        marker = {"release_sha256": sha256, "project_name": "cuai-" + slug + "-" + suffix,
                  "local_archive_verified": True}
        (folder / MARKER).write_text(json.dumps(marker, indent=2) + "\n")
        (folder / "cuai-relay-pools.json").write_text(json.dumps({
            "mode": "all_authorized", "excluded": [], "price_modes": {},
        }, indent=2) + "\n")
        folder.rename(target)
    return marker, values


def docker_environment():
    if not shutil.which("docker"):
        raise ValueError("目标主机没有 Docker，请先安装 Docker Engine 和 Compose 插件。")
    subprocess.run(["docker", "compose", "version"], check=True, stdout=subprocess.DEVNULL)
    info = subprocess.run(["docker", "info", "--format", "{{.OSType}}/{{.Architecture}}"],
                          check=True, text=True, stdout=subprocess.PIPE).stdout.strip()
    if info not in {"linux/amd64", "linux/x86_64"}:
        raise ValueError("需要 Linux amd64 Docker Engine；当前为 " + info)
    return info


def compose(target, marker):
    return ["docker", "compose", "--project-directory", str(target), "--env-file",
            str(target / ".env"), "-f", str(target / "compose.yaml"),
            "--project-name", marker["project_name"]]


def base_url(values):
    host = "127.0.0.1" if values["BIND_HOST"] == "0.0.0.0" else values["BIND_HOST"]
    return "http://" + host + ":" + values["PORT"]


def health(values, timeout):
    url = base_url(values) + "/health"
    end = time.monotonic() + timeout
    while True:
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                if response.status == 200 and json.load(response).get("status") == "ok":
                    return url
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            pass
        if time.monotonic() >= end:
            raise RuntimeError("健康检查失败；容器和数据已保留，请检查 compose ps 与 logs。")
        time.sleep(min(2, max(0, end - time.monotonic())))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["doctor", "prepare", "deploy", "setup", "status"])
    p.add_argument("--target", type=Path, default=Path.cwd() / "cuai-relay")
    p.add_argument("--admin-email")
    p.add_argument("--archive", type=Path, help="reviewed local ZIP on the deployment host")
    p.add_argument("--sha256", help="independently obtained expected SHA-256 of --archive")
    p.add_argument("--port", type=int)
    p.add_argument("--bind")
    p.add_argument("--health-timeout", type=int, default=120)
    p.add_argument("--session-file", type=Path, help="private CUAI login session file for setup")
    p.add_argument("--session-kind", choices=["browser", "native"])
    sync_options = p.add_mutually_exclusive_group()
    sync_options.add_argument("--auto-sync", dest="auto_sync", action="store_true", default=None,
                              help="enable 10-second systemd sync after setup (default)")
    sync_options.add_argument("--no-auto-sync", dest="auto_sync", action="store_false",
                              help="use an existing supervisor for sync.py watch instead of systemd")
    a = p.parse_args()
    if a.health_timeout < 1:
        p.error("--health-timeout must be positive")
    if a.action in {"doctor", "status"} and (a.archive is not None or a.sha256 is not None):
        p.error("--archive and --sha256 are supported only by prepare, deploy and setup")
    if a.action != "setup" and (a.session_file or a.session_kind or a.auto_sync is not None):
        p.error("--session-file, --session-kind and auto-sync options require setup")
    if a.action == "setup" and sys.version_info < (3, 9):
        p.error("setup 需要 Python 3.9 或更高版本")
    start = a.action in {"deploy", "setup"}
    try:
        if a.action == "doctor":
            print(json.dumps({"docker_engine": docker_environment(), "compose": "available"}))
            return 0
        target = a.target.expanduser().resolve()
        if a.action == "status":
            marker, values = installed(target)
        else:
            marker, values = prepare(target, a.admin_email, a.port, a.bind,
                                     archive=a.archive, sha256=a.sha256)
        result = {"target": str(target), "private_credentials_file": str(target / ".env"),
                  "login_url": base_url(values), "admin_email": values["ADMIN_EMAIL"],
                  "release_sha256": marker["release_sha256"],
                  "local_archive_verified": marker.get("local_archive_verified") is True,
                  "real_model_call_verified": False, "containers_started": False}
        notice = None
        if marker["release_sha256"] in BLOCKED_ARCHIVE_SHA256:
            notice = BLOCKED_ARCHIVE_NOTICE
        elif not result["local_archive_verified"]:
            notice = LEGACY_ARCHIVE_NOTICE
        if notice:
            if start:
                raise ValueError(notice)
            print(notice, file=sys.stderr)
        if start:
            docker_environment()
            subprocess.run(compose(target, marker) + ["config", "--quiet"], check=True)
            subprocess.run(compose(target, marker) + ["up", "-d", "--build"], check=True)
            result.update(containers_started=True, health_url=health(values, a.health_timeout))
        elif a.action == "status":
            docker_environment()
            subprocess.run(compose(target, marker) + ["ps"], check=True)
            result["health_url"] = health(values, 1)
        if a.action == "setup":
            from sync import catalog, connect, install_service

            print("本站已启动，管理入口 " + result["login_url"]
                  + "，凭据文件 " + result["private_credentials_file"], file=sys.stderr)
            try:
                result["sync"] = connect(target, a.session_file, 365, session_kind=a.session_kind)
                result["catalog"] = catalog(target)
                if a.auto_sync is not False:
                    result["auto_sync"] = install_service(target, 10)
                else:
                    result["auto_sync"] = {"installed": False, "requires_external_supervisor": True}
            except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
                raise RuntimeError("本站已保留，一键配置未完成。解决问题后重复运行 setup。原因：" + str(error)) from None
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        print("配置失败：" + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
