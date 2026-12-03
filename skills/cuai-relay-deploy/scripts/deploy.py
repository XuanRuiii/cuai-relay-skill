#!/usr/bin/env python3
"""Prepare and deploy the checksum-pinned CUAI relay distribution."""
import argparse
import hashlib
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
import urllib.request
import zipfile

RELEASE = Path(__file__).resolve().parent.parent / "references/release.json"
MARKER = ".cuai-install.json"
DEPLOY_ENV = ("ADMIN_EMAIL", "ADMIN_PASSWORD", "POSTGRES_PASSWORD", "JWT_SECRET",
              "TOTP_ENCRYPTION_KEY", "PORT", "BIND_HOST")


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def verify(path, release):
    path = Path(path).expanduser().resolve()
    if digest(path) != release["sha256"]:
        raise ValueError("发行包 SHA-256 不匹配，未安装或启动。")
    return path


def download(release, parent):
    cache = parent / ".cuai-downloads"
    cache.mkdir(parents=True, exist_ok=True)
    dest = cache / release["archive"]
    if dest.exists():
        return verify(dest, release)
    with tempfile.TemporaryDirectory(dir=cache) as temporary:
        folder = Path(temporary)
        package = folder / release["archive"]
        print("正在下载固定版本发行包……", file=sys.stderr, flush=True)
        url = "https://github.com/{}/releases/download/{}/{}".format(
            release["repository"], release["tag"], release["archive"])
        with urllib.request.urlopen(url, timeout=60) as source, package.open("wb") as output:
            shutil.copyfileobj(source, output)
        verify(package, release)
        package.rename(dest)
    return dest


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


def prepare(target, email, port, bind, release=None, archive=None, sha256=None):
    existing = target.exists()
    if sha256 is not None:
        if archive is None or not re.fullmatch(r"[0-9A-Fa-f]{64}", sha256):
            raise ValueError("--sha256 需要同时指定 --archive，并提供 64 位十六进制校验值。")
        release = {"sha256": sha256.lower()}
    elif release is None and (archive is not None or not existing):
        release = json.loads(RELEASE.read_text())
    if existing:
        if not (target / MARKER).is_file():
            raise ValueError("目标目录已存在且不属于本技能，请使用新的目录。")
        marker, values = installed(target, release["sha256"] if archive is not None else None)
        if archive is not None:
            verify(archive, release)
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
    if archive:
        package = verify(archive, release)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        package = download(release, target.parent)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".cuai-prepare-", dir=target.parent) as tmp:
        folder = Path(tmp) / "site"
        folder.mkdir()
        seen = set()
        with zipfile.ZipFile(package) as z:
            if sha256 is None:
                root = release["archive_root"]
            else:
                roots = {name.partition("/")[0] for name in z.namelist()}
                if len(roots) != 1 or roots.intersection({"", ".", ".."}):
                    raise ValueError("本地发行包须包含单一根目录。")
                root = roots.pop()
            prefix = root + "/"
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
        marker = {"release_sha256": release["sha256"], "project_name": "cuai-" + slug + "-" + suffix}
        (folder / MARKER).write_text(json.dumps(marker, indent=2) + "\n")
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
    p.add_argument("action", choices=["doctor", "prepare", "deploy", "status"])
    p.add_argument("--target", type=Path, default=Path.cwd() / "cuai-relay")
    p.add_argument("--admin-email")
    p.add_argument("--archive", type=Path, help="local ZIP on the deployment host")
    p.add_argument("--sha256", help="expected SHA-256 of a custom --archive")
    p.add_argument("--port", type=int)
    p.add_argument("--bind")
    p.add_argument("--health-timeout", type=int, default=120)
    a = p.parse_args()
    if a.health_timeout < 1:
        p.error("--health-timeout must be positive")
    if a.action in {"doctor", "status"} and (a.archive is not None or a.sha256 is not None):
        p.error("--archive and --sha256 are supported only by prepare and deploy")
    try:
        if a.action == "doctor":
            print(json.dumps({"docker_engine": docker_environment(), "compose": "available"}))
            return 0
        target = a.target.expanduser().resolve()
        if a.action in {"deploy", "status"}:
            docker_environment()
        if a.action == "status":
            marker, values = installed(target)
        else:
            marker, values = prepare(target, a.admin_email, a.port, a.bind,
                                     archive=a.archive, sha256=a.sha256)
        result = {"target": str(target), "private_credentials_file": str(target / ".env"),
                  "login_url": base_url(values), "admin_email": values["ADMIN_EMAIL"],
                  "release_sha256": marker["release_sha256"],
                  "real_model_call_verified": False, "containers_started": False}
        if a.action == "deploy":
            subprocess.run(compose(target, marker) + ["config", "--quiet"], check=True)
            subprocess.run(compose(target, marker) + ["up", "-d", "--build"], check=True)
            result.update(containers_started=True, health_url=health(values, a.health_timeout))
        elif a.action == "status":
            subprocess.run(compose(target, marker) + ["ps"], check=True)
            result["health_url"] = health(values, 1)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        print("配置失败：" + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
