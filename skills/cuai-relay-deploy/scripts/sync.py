#!/usr/bin/env python3
"""Synchronize downstream-selected CUAI pools without importing CUAI prices."""
import argparse
import base64
import datetime as dt
import fcntl
from getpass import getpass
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
from urllib.parse import urlencode, urlsplit
import urllib.request

from deploy import BLOCKED_ARCHIVE_SHA256, MARKER, base_url, compose, installed, read_env
from onboard import NoRedirect, save_private, BASE

CATALOG_ROUTE = "/api/v2/relay/catalog"
KEYS_ROUTE = "/api/v2/relay/keys/reconcile"
USAGE_ROUTE = "/api/v2/relay/usage"
STATUS_ROUTE = "/api/v2/relay/status"
CATALOG_SETTING = "service_group_setting.catalog"
SELECTION = "cuai-relay-pools.json"
STATE = ".cuai-sync-state.json"
AUTHORIZATION = ".cuai-sync-authorization.json"
SYNCHRONIZATION_TOKEN = re.compile(r"cuai_sync_[0-9a-f]{64}")
MODEL_TOKEN = re.compile(r"[A-Za-z0-9._~-]+[0-9a-f]{64}")
POOL_ID = re.compile(r"svc_[0-9a-f]{24}")
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,127}")
REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,254}")
HOST_TEXT = re.compile(
    r"(?i)(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}(?![a-z0-9-])"
    r"|(?<![0-9])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9])"
)


def is_loopback(hostname):
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return hostname == "localhost"


class Client:
    def __init__(self, url, token=None):
        self.url = url.rstrip("/")
        self.token = token
        parts = urlsplit(self.url)
        handlers = [NoRedirect()]
        if parts.scheme == "http" and is_loopback(parts.hostname):
            handlers.append(urllib.request.ProxyHandler({}))
        self.opener = urllib.request.build_opener(*handlers)

    def status(self, path):
        request = urllib.request.Request(self.url + path, headers={"Accept": "application/json"})
        try:
            with self.opener.open(request, timeout=10) as response:
                return response.status
        except urllib.error.HTTPError as error:
            error.close()
            return error.code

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
            error.close()
            if error.code == 404 and self.url == BASE:
                raise RuntimeError("CUAI 同步接口尚未部署；不能用模型 Key 或模拟价格替代。") from None
            raise RuntimeError("{} {}: HTTP {}".format(method, path.split("?")[0], error.code)) from None
        if not isinstance(result, dict) or result.get("code") != 0:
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


def preflight(target, downstream_url=None):
    failures = []
    routes = [
        ("CUAI 主站", lambda: BASE, CATALOG_ROUTE),
        ("本站", lambda: downstream_url or local_url(target), STATUS_ROUTE),
    ]
    for name, url, path in routes:
        try:
            status = Client(url()).status(path)
        except (OSError, ValueError) as error:
            failures.append("{}探测失败（{}）".format(name, error))
            continue
        if status != 401:
            failures.append("{}同步接口未就绪（HTTP {}，预期 401）".format(name, status))
    if failures:
        raise RuntimeError("；".join(failures))
    return {"upstream_route": 401, "downstream_route": 401, "authenticated_sync_verified": False}


def authorize(target, session_file, days, readonly=False, session_kind=None, installation_name=None):
    if installation_name is None:
        marker = target / MARKER
        if not marker.is_file():
            raise RuntimeError("手工安装的站点需要提供稳定的 --installation-name。")
        installation_name = json.loads(marker.read_text())["project_name"]
    if session_file is not None:
        with session_file.open() as stream:
            mode = os.fstat(stream.fileno()).st_mode
            if not stat.S_ISREG(mode) or mode & 0o077:
                raise ValueError("短期会话必须保存在仅本人可读的普通文件中（例如 chmod 600）。")
            session = json.load(stream)
        kind = session_kind or session.get("kind", "native")
    else:
        if not sys.stdin.isatty():
            raise RuntimeError("需要 --session-file 或本人在交互式终端中私下输入短期登录令牌。")
        session = {"access_token": getpass("CUAI 短期登录令牌（不回显）：").strip()}
        kind = session_kind or "browser"
    if kind not in {"browser", "native"} or not valid_bearer(session["access_token"]):
        raise ValueError("需要有效的 CUAI 登录令牌与 browser/native 会话类型。")
    client = Client(BASE, session["access_token"])
    route = "/api/user/relay/authorizations" if kind == "browser" else "/api/v1/relay/authorizations"
    auth = client.call("POST", route, {
        "name": installation_name, "manage_keys": not readonly, "expires_in_days": days,
    })
    if not isinstance(auth["token"], str) or not SYNCHRONIZATION_TOKEN.fullmatch(auth["token"]):
        raise ValueError("CUAI 未返回格式正确的安装同步令牌。")
    contract_timestamp(auth["expires_at"])
    if not positive_id(auth["id"]):
        raise ValueError("CUAI 安装授权 ID 无效。")
    save_private(target / AUTHORIZATION, {
        "id": auth["id"], "token": auth["token"], "expires_at": auth["expires_at"],
    })
    return {"authorization_id": auth["id"], "expires_at": auth["expires_at"],
            "private_file": str(target / AUTHORIZATION)}


def positive_id(value):
    return type(value) is int and value > 0


def valid_pool_id(value):
    return isinstance(value, str) and POOL_ID.fullmatch(value) is not None


def valid_bearer(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._~+/=-]+", value) is not None


def contract_timestamp(value):
    if not isinstance(value, str):
        raise ValueError("CUAI 时间字段无效。")
    # Go emits RFC3339Nano, while Python 3.9 accepts 3 or 6 fractional digits.
    normalized = re.sub(
        r"\.([0-9]+)(?=Z$|[+-][0-9]{2}:[0-9]{2}$)",
        lambda match: "." + match[1][:6].ljust(6, "0"),
        value,
    )
    try:
        timestamp = dt.datetime.fromisoformat(normalized.removesuffix("Z") + "+00:00"
                                             if normalized.endswith("Z") else normalized)
    except ValueError:
        raise ValueError("CUAI 时间字段无效。") from None
    if timestamp.tzinfo is None:
        raise ValueError("CUAI 时间字段缺少时区。")
    return timestamp


def public_label(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 255
            or not value.isprintable()):
        raise ValueError("CUAI 目录包含无效的公开名称。")
    return value


def checked_catalog(snapshot):
    if (not isinstance(snapshot, dict)
            or snapshot.keys() != {"schema_version", "complete", "user_id", "revision", "groups"}
            or snapshot["schema_version"] != 2 or snapshot["complete"] is not True
            or not positive_id(snapshot["user_id"]) or not isinstance(snapshot["revision"], str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", snapshot["revision"])
            or not isinstance(snapshot["groups"], list)):
        raise ValueError("需要完整的 CUAI v2 公开目录。")
    seen = set()
    for group in snapshot["groups"]:
        if (not isinstance(group, dict) or group.keys() != {"id", "name", "platform", "models"}
                or not valid_pool_id(group["id"]) or group["id"] in seen
                or group["platform"] not in ("openai", "anthropic", "gemini")
                or not isinstance(group["models"], list)):
            raise ValueError("CUAI v2 目录的号池标识、字段或协议无效。")
        seen.add(group["id"])
        public_label(group["name"])
        names = set()
        for model in group["models"]:
            if not isinstance(model, dict) or model.keys() != {"name"}:
                raise ValueError("CUAI v2 目录只应提供公开模型名。")
            name = public_label(model["name"])
            if (not MODEL_NAME.fullmatch(name) or HOST_TEXT.search(name)
                    or "//" in name or "@" in name or name.lower() in names):
                raise ValueError("CUAI v2 目录的模型名无效或重复。")
            names.add(name.lower())
    return snapshot


def read_selection(target, state):
    path = target / SELECTION
    try:
        selection = json.loads(path.read_text())
    except FileNotFoundError:
        if state["groups"]:
            raise ValueError("已有同步号池，请先提供 cuai-relay-pools.json；使用空列表可明确停用全部。") from None
        return set()
    if (not isinstance(selection, dict) or selection.keys() != {"enabled"}
            or not isinstance(selection["enabled"], list)
            or any(not valid_pool_id(pool) for pool in selection["enabled"])
            or len(set(selection["enabled"])) != len(selection["enabled"])):
        raise ValueError("cuai-relay-pools.json 的 enabled 只接受不重复的 CUAI 公开号池 ID。")
    return set(selection["enabled"])


def relay_client(target):
    auth = json.loads((target / AUTHORIZATION).read_text())
    if not isinstance(auth["token"], str) or not SYNCHRONIZATION_TOKEN.fullmatch(auth["token"]):
        raise ValueError("本站保存的 CUAI 安装同步令牌无效，请重新授权。")
    return Client(BASE, auth["token"])


def catalog(target):
    snapshot = checked_catalog(relay_client(target).call("GET", CATALOG_ROUTE))
    return {"revision": snapshot["revision"], "groups": snapshot["groups"]}


def usage(target, pool_id, request_id=None, page=1):
    if (not valid_pool_id(pool_id) or not positive_id(page)
            or request_id is not None and (not isinstance(request_id, str)
                or not REQUEST_ID.fullmatch(request_id) or HOST_TEXT.search(request_id))):
        raise ValueError("CUAI 公开号池 ID、请求 ID 或页码无效。")
    query = {"group_id": pool_id, "page": page}
    if request_id is not None:
        query["request_id"] = request_id
    result = relay_client(target).call("GET", USAGE_ROUTE + "?" + urlencode(query))
    if not isinstance(result, dict) or result.get("currency") != "USD" or not isinstance(result.get("data"), list):
        raise ValueError("CUAI 未返回 USD 实扣账单。")
    records = []
    for row in result["data"]:
        if (not isinstance(row, dict) or not isinstance(row.get("request_id"), str)
                or row["request_id"] and (not REQUEST_ID.fullmatch(row["request_id"]) or HOST_TEXT.search(row["request_id"]))
                or type(row.get("actual_cost")) not in (int, float)
                or not math.isfinite(row["actual_cost"]) or row["actual_cost"] < 0):
            raise ValueError("CUAI 实扣账单包含无效的请求或金额。")
        contract_timestamp(row.get("created_at"))
        records.append({name: row[name] for name in ("request_id", "created_at", "actual_cost")})
    paging = {}
    for field in ("page", "page_size", "total"):
        if field in result:
            if type(result[field]) is not int or result[field] < 0:
                raise ValueError("CUAI 实扣账单的分页无效。")
            paging[field] = result[field]
    return {"currency": "USD", "data": records, **paging}


def local_url(target):
    override = os.environ.get("CUAI_LOCAL_URL")
    if override:
        return override
    return base_url(read_env(target, ("BIND_HOST", "PORT")))


def local_client(target):
    env = read_env(target, ("ADMIN_EMAIL", "ADMIN_PASSWORD"))
    origin = local_url(target)
    parts = urlsplit(origin)
    if (not parts.hostname or parts.username is not None or parts.path not in {"", "/"} or parts.query
            or parts.fragment or not (parts.scheme == "https" or parts.scheme == "http" and is_loopback(parts.hostname))):
        raise ValueError("本站管理凭据只通过 HTTPS 或本机回环 HTTP 发送。")
    client = Client(origin)
    session = client.call("POST", "/api/v1/auth/login", {"email": env["ADMIN_EMAIL"], "password": env["ADMIN_PASSWORD"]})
    if session.get("requires_2fa"):
        raise RuntimeError("本站管理员登录要求二次验证，当前同步脚本无法完成此登录。")
    client.token = session["access_token"]
    compliance = client.call("GET", "/api/v1/admin/compliance")
    if compliance["required"]:
        raise RuntimeError("请本站管理员登录 {}/native/admin/dashboard，阅读并确认管理员协议后重试。".format(client.url))
    return client


def bound_local_client(target):
    local = local_client(target)
    profile = local.call("GET", STATUS_ROUTE)
    if not isinstance(profile, dict) or profile.get("cuai_only") is not True:
        raise ValueError("本站未确认强制只连接 CUAI，请使用经过审查的 CUAI 专用运行包。")
    return local


def prepare_snapshot(target, snapshot):
    checked_catalog(snapshot)
    try:
        state = json.loads((target / STATE).read_text())
    except FileNotFoundError:
        state = {"user_id": snapshot["user_id"], "groups": {}, "last_success": None}
    if snapshot["user_id"] != state["user_id"]:
        raise ValueError("目录属于另一个 CUAI 账号。")
    if any(not valid_pool_id(gid) for gid in state["groups"]):
        raise ValueError("旧号池使用数字 ID，请显式迁移已有映射后再连接 CUAI v2。")
    selected = read_selection(target, state)
    active_sources = {g["id"]: g for g in snapshot["groups"] if g["id"] in selected and g["models"]}
    return state, selected, active_sources


def active_keys(key_data, user_id, expected, at):
    if (not isinstance(key_data, dict) or key_data.keys() != {"user_id", "keys"}
            or key_data["user_id"] != user_id or not isinstance(key_data["keys"], list)):
        raise ValueError("CUAI Key 清单与当前账号或 v2 契约不符。")
    seen = set()
    active = {}
    for entry in key_data["keys"]:
        if (not isinstance(entry, dict) or entry.keys() not in ({"group_id", "status", "expires_at"},
                {"group_id", "key", "status", "expires_at"}) or not valid_pool_id(entry["group_id"])
                or entry["group_id"] not in expected or entry["group_id"] in seen):
            raise ValueError("CUAI Key 清单含重复、无效或未经本站选择的号池。")
        gid = entry["group_id"]
        seen.add(gid)
        expiry = entry["expires_at"]
        expired = expiry is not None and contract_timestamp(expiry) <= at
        if entry["status"] != "active" or expired:
            continue
        key = entry.get("key")
        if not isinstance(key, str) or not MODEL_TOKEN.fullmatch(key):
            raise ValueError("CUAI 未返回格式正确的托管模型 Key。")
        active[gid] = key
    if seen != set(expected):
        raise ValueError("CUAI Key 清单遗漏了所选号池，请重新同步。")
    return active


def managed_name(user_id, gid):
    return "CUAI-{}-{}".format(user_id, gid)


def update_local(local, resource, record, payload):
    return local.call("PUT", "/api/v1/admin/{}/{}".format(resource, record["id"]), payload)


def priced_models(group, offered):
    # Exact prices explicitly configured in this downstream group. New public
    # aliases never receive the CUAI purchase price or an unrelated fallback.
    priced = {model.lower() for card in group.get("model_pricing") or [] for model in card["models"]}
    return [model for model in offered if model.lower() in priced]


def initialize_public_catalog(target, groups_by_id, managed):
    if not (target / MARKER).is_file():
        # Manual installs own their catalog. Check the same identity index that
        # customer Key creation uses before binding a managed connection.
        try:
            local_client(target).call("GET", "/api/v1/keys?page=1&page_size=1")
        except RuntimeError:
            raise RuntimeError("请在本站后台为号池保存公开名称和模型目录，再重新同步。") from None
        return set()

    marker, values = installed(target)
    if marker.get("local_archive_verified") is not True or marker["release_sha256"] in BLOCKED_ARCHIVE_SHA256:
        raise RuntimeError("站点缺少受支持的部署包校验记录，无法自动配置公开号池。")
    if local_url(target).rstrip("/") != base_url(values):
        raise RuntimeError("自动配置公开号池需要连接本 Compose 项目在 .env 中指定的本站入口。")
    specification = {
        "groups": {group_id: group["name"] for group_id, group in groups_by_id.items()},
        "managed": {group_id: {"name": source["name"][:128].rstrip(), "platform": source["platform"],
                              "models": [model["name"] for model in source["models"]]} if source else {}
                    for group_id, source in managed.items()},
    }
    encoded = base64.b64encode(json.dumps(specification).encode()).decode("ascii")
    # The password-login console is disabled on a fresh backend192. Initialize
    # the same local catalog document as migration 253 without changing auth,
    # credentials, access policy, routing or price cards.
    sql = f"""
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '20s';
LOCK TABLE settings IN SHARE ROW EXCLUSIVE MODE;
DO $catalog$
DECLARE
    plan jsonb := convert_from(decode('{encoded}', 'base64'), 'UTF8')::jsonb;
    original jsonb;
    catalog jsonb;
    native record;
    entry jsonb;
    spec jsonb;
    public_id text;
    seen text[] := ARRAY[]::text[];
    changed bigint[] := ARRAY[]::bigint[];
BEGIN
    IF (SELECT COALESCE(jsonb_object_agg(id::text, name), '{{}}'::jsonb)
        FROM groups WHERE deleted_at IS NULL) IS DISTINCT FROM plan->'groups' THEN
        RAISE EXCEPTION 'CUAI relay local group inventory mismatch';
    END IF;
    SELECT NULLIF(value, '')::jsonb INTO original FROM settings WHERE key = '{CATALOG_SETTING}';
    catalog := COALESCE(original, '{{}}'::jsonb);
    IF jsonb_typeof(catalog) <> 'object' THEN
        RAISE EXCEPTION 'CUAI relay catalog must be an object';
    END IF;
    FOR native IN SELECT id, name FROM groups WHERE deleted_at IS NULL ORDER BY id LOOP
        entry := COALESCE(catalog->native.name, '{{}}'::jsonb);
        spec := plan->'managed'->native.id::text;
        IF jsonb_typeof(entry) <> 'object' THEN
            RAISE EXCEPTION 'CUAI relay catalog entry must be an object';
        END IF;
        public_id := entry->>'public_id';
        IF public_id IS NULL OR public_id !~ '^svc_[0-9a-f]{{24}}$' THEN
            IF spec IS NULL AND native.name <> 'default' THEN
                RAISE EXCEPTION 'CUAI relay needs identities for unmanaged groups';
            END IF;
            public_id := 'svc_' || substr(replace(gen_random_uuid()::text, '-', ''), 1, 24);
            entry := entry || jsonb_build_object('public_id', public_id);
        END IF;
        IF public_id = ANY(seen) THEN
            RAISE EXCEPTION 'CUAI relay duplicate public identity';
        END IF;
        seen := array_append(seen, public_id);
        IF COALESCE(btrim(entry->>'public_name'), '') = '' THEN
            IF spec IS NULL AND native.name <> 'default' THEN
                RAISE EXCEPTION 'CUAI relay needs names for unmanaged groups';
            END IF;
            entry := entry || jsonb_build_object('public_name',
                COALESCE(spec->>'name', 'AI ' || upper(right(public_id, 4))));
        END IF;
        IF spec ? 'models' THEN
            entry := jsonb_build_object('name', entry->>'public_name', 'platform', spec->'platform',
                'pool_type', 'stable', 'catalog_models', spec->'models') || entry;
        ELSIF native.name = 'default' AND NOT (catalog ? native.name) THEN
            entry := entry || '{{"visible":false}}'::jsonb;
        END IF;
        IF catalog->native.name IS DISTINCT FROM entry THEN
            catalog := jsonb_set(catalog, ARRAY[native.name], entry);
            changed := array_append(changed, native.id);
        END IF;
    END LOOP;
    IF catalog IS DISTINCT FROM original THEN
        INSERT INTO settings(key, value, updated_at) VALUES ('{CATALOG_SETTING}', catalog::text, now())
        ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value, updated_at=EXCLUDED.updated_at;
    END IF;
    PERFORM set_config('cuai.relay_catalog_changes', to_json(changed)::text, true);
END
$catalog$;
SELECT current_setting('cuai.relay_catalog_changes');
COMMIT;
"""
    command = compose(target, marker) + [
        "exec", "-T", "postgres", "sh", "-ec",
        'exec psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
    ]
    result = subprocess.run(command, input=sql, text=True, capture_output=True, timeout=35)
    if result.returncode:
        if "CUAI relay needs" in result.stderr:
            raise RuntimeError("请先在本站后台补齐已有手工号池的公开身份，再重新同步。")
        raise RuntimeError("本站公开号池配置未完成，请核对 Compose 数据库和本地号池后重试。")
    return set(json.loads(result.stdout))


def ensure_local_group(local, groups_by_id, name, source, link, state_file, state):
    if link["group_id"] is None:
        group = next((item for item in groups_by_id.values() if item["name"] == name), None)
        if group is None:
            group = local.call("POST", "/api/v1/admin/groups", {
                "name": name, "description": source["name"], "platform": source["platform"],
                "rate_multiplier": 1, "subscription_type": "standard", "is_exclusive": True,
            }, "relay-create-group-" + name)
        link["group_id"] = group["id"]
        groups_by_id[group["id"]] = group
        save_private(state_file, state)
    group = groups_by_id.get(link["group_id"])
    if group is None or group["platform"] != source["platform"]:
        raise ValueError("本地号池已删除或协议不同，需要显式核对映射。")
    if link.get("initializing"):
        if group["status"] != "inactive":
            # The legacy local create endpoint starts groups active. It has
            # no account at this point; only bind a key after disabling it.
            group = update_local(local, "groups", group, {"status": "inactive"})
            if group["status"] != "inactive":
                raise RuntimeError("本站未确认新号池已停用；未绑定模型 Key。")
            groups_by_id[group["id"]] = group
        del link["initializing"]
        save_private(state_file, state)
    return group


def ensure_local_account(local, accounts_by_id, group, source, name, owner, models, key, link, state_file, state):
    credential = {"base_url": BASE, "api_key": key}
    extra = {"cuai_relay_source": owner, "cuai_models": models}
    fingerprint = hashlib.sha256(key.encode()).hexdigest()
    account = accounts_by_id.get(link["account_id"])
    created = False
    if link["account_id"] is None:
        account = next((item for item in accounts_by_id.values() if item["name"] == name), None)
        if account is None:
            result = local.call("POST", "/api/v1/admin/accounts", {
                "name": name, "platform": source["platform"], "type": "apikey", "credentials": credential,
                "extra": extra, "group_ids": [group["id"]], "concurrency": 1, "priority": 1,
            }, "relay-create-account-" + name)
            # The create DTO can omit group_ids. Confirm the persisted binding.
            account = local.call("GET", "/api/v1/admin/accounts/" + str(result["id"]))
            created = True
            link["key_fingerprint"] = fingerprint
        if (account.get("extra") or {}).get("cuai_relay_source") != owner:
            raise ValueError("本地连接名称冲突或归属不同。")
        link["account_id"] = account["id"]
        accounts_by_id[account["id"]] = account
        save_private(state_file, state)
    if (account is None or account["platform"] != source["platform"] or account["type"] != "apikey"
            or account.get("group_ids") != [group["id"]]
            or (account.get("extra") or {}).get("cuai_relay_source") != owner):
        raise ValueError("本地连接已删除或关联发生变更，需要核对本站映射。")
    existing = account.get("extra") or {}
    desired = {**existing, **extra}
    # A reconnect of an RC3 public-ID mapping can retain local sale cards,
    # while obsolete automatically imported CUAI cost metadata is discarded.
    desired.pop("cuai_upstream_cost_pricing", None)
    desired.pop("cuai_upstream_cost_metadata", None)
    updates = {}
    if existing != desired:
        updates["extra"] = desired
    if (link.get("key_fingerprint") != fingerprint or (account.get("credentials") or {}).get("base_url") != BASE
            or (account.get("credentials_status") or {}).get("has_api_key") is False):
        updates["credentials"] = credential
    if link.get("disabled_by_sync") and account["status"] == "inactive":
        updates["status"] = "active"
    if updates:
        account = update_local(local, "accounts", account, updates)
        accounts_by_id[account["id"]] = account
    link["key_fingerprint"] = fingerprint
    link["disabled_by_sync"] = False
    return account, bool(updates or created)


def stop_local(local, records, resource, link, identifier, flag, state_file, state):
    record = records.get(link[identifier])
    if record is None or record["status"] != "active":
        return False
    # Persist transition ownership before an ambiguous connection failure.
    link[flag] = True
    save_private(state_file, state)
    updated = update_local(local, resource, record, {"status": "inactive"})
    if updated["status"] != "inactive":
        raise RuntimeError("本站未确认由同步停用的号池或连接已停止。")
    return True


def import_snapshot(target, snapshot, local, at, state, selected, sources, keys):
    state_file = target / STATE
    changed = 0
    waiting = []
    if state["groups"] or keys:
        groups_by_id = {group["id"]: group for group in local.all("/api/v1/admin/groups")}
        accounts_by_id = {account["id"]: account for account in local.all("/api/v1/admin/accounts")}
    for gid, link in state["groups"].items():
        if gid in keys:
            continue
        group_stopped = stop_local(local, groups_by_id, "groups", link, "group_id", "group_disabled_by_sync", state_file, state)
        account_stopped = stop_local(local, accounts_by_id, "accounts", link, "account_id", "disabled_by_sync", state_file, state)
        changed += bool(group_stopped or account_stopped)
    prepared = {}
    for gid in keys:
        source = sources[gid]
        name = managed_name(state["user_id"], gid)
        link = state["groups"].get(gid)
        created = link is None
        if created:
            if any(item["name"] == name for item in groups_by_id.values()):
                raise ValueError("本地号池名称冲突，请核对本站映射。")
            link = {"group_id": None, "account_id": None, "initializing": True}
            state["groups"][gid] = link
            save_private(state_file, state)
        group = ensure_local_group(local, groups_by_id, name, source, link, state_file, state)
        prepared[gid] = (group, link, name, created)
    initialized = set()
    if prepared:
        managed = {}
        for gid, link in state["groups"].items():
            group = groups_by_id.get(link["group_id"])
            if group and group["name"] == managed_name(state["user_id"], gid):
                # Older managed groups can still be missing an identity after
                # deselection. Repair the index without giving them a listing.
                managed[group["id"]] = sources[gid] if gid in prepared else None
        initialized = initialize_public_catalog(target, groups_by_id, managed)
    for gid, key in keys.items():
        source = sources[gid]
        group, link, name, created = prepared[gid]
        offered = [model["name"] for model in source["models"]]
        available = priced_models(group, offered)
        updates = {}
        restore, stopped = False, False
        if available:
            desired = {"enabled": True, "models": available}
            if group.get("model_allowlist") != desired:
                updates["model_allowlist"] = desired
            restore = link.get("group_disabled_by_sync") and group["status"] == "inactive"
            if updates:
                group = update_local(local, "groups", group, updates)
        else:
            stopped = stop_local(local, groups_by_id, "groups", link, "group_id",
                                 "group_disabled_by_sync", state_file, state)
            account_stopped = stop_local(local, accounts_by_id, "accounts", link, "account_id",
                                         "disabled_by_sync", state_file, state)
            stopped = stopped or account_stopped
            waiting.append(gid)
        account, account_changed = None, False
        if available:
            owner = {"user_id": state["user_id"], "group_id": gid}
            account, account_changed = ensure_local_account(local, accounts_by_id, group, source, name, owner,
                                                            available, key, link, state_file, state)
        if restore:
            group = update_local(local, "groups", group, {"status": "active"})
            link["group_disabled_by_sync"] = False
        if available and (group["status"] != "active" or account["status"] != "active"):
            waiting.append(gid)
        changed += bool(created or group["id"] in initialized or updates or account_changed or restore or stopped)
    state["last_success"] = at.isoformat()
    state["revision"] = snapshot["revision"]
    save_private(state_file, state)
    return {"updated_groups": changed, "selected_groups": sorted(selected),
            "unavailable_selected_groups": sorted(selected - keys.keys()),
            "waiting_for_local_activation": sorted(waiting), "revision": snapshot["revision"],
            "last_success": state["last_success"], "real_model_call_verified": False}


def synchronize(target, local=None):
    with (target / ".cuai-sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        client = relay_client(target)
        snapshot = client.call("GET", CATALOG_ROUTE)
        state, selected, sources = prepare_snapshot(target, snapshot)
        local = local or bound_local_client(target)
        at = dt.datetime.now(dt.timezone.utc)
        keys = {}
        if sources:
            key_data = client.call("POST", KEYS_ROUTE, {"group_ids": sorted(sources)})
            keys = active_keys(key_data, state["user_id"], sources, at)
        return import_snapshot(target, snapshot, local, at, state, selected, sources, keys)


def connect(target, session_file, days, session_kind=None, installation_name=None):
    preflight(target)
    local = bound_local_client(target)
    authorization = None
    if not (target / AUTHORIZATION).is_file():
        authorization = authorize(target, session_file, days, session_kind=session_kind,
                                  installation_name=installation_name)
    result = synchronize(target, local)
    if authorization is not None:
        result["authorization"] = authorization
    return result


def install_service(target, interval):
    if os.geteuid() != 0 or not shutil.which("systemctl"):
        raise RuntimeError("后台自动同步需要在 Linux 主机以 root 运行 install-service；不会自动提权。")
    state = target / STATE
    if (not (target / AUTHORIZATION).is_file() or not state.is_file()
            or not json.loads(state.read_text()).get("last_success")):
        raise RuntimeError("请先成功执行 connect 或 once，再安装后台服务。")
    runtime = target / ".cuai-sync-runtime"
    scripts = runtime / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for name in ["sync.py", "onboard.py", "deploy.py"]:
        shutil.copy2(Path(__file__).parent / name, scripts / name)
    name = "cuai-sync-" + hashlib.sha256(str(target).encode()).hexdigest()[:12]
    # systemd uses its own argument parsing, so quote paths as JSON strings.
    command = " ".join(json.dumps(v.replace("%", "%%"), ensure_ascii=False)
                       for v in [sys.executable, str(scripts / "sync.py"), "watch", "--target", str(target), "--interval", str(interval)])
    unit = (
        "[Unit]\nDescription=CUAI authorized pool and price synchronization\nAfter=network-online.target\n"
        "[Service]\nType=simple\nExecStart=" + command + "\nRestart=on-failure\nRestartSec=30\n"
        "NoNewPrivileges=true\nPrivateTmp=true\nUMask=0077\nEnvironment=PYTHONUNBUFFERED=1\n"
        "Environment=" + json.dumps("CUAI_LOCAL_URL=" + local_url(target).replace("%", "%%"), ensure_ascii=False) + "\n"
        "[Install]\nWantedBy=multi-user.target\n"
    )
    path = Path("/etc/systemd/system") / (name + ".service")
    if path.exists() and path.read_text() != unit:
        raise RuntimeError("已有同名但内容不同的系统服务，请先核对。")
    path.write_text(unit)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", name + ".service"], check=True)
    subprocess.run(["systemctl", "restart", name + ".service"], check=True)
    return {"service": name + ".service", "interval_seconds": interval}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["preflight", "connect", "authorize", "catalog", "usage",
                                      "once", "watch", "install-service"])
    p.add_argument("--target", type=Path)
    p.add_argument("--local-url", help="anonymous preflight for an existing site URL")
    p.add_argument("--session-file", type=Path)
    p.add_argument("--session-kind", choices=["browser", "native"])
    p.add_argument("--installation-name")
    p.add_argument("--pool-id")
    p.add_argument("--request-id")
    p.add_argument("--page", type=int, default=1)
    p.add_argument("--days", type=int, default=365)
    p.add_argument("--interval", type=int, default=60)
    a = p.parse_args()
    if a.local_url and a.action != "preflight":
        p.error("--local-url is only for preflight; set CUAI_LOCAL_URL for authenticated actions")
    if a.target is None and not (a.action == "preflight" and a.local_url):
        p.error("--target is required unless preflight has --local-url")
    target = a.target.expanduser().resolve() if a.target else None
    if a.interval < 10 or a.interval > 3600:
        p.error("--interval must be between 10 and 3600 seconds")
    if not 1 <= a.days <= 3650:
        p.error("--days must be between 1 and 3650")
    if a.action not in {"connect", "authorize"} and (a.session_file or a.session_kind or a.installation_name):
        p.error("session and installation options require connect or authorize")
    if a.action == "usage" and not a.pool_id:
        p.error("usage requires --pool-id")
    if a.action != "usage" and (a.pool_id or a.request_id or a.page != 1):
        p.error("--pool-id, --request-id and --page are only for usage")
    while True:
        try:
            if a.action == "preflight":
                result = preflight(target, a.local_url)
            elif a.action == "connect":
                result = connect(target, a.session_file, a.days, a.session_kind, a.installation_name)
            elif a.action == "authorize":
                preflight(target)
                bound_local_client(target)
                result = authorize(target, a.session_file, a.days, session_kind=a.session_kind,
                                   installation_name=a.installation_name)
            elif a.action == "catalog":
                result = catalog(target)
            elif a.action == "usage":
                result = usage(target, a.pool_id, a.request_id, a.page)
            elif a.action == "install-service":
                result = install_service(target, a.interval)
            else:
                result = synchronize(target)
            print(json.dumps(result, ensure_ascii=False), flush=True)
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
            print("同步未完成：" + str(error), file=sys.stderr, flush=True)
            if a.action != "watch":
                return 1
        if a.action != "watch":
            return 0
        time.sleep(a.interval)


if __name__ == "__main__":
    raise SystemExit(main())
