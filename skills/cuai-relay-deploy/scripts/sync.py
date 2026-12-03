#!/usr/bin/env python3
"""Synchronize an authorized CUAI purchaser catalog into a downstream relay."""
import argparse
import copy
import datetime as dt
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

from deploy import read_env, base_url
from onboard import NoRedirect, save_private, BASE

SUPPORTED = {"openai", "anthropic", "gemini"}
MONEY_FIELDS = ("input_price", "output_price", "cache_read_price", "cache_write_price",
                "cache_write_1h_price", "image_input_price", "image_output_price", "per_request_price")


class Client:
    def __init__(self, url, token=None):
        self.url = url.rstrip("/")
        self.token = token
        self.opener = urllib.request.build_opener(NoRedirect())

    def call(self, method, path, payload=None, idem=None):
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        data = None
        if payload is not None:
            data = json.dumps(payload, allow_nan=False).encode()
            headers["Content-Type"] = "application/json"
        if idem:
            headers["Idempotency-Key"] = idem
        if path.startswith("/api/user/"):
            headers["Origin"] = BASE
        request = urllib.request.Request(self.url + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=30) as response:
                result = json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404 and self.url == BASE:
                raise RuntimeError("CUAI 同步接口尚未部署；不能用模型 Key 或模拟价格替代。") from None
            raise RuntimeError("{} {}: HTTP {}".format(method, path.split("?")[0], error.code)) from None
        if result.get("code") != 0:
            raise RuntimeError("{} {} 未成功".format(method, path.split("?")[0]))
        return result["data"]

    def all(self, path):
        result = []
        page = 1
        while True:
            data = self.call("GET", path + "?page={}&page_size=1000".format(page))
            result.extend(data["items"])
            if page >= data["pages"]:
                return result
            page += 1


def authorize(target, session_file, days, readonly=False):
    session = json.loads(session_file.read_text())
    marker = json.loads((target / ".cuai-install.json").read_text())
    client = Client(BASE, session["access_token"])
    route = "/api/user/relay/authorizations" if session.get("kind") == "browser" else "/api/v1/relay/authorizations"
    auth = client.call("POST", route, {
        "name": marker["project_name"], "manage_keys": not readonly, "expires_in_days": days,
    })
    save_private(target / ".cuai-sync-authorization.json", auth)
    return {"authorization_id": auth["id"], "expires_at": auth["expires_at"],
            "private_file": str(target / ".cuai-sync-authorization.json")}


def checked_catalog(snapshot, expected_user=None):
    if snapshot["schema_version"] != 1 or snapshot["complete"] is not True or snapshot["currency"] != "USD":
        raise ValueError("需要完整的 USD v1 采购账号快照。")
    if expected_user is not None and snapshot["user_id"] != expected_user:
        raise ValueError("快照属于另一个 CUAI 账号。")
    seen = set()
    for group in snapshot["groups"]:
        if group["id"] in seen:
            raise ValueError("重复号池 ID。")
        seen.add(group["id"])
        names = set()
        for model in group["models"]:
            if model["name"] in names:
                raise ValueError("重复模型。")
            names.add(model["name"])
            card = model["pricing"]
            if card["models"] != [model["name"]]:
                raise ValueError("模型与价卡不匹配。")
            for record in price_records(card):
                for field in MONEY_FIELDS:
                    value = record.get(field)
                    if value is not None and (not isinstance(value, (float, int)) or not math.isfinite(value) or value < 0):
                        raise ValueError("价卡金额无效。")
    return snapshot


def price_records(card):
    # Go serializes an unconfigured interval slice as JSON null.
    intervals = card["intervals"]
    return [card] + ([] if intervals is None else intervals)


def clock_seconds(raw):
    values = [int(v) for v in raw.split(":")]
    if len(values) == 2:
        values.append(0)
    if len(values) != 3 or not 0 <= values[0] <= 23 or not all(0 <= n <= 59 for n in values[1:]):
        raise ValueError("无效的计费时间。")
    return values[0] * 3600 + values[1] * 60 + values[2]


def active_multiplier(schedule, at):
    if schedule is None or not schedule["periods"]:
        return 1.
    local = at.astimezone(ZoneInfo(schedule["timezone"]))
    if schedule.get("weekdays_only", False) and local.weekday() >= 5:
        return 1.
    second = local.hour * 3600 + local.minute * 60 + local.second
    for period in schedule["periods"]:
        start = clock_seconds(period["start_time"])
        end = clock_seconds(period["end_time"]) or 86400
        if start <= second < end:
            value = period["multiplier"]
            if not math.isfinite(value) or value < 0:
                raise ValueError("无效的时段倍率。")
            return value
    return 1.


def materialize(group, at):
    cards = []
    for model in group["models"]:
        card = copy.deepcopy(model["pricing"])
        multiplier = active_multiplier(card.pop("time_pricing", None), at)
        if group["peak_enabled"] and card["billing_mode"] in ("", "token"):
            peak = {"timezone": group["peak_timezone"], "periods": [{
                "start_time": group["peak_start"], "end_time": group["peak_end"],
                "multiplier": group["peak_multiplier"],
            }]}
            multiplier *= active_multiplier(peak, at)
        for record in price_records(card):
            for field in MONEY_FIELDS:
                if record.get(field) is not None:
                    record[field] *= multiplier
        cards.append(card)
    return cards


def local_client(target):
    env = read_env(target)
    client = Client(os.environ.get("CUAI_LOCAL_URL", base_url(env)))
    session = client.call("POST", "/api/v1/auth/login", {"email": env["ADMIN_EMAIL"], "password": env["ADMIN_PASSWORD"]})
    if session.get("requires_2fa"):
        raise RuntimeError("本地管理员启用了二次验证，请为同步服务配置受限管理凭据。")
    client.token = session["access_token"]
    return client


def import_snapshot(target, snapshot, key_data, local, at):
    state_file = target / ".cuai-sync-state.json"
    state = {"user_id": snapshot["user_id"], "groups": {}, "last_success": None}
    if state_file.exists():
        state = json.loads(state_file.read_text())
    checked_catalog(snapshot, state["user_id"])
    if key_data["user_id"] != state["user_id"]:
        raise ValueError("Key 清单属于其他账号。")
    keys = {k["group_id"]: k for k in key_data["keys"]}
    for source in snapshot["groups"]:
        if source["platform"] in SUPPORTED and source["id"] not in keys:
            raise ValueError("号池在获取快照后发生变更，请重新同步。")
    groups = local.all("/api/v1/admin/groups")
    accounts = local.all("/api/v1/admin/accounts")
    groups_by_id = {g["id"]: g for g in groups}
    accounts_by_id = {a["id"]: a for a in accounts}
    current = set()
    changed = 0
    unsupported = []
    for source in snapshot["groups"]:
        gid = source["id"]
        if source["platform"] not in SUPPORTED:
            unsupported.append(gid)
            continue
        current.add(str(gid))
        link = state["groups"].get(str(gid))
        key = keys[gid]
        if key["status"] != "active" or (key["expires_at"] is not None and dt.datetime.fromisoformat(key["expires_at"].replace("Z", "+00:00")) <= at):
            current.remove(str(gid))
            continue
        name = "CUAI-{}-{}".format(state["user_id"], gid)
        cards = materialize(source, at)
        if link is None:
            matching = [g for g in groups if g["name"] == name]
            if len(matching) > 1:
                raise ValueError("本地号池名称冲突。")
            if matching:
                group = matching[0]
            else:
                group = local.call("POST", "/api/v1/admin/groups", {
                    "name": name, "description": source["name"], "platform": source["platform"],
                    "rate_multiplier": 1, "subscription_type": "standard",
                    "long_context_pricing_enabled": source["long_context_pricing_enabled"], "model_pricing": cards,
                    "allow_image_generation": source["allow_image_generation"], "image_count_billing": source["image_count_billing"],
                }, "relay-create-group-" + name)
                groups.append(group)
            groups_by_id[group["id"]] = group
            link = {"group_id": group["id"], "account_id": None, "disabled_by_sync": False}
            state["groups"][str(gid)] = link
            save_private(state_file, state)
        group = groups_by_id[link["group_id"]]
        if group["platform"] != source["platform"]:
            raise ValueError("本地号池协议与源号池不一致，需要显式迁移。")
        signature = hashlib.sha256(json.dumps({
            "cards": cards, "key_id": key["key_id"], "key_hash": hashlib.sha256(key["key"].encode()).hexdigest(),
            "name": source["name"],
            "long_context": source["long_context_pricing_enabled"],
            "allow_images": source["allow_image_generation"], "image_count": source["image_count_billing"],
        }, sort_keys=True, allow_nan=False).encode()).hexdigest()
        if link.get("applied_signature") == signature and not link["disabled_by_sync"] and link["account_id"] in accounts_by_id:
            continue
        credential = {"base_url": BASE, "api_key": key["key"]}
        cost_meta = {
            "source": "cuai", "source_base_url": BASE,
            "key_fingerprint": hashlib.sha256(key["key"].encode()).hexdigest(),
            "catalog_revision": snapshot["revision"], "verified_at": snapshot["generated_at"],
        }
        extra = {
            "cuai_models": [m["name"] for m in source["models"]],
            "cuai_upstream_cost_pricing": cards, "cuai_upstream_cost_metadata": cost_meta,
            "cuai_relay_source": {"user_id": state["user_id"], "group_id": gid},
        }
        if link["account_id"] is None:
            matching = [a for a in accounts if a["name"] == name]
            if len(matching) > 1:
                raise ValueError("本地连接名称冲突。")
            if matching:
                account = matching[0]
            else:
                account = local.call("POST", "/api/v1/admin/accounts", {
                    "name": name, "platform": source["platform"], "type": "apikey",
                    "credentials": credential, "extra": extra, "group_ids": [group["id"]],
                    "concurrency": 1, "priority": 1,
                }, "relay-create-account-" + name)
                accounts.append(account)
            accounts_by_id[account["id"]] = account
            link["account_id"] = account["id"]
            save_private(state_file, state)
        account = accounts_by_id[link["account_id"]]
        owner = account.get("extra", {}).get("cuai_relay_source")
        if owner is not None and owner != extra["cuai_relay_source"]:
            raise ValueError("本地连接属于另一同步源。")
        # Read the existing object and merge runtime metadata; never replace
        # local sale coefficients, independent media rates or operator limits.
        merged_extra = dict(account.get("extra") or {})
        merged_extra.update(extra)
        account_update = {"name": account["name"], "credentials": credential, "extra": merged_extra}
        group_update = {"name": group["name"], "long_context_pricing_enabled": source["long_context_pricing_enabled"],
                        "allow_image_generation": source["allow_image_generation"], "image_count_billing": source["image_count_billing"],
                        "model_allowlist": {"enabled": bool(cards), "models": [m["name"] for m in source["models"]]}}
        if not cards:
            account_update["status"] = "inactive"
            link["disabled_by_sync"] = True
        elif link["disabled_by_sync"]:
            account_update["status"] = "active"
            link["disabled_by_sync"] = False
        local.call("PUT", "/api/v1/admin/accounts/" + str(account["id"]), account_update)
        local.call("PUT", "/api/v1/relay/groups/" + str(group["id"]) + "/pricing", {
            "name": source["name"], "revision": snapshot["revision"], "prices": cards,
        })
        local.call("PUT", "/api/v1/admin/groups/" + str(group["id"]), group_update)
        link["source_name"] = source["name"]
        link["revision"] = snapshot["revision"]
        link["applied_signature"] = signature
        save_private(state_file, state)
        changed += 1
    for gid, link in state["groups"].items():
        if gid in current:
            continue
        account = accounts_by_id[link["account_id"]] if link["account_id"] is not None else None
        if account is not None and not link["disabled_by_sync"]:
            local.call("PUT", "/api/v1/admin/accounts/" + str(account["id"]), {"name": account["name"], "status": "inactive"})
            link["disabled_by_sync"] = True
            save_private(state_file, state)
    state["last_success"] = at.isoformat()
    state["revision"] = snapshot["revision"]
    save_private(state_file, state)
    return {"updated_groups": changed, "unsupported_groups": unsupported, "revision": snapshot["revision"],
            "last_success": state["last_success"], "real_model_call_verified": False}


def synchronize(target):
    with (target / ".cuai-sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        auth = json.loads((target / ".cuai-sync-authorization.json").read_text())
        client = Client(BASE, auth["token"])
        snapshot = checked_catalog(client.call("GET", "/api/v1/relay/catalog"))
        keys = client.call("POST", "/api/v1/relay/keys/reconcile", {})
        return import_snapshot(target, snapshot, keys, local_client(target), dt.datetime.now(dt.timezone.utc))


def install_service(target, interval):
    if os.geteuid() != 0 or not shutil.which("systemctl"):
        raise RuntimeError("后台自动同步需要在 Linux 主机以 root 运行 install-service；不会自动提权。")
    if not (target / ".cuai-sync-authorization.json").is_file():
        raise RuntimeError("请先完成 authorize 和 once，再安装后台服务。")
    runtime = target / ".cuai-sync-runtime"
    scripts = runtime / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for name in ["sync.py", "onboard.py", "deploy.py"]:
        shutil.copy2(Path(__file__).parent / name, scripts / name)
    (runtime / "references").mkdir(exist_ok=True)
    shutil.copy2(Path(__file__).parent.parent / "references/release.json", runtime / "references/release.json")
    name = "cuai-sync-" + hashlib.sha256(str(target).encode()).hexdigest()[:12]
    # systemd uses its own argument parsing, so quote paths as JSON strings.
    command = " ".join(json.dumps(v) for v in [sys.executable, str(scripts / "sync.py"), "watch", "--target", str(target), "--interval", str(interval)])
    unit = (
        "[Unit]\nDescription=CUAI authorized pool and price synchronization\nAfter=network-online.target\n"
        "[Service]\nType=simple\nExecStart=" + command + "\nRestart=on-failure\nRestartSec=30\n"
        "NoNewPrivileges=true\nPrivateTmp=true\nUMask=0077\nEnvironment=PYTHONUNBUFFERED=1\n"
        "[Install]\nWantedBy=multi-user.target\n"
    )
    path = Path("/etc/systemd/system") / (name + ".service")
    if path.exists() and path.read_text() != unit:
        raise RuntimeError("已有同名但内容不同的系统服务，请先核对。")
    path.write_text(unit)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "--now", name + ".service"], check=True)
    return {"service": name + ".service", "interval_seconds": interval}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["authorize", "once", "watch", "install-service"])
    p.add_argument("--target", required=True, type=Path)
    p.add_argument("--session-file", type=Path)
    p.add_argument("--days", type=int, default=365)
    p.add_argument("--interval", type=int, default=60)
    a = p.parse_args()
    target = a.target.expanduser().resolve()
    if a.interval < 10 or a.interval > 3600:
        p.error("--interval must be between 10 and 3600 seconds")
    if a.action == "authorize" and a.session_file is None:
        p.error("authorize requires --session-file")
    while True:
        try:
            if a.action == "authorize":
                result = authorize(target, a.session_file, a.days)
            elif a.action == "install-service":
                result = install_service(target, a.interval)
            else:
                result = synchronize(target)
            print(json.dumps(result, ensure_ascii=False), flush=True)
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
            print("同步未完成：" + str(error), file=sys.stderr, flush=True)
            if a.action != "watch":
                return 1
        if a.action != "watch":
            return 0
        time.sleep(a.interval)


if __name__ == "__main__":
    raise SystemExit(main())
