#!/usr/bin/env python3
"""Synchronize selected CUAI pools, public reference prices, and managed keys."""
import argparse
import base64
import copy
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
import tempfile
import time
import urllib.error
from urllib.parse import urlencode, urlsplit
import urllib.request

from deploy import BLOCKED_ARCHIVE_SHA256, MARKER, base_url, compose, installed, read_env
from onboard import NoRedirect, save_private, BASE

CATALOG_ROUTE = "/api/v2/relay/catalog"
CAPABILITY_CATALOG_ROUTE = CATALOG_ROUTE + "?include_model_capabilities=true&catalog_view=customer"
GROUP_SETTINGS_ROUTE = "/api/v2/relay/group-settings"
REFERENCE_PRICES_ROUTE = "/api/v2/relay/reference-prices"
KEYS_ROUTE = "/api/v2/relay/keys/reconcile"
USAGE_ROUTE = "/api/v2/relay/usage"
STATUS_ROUTE = "/api/v2/relay/status"
LOCAL_PRICING_ROUTE = "/api/v1/admin/relay/group-pricing"
LOCAL_ROUTING_ROUTE = "/api/v1/admin/relay/group-routing"
MANAGED_ACCOUNT_CONCURRENCY = 9999
LEDGER_CURRENCY = "CNY"
LEDGER_EPOCH = "cny-v1"
SENSITIVE_CREDENTIAL_KEYS = {
    "access_token", "refresh_token", "id_token", "agent_private_key", "api_key", "session_key", "cookie",
    "password", "sso_token", "sso", "sso-rw", "clearTextPassword", "aws_secret_access_key",
    "aws_session_token", "service_account_json", "service_account", "private_key",
}
CATALOG_SETTING = "service_group_setting.catalog"
SELECTION = "cuai-relay-pools.json"
STATE = ".cuai-sync-state.json"
AUTHORIZATION = ".cuai-sync-authorization.json"
LOCAL_SESSION = ".cuai-local-session.json"
LOCAL_PENDING_SESSION = ".cuai-local-session.pending.json"
PRICE_MODES = {"manual", "follow_cuai_reference"}
PUBLIC_GROUP_OPTIONAL_FIELDS = {
    "peak_start", "peak_end", "peak_multiplier", "peak_timezone", "peak_enabled",
    "long_context_pricing_enabled", "allow_image_generation", "image_count_billing",
    "subscription_type",
}
PUBLIC_GROUP_SETTINGS = {
    "long_context_pricing_enabled": "long_context_pricing_enabled",
    "allow_image_generation": "allow_image_generation",
    "image_count_billing": "image_count_billing",
    "peak_enabled": "peak_rate_enabled",
    "peak_start": "peak_start",
    "peak_end": "peak_end",
    "peak_multiplier": "peak_rate_multiplier",
    "subscription_type": "subscription_type",
}
UNSUPPORTED_PUBLIC_GROUP_FIELDS = {
    "peak_timezone": "本站 Sub2API 分组 PUT 接口没有按组时区字段，沿用本站全局时区。",
}
PUBLIC_MODEL_FIELDS = {
    "reasoning", "reasoning_efforts", "default_reasoning_effort", "input_modalities",
    "context_window", "max_context_window", "max_output_tokens", "client_workflows",
}
PUBLIC_REASONING_EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "persistent"}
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
        if method == "GET" and path.split("?")[0] == REFERENCE_PRICES_ROUTE:
            headers["X-CUAI-Relay-Price-Features"] = "service-tiers-v1"
        if method not in {"GET", "HEAD"}:
            headers["X-CUAI-Ledger-Epoch"] = LEDGER_EPOCH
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
        elif path.startswith("/api/option/"):
            headers["Origin"] = self.url
        request = urllib.request.Request(self.url + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=30) as response:
                result = json.load(response)
        except urllib.error.HTTPError as error:
            error.close()
            if error.code == 404 and self.url == BASE and path != GROUP_SETTINGS_ROUTE:
                raise RuntimeError("CUAI 同步接口尚未部署；不能用模型 Key 或模拟价格替代。") from None
            raise RuntimeError("{} {}: HTTP {}".format(method, path.split("?")[0], error.code)) from None
        success = (isinstance(result, dict) and
                   (result.get("success") is True if path.startswith("/api/option/")
                    or path in {LOCAL_PRICING_ROUTE, LOCAL_ROUTING_ROUTE}
                    else result.get("code") == 0))
        if not success:
            raise RuntimeError("{} {} 未成功".format(method, path.split("?")[0]))
        return result["data"]

    def call_optional(self, method, path, payload=None, idem=None):
        try:
            return self.call(method, path, payload, idem)
        except RuntimeError as error:
            if "HTTP 404" in str(error):
                return None
            raise

    def all(self, path):
        result = []
        page = 1
        while True:
            data = self.call("GET", path + "?page={}&page_size=1000".format(page))
            result.extend(data["items"])
            if page >= data["pages"]:
                return result
            page += 1


CLIENT_TYPE = Client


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


def owner_session(session_file, session_kind):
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
    return client, route


def authorize(target, session_file, days, readonly=False, session_kind=None, installation_name=None):
    if installation_name is None:
        marker = target / MARKER
        if not marker.is_file():
            raise RuntimeError("手工安装的站点需要提供稳定的 --installation-name。")
        installation_name = json.loads(marker.read_text())["project_name"]
    client, route = owner_session(session_file, session_kind)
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
    return {"authorized": True, "expires_at": auth["expires_at"],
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
            or not {"schema_version", "complete", "user_id", "revision", "groups"} <= snapshot.keys()
            or not snapshot.keys() <= {"schema_version", "complete", "user_id", "revision", "groups",
                                       "capabilities_revision", "catalog_view"}
            or snapshot["schema_version"] != 2 or snapshot["complete"] is not True
            or not positive_id(snapshot["user_id"]) or not isinstance(snapshot["revision"], str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", snapshot["revision"])
            or not isinstance(snapshot["groups"], list)):
        raise ValueError("需要完整的 CUAI v2 公开目录。")
    if "catalog_view" in snapshot and (
            snapshot["catalog_view"] != "customer" or "capabilities_revision" not in snapshot):
        raise ValueError("CUAI 用户端目录来源或模型能力版本无效。")
    if "capabilities_revision" in snapshot and (
            not isinstance(snapshot["capabilities_revision"], str)
            or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", snapshot["capabilities_revision"]) is None):
        raise ValueError("CUAI 模型能力版本无效。")
    seen = set()
    for group in snapshot["groups"]:
        if (not isinstance(group, dict)
                or not {"id", "name", "platform", "models"} <= group.keys()
                or not group.keys() <= {"id", "name", "platform", "models"} | PUBLIC_GROUP_OPTIONAL_FIELDS
                or not valid_pool_id(group["id"]) or group["id"] in seen
                or group["platform"] not in ("openai", "anthropic", "gemini")
                or not isinstance(group["models"], list)):
            raise ValueError("CUAI v2 目录的号池标识、字段或协议无效。")
        seen.add(group["id"])
        public_label(group["name"])
        for field in ("peak_enabled", "long_context_pricing_enabled", "allow_image_generation",
                      "image_count_billing"):
            if field in group and type(group[field]) is not bool:
                raise ValueError("CUAI v2 目录的公开开关字段无效。")
        for field in ("peak_start", "peak_end"):
            if field in group and (not isinstance(group[field], str)
                                   or group[field] != "" and re.fullmatch(
                                       r"(?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?",
                                       group[field]) is None):
                raise ValueError("CUAI v2 目录的高峰时段无效。")
        if "peak_multiplier" in group and not finite_price(group["peak_multiplier"]):
            raise ValueError("CUAI v2 目录的高峰倍率无效。")
        if "peak_timezone" in group:
            public_label(group["peak_timezone"])
        if "subscription_type" in group and group["subscription_type"] not in {"standard", "subscription"}:
            raise ValueError("CUAI v2 目录的订阅类型无效。")
        if group.get("peak_enabled") and (
                not group.get("peak_start") or not group.get("peak_end")
                or "peak_multiplier" not in group or group["peak_multiplier"] <= 0):
            raise ValueError("CUAI v2 目录启用高峰倍率时必须提供有效时段和倍率。")
        names = set()
        for model in group["models"]:
            if (not isinstance(model, dict) or "name" not in model
                    or not model.keys() <= {"name"} | PUBLIC_MODEL_FIELDS):
                raise ValueError("CUAI v2 目录只应提供公开模型名和已声明能力。")
            name = public_label(model["name"])
            if (not MODEL_NAME.fullmatch(name) or HOST_TEXT.search(name)
                    or "//" in name or "@" in name or name in names):
                raise ValueError("CUAI v2 目录的模型名无效或重复。")
            names.add(name)
            checked_model_capabilities(model)
    return snapshot


def checked_model_capabilities(model):
    if "reasoning" in model and type(model["reasoning"]) is not bool:
        raise ValueError("CUAI 模型推理能力无效。")
    for field, allowed in (
            ("reasoning_efforts", PUBLIC_REASONING_EFFORTS),
            ("input_modalities", {"text", "image", "audio", "video"}),
            ("client_workflows", {"ultra"})):
        if field in model and (
                not isinstance(model[field], list)
                or any(not isinstance(value, str) or value not in allowed for value in model[field])
                or len(model[field]) != len(set(model[field]))):
            raise ValueError("CUAI 模型能力列表无效。")
    for field in ("context_window", "max_context_window", "max_output_tokens"):
        if field in model and (type(model[field]) is not int or not 0 < model[field] <= 2**63 - 1):
            raise ValueError("CUAI 模型 Token 上限无效。")
    default = model.get("default_reasoning_effort")
    if default is not None and (not isinstance(default, str) or default not in PUBLIC_REASONING_EFFORTS
                                or "reasoning_efforts" in model and default not in model["reasoning_efforts"]):
        raise ValueError("CUAI 模型默认推理档位无效。")


def checked_group_settings(snapshot, catalog_snapshot):
    fields = {"schema_version", "complete", "user_id", "catalog_revision", "revision", "groups"}
    if (not isinstance(snapshot, dict) or snapshot.keys() != fields
            or snapshot["schema_version"] != 2 or snapshot["complete"] is not True
            or snapshot["user_id"] != catalog_snapshot["user_id"]
            or snapshot["catalog_revision"] != catalog_snapshot["revision"]
            or not isinstance(snapshot["revision"], str)
            or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", snapshot["revision"]) is None
            or not isinstance(snapshot["groups"], list)):
        raise ValueError("CUAI 公开分组设置与当前账号或目录版本不符。")
    expected = {group["id"] for group in catalog_snapshot["groups"]}
    allowed = {"id"} | PUBLIC_GROUP_OPTIONAL_FIELDS
    seen = set()
    for group in snapshot["groups"]:
        if (not isinstance(group, dict) or not {"id"} <= group.keys()
                or not group.keys() <= allowed or not valid_pool_id(group["id"])
                or group["id"] not in expected or group["id"] in seen):
            raise ValueError("CUAI 公开分组设置包含未授权或重复的号池。")
        seen.add(group["id"])
        for field in ("peak_enabled", "long_context_pricing_enabled", "allow_image_generation",
                      "image_count_billing"):
            if field in group and type(group[field]) is not bool:
                raise ValueError("CUAI 公开分组设置包含无效开关。")
        for field in ("peak_start", "peak_end"):
            if field in group and (not isinstance(group[field], str)
                                   or group[field] != "" and re.fullmatch(
                                       r"(?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?",
                                       group[field]) is None):
                raise ValueError("CUAI 公开分组设置包含无效时段。")
        if "peak_multiplier" in group and not finite_price(group["peak_multiplier"]):
            raise ValueError("CUAI 公开分组设置包含无效高峰倍率。")
        if "peak_timezone" in group:
            public_label(group["peak_timezone"])
        if "subscription_type" in group and group["subscription_type"] not in {"standard", "subscription"}:
            raise ValueError("CUAI 公开分组设置包含无效订阅类型。")
        if group.get("peak_enabled") and (
                not group.get("peak_start") or not group.get("peak_end")
                or "peak_multiplier" not in group or group["peak_multiplier"] <= 0):
            raise ValueError("CUAI 公开分组设置启用高峰倍率时缺少有效时段或倍率。")
    if seen != expected:
        raise ValueError("CUAI 公开分组设置未覆盖完整授权目录。")
    return snapshot


def merge_group_settings(catalog_snapshot, settings_snapshot):
    checked_group_settings(settings_snapshot, catalog_snapshot)
    settings_by_id = {group["id"]: group for group in settings_snapshot["groups"]}
    merged = copy.deepcopy(catalog_snapshot)
    for group in merged["groups"]:
        setting = settings_by_id[group["id"]]
        group.update({field: value for field, value in setting.items() if field != "id"})
    return checked_catalog(merged)


def finite_price(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def checked_price_tiers(tiers, token):
    if not isinstance(tiers, list) or not tiers:
        raise ValueError("CUAI 公开报价缺少价格档位。")
    required = {"name", "input_price", "output_price"} if token else {"name", "price"}
    amounts = {"input_price", "output_price", "cache_read_price", "cache_write_price",
               "cache_write_1h_price"} if token else {"price"}
    allowed = required | amounts | {"min_context_exclusive", "max_context_inclusive"}
    intervals = []
    for tier in tiers:
        if not isinstance(tier, dict) or not required <= tier.keys() <= allowed:
            raise ValueError("CUAI 公开报价包含未支持的档位字段。")
        public_label(tier["name"])
        minimum, maximum = tier.get("min_context_exclusive", 0), tier.get("max_context_inclusive")
        if (type(minimum) is not int or minimum < 0
                or maximum is not None and (type(maximum) is not int or maximum <= minimum)):
            raise ValueError("CUAI 公开报价的上下文区间无效。")
        if any(not finite_price(tier[field]) for field in required & amounts):
            raise ValueError("CUAI 公开报价包含无效金额。")
        if any(tier[field] is not None and not finite_price(tier[field])
               for field in amounts - required if field in tier):
            raise ValueError("CUAI 公开报价包含无效金额。")
        intervals.append((minimum, maximum))
    if token:
        ordered = sorted(intervals, key=lambda interval: interval[0])
        if any(previous[1] is None or previous[1] > current[0]
               for previous, current in zip(ordered, ordered[1:])):
            raise ValueError("CUAI 公开 Token 报价的区间重叠。")


def checked_time_pricing(value):
    if (not isinstance(value, dict) or not {"timezone", "periods"} <= value.keys()
            or not value.keys() <= {"timezone", "periods", "weekdays_only"}
            or not isinstance(value["timezone"], str)
            or not value["timezone"] or len(value["timezone"]) > 128
            or not isinstance(value["periods"], list)
            or "weekdays_only" in value and type(value["weekdays_only"]) is not bool):
        raise ValueError("CUAI 公开分时报价无效。")
    for period in value["periods"]:
        if (not isinstance(period, dict) or period.keys() != {"start_time", "end_time", "multiplier"}
                or not finite_price(period["multiplier"]) or period["multiplier"] < .01
                or not math.isclose(period["multiplier"] * 100, round(period["multiplier"] * 100),
                                    rel_tol=0, abs_tol=1e-8)
                or any(not isinstance(period[field], str)
                       or re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?", period[field]) is None
                       for field in ("start_time", "end_time"))):
            raise ValueError("CUAI 公开分时报价包含无效时段。")


def checked_reference_prices(snapshot, catalog_snapshot):
    checked_catalog(catalog_snapshot)
    fields = {"schema_version", "complete", "user_id", "catalog_revision", "revision", "groups"}
    currency_fields = {"currency": LEDGER_CURRENCY, "ledger_currency": LEDGER_CURRENCY,
                       "ledger_epoch": LEDGER_EPOCH}
    if (not isinstance(snapshot, dict) or not fields <= snapshot.keys() <= fields | currency_fields.keys()
            or snapshot["schema_version"] != 2 or snapshot["complete"] is not True
            or snapshot["user_id"] != catalog_snapshot["user_id"]
            or snapshot["catalog_revision"] != catalog_snapshot["revision"]
            or any(name in snapshot and snapshot[name] != value for name, value in currency_fields.items())
            or not isinstance(snapshot["revision"], str)
            or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", snapshot["revision"]) is None
            or not isinstance(snapshot["groups"], list)):
        raise ValueError("CUAI 公开报价与当前账号或目录版本不符。")
    expected = {group["id"]: {model["name"] for model in group["models"]}
                for group in catalog_snapshot["groups"]}
    seen = {}
    for group in snapshot["groups"]:
        if (not isinstance(group, dict) or group.keys() != {"id", "models"}
                or not isinstance(group["id"], str)
                or group["id"] not in expected or group["id"] in seen
                or not isinstance(group["models"], list)):
            raise ValueError("CUAI 公开报价包含未授权或重复的号池。")
        models = set()
        for model in group["models"]:
            if (not isinstance(model, dict) or model.keys() != {"name", "reference_price"}
                    or not isinstance(model["name"], str)
                    or model["name"] not in expected[group["id"]] or model["name"] in models):
                raise ValueError("CUAI 公开报价包含未授权或重复的模型。")
            models.add(model["name"])
            price = model["reference_price"]
            if price is None:
                continue
            fields = {"currency", "billing_mode", "price_unit"}
            optional = {"display_multiplier", "service_tiers", "token_tiers", "request_tiers", "time_pricing",
                        "image_input_price", "image_output_price", "default_request_price"}
            if (not isinstance(price, dict) or not fields <= price.keys() <= fields | optional
                    or price["currency"] != LEDGER_CURRENCY):
                raise ValueError("CUAI 公开报价包含未支持的字段或币种。")
            mode = price["billing_mode"]
            if not isinstance(mode, str):
                raise ValueError("CUAI 公开报价的计费模式无效。")
            unit = {"token": "million_tokens", "image": "image", "per_request": "request",
                    "video": "second"}.get(mode)
            if unit is None or price["price_unit"] != unit:
                raise ValueError("CUAI 公开报价的计费模式或单位不符。")
            token = mode == "token"
            if "service_tiers" in price:
                rates = price["service_tiers"]
                if (not token or not isinstance(rates, dict)
                        or not rates.keys() <= {"fast_multiplier", "flex_multiplier"}
                        or any(not finite_price(n) or n <= 0 for n in rates.values())):
                    raise ValueError("CUAI 公开服务档位倍率无效。")
            if ("display_multiplier" in price and
                    (not token or not finite_price(price["display_multiplier"]) or price["display_multiplier"] == 0)):
                raise ValueError("CUAI 公开展示倍率不适用于此报价。")
            for field in ("image_input_price", "image_output_price", "default_request_price"):
                if field in price and price[field] is not None and not finite_price(price[field]):
                    raise ValueError("CUAI 公开报价包含无效金额。")
            if ((token and "default_request_price" in price)
                    or not token and ("image_input_price" in price or "image_output_price" in price)):
                raise ValueError("CUAI 公开报价包含其他计费模式的金额。")
            tiers_key, other_key = ("token_tiers", "request_tiers") if token else ("request_tiers", "token_tiers")
            if other_key in price:
                raise ValueError("CUAI 公开报价的档位类型不符。")
            tiers = price.get(tiers_key, [])
            if not isinstance(tiers, list):
                raise ValueError("CUAI 公开报价的档位无效。")
            if token or tiers:
                checked_price_tiers(tiers, token)
            elif price.get("default_request_price") is None:
                raise ValueError("CUAI 公开报价缺少单价或档位。")
            if price.get("time_pricing") is not None:
                if not token:
                    raise ValueError("原生分时价只支持 Token 计费。")
                checked_time_pricing(price["time_pricing"])
        seen[group["id"]] = models
    if seen != expected:
        raise ValueError("CUAI 公开报价未覆盖完整授权目录。")
    return snapshot


def pricing_name(name):
    # Match Sub2API normalizeChannelPricingModelName, not its request router.
    name = name.strip().lower()
    return name.replace(".", "-") if name.startswith("claude-") else name


def existing_model_card(cards, name):
    name = pricing_name(name)
    wildcard = None
    for card in cards:
        for pattern in card["models"]:
            pattern = pricing_name(pattern)
            if pattern == name:
                return card
            if pattern.endswith("*") and name.startswith(pattern[:-1]) and wildcard is None:
                wildcard = card
    return wildcard


def reference_price_is_mappable(price):
    if price is None:
        return False
    if price["billing_mode"] == "token":
        return True
    names = [tier["name"].lower() for tier in price.get("request_tiers", [])]
    return "计量价阶" not in names and len(names) == len(set(names))


def reference_pricing_plan(prices, preferred):
    by_model = {}
    for row in prices["models"]:
        by_model.setdefault(pricing_name(row["name"]), []).append(row)

    planned, unmapped = [], []
    for spellings in by_model.values():
        quoted = [row for row in spellings if row["reference_price"] is not None]
        if not quoted:
            planned.append(spellings[0])
            continue
        # The downstream pricing table matches model names case-insensitively.
        # Compare the actual published prices. The display multiplier is already included.
        basis = [comparable_price_content({key: value for key, value in row["reference_price"].items()
                                           if key != "display_multiplier"}) for row in quoted]
        if not reference_price_is_mappable(quoted[0]["reference_price"]) or any(
            price != basis[0] for price in basis[1:]
        ):
            unmapped.extend(row["name"] for row in quoted)
            continue
        planned.append(min(quoted, key=lambda row: (row["name"] not in preferred, row["name"])))
    return {"models": planned}, unmapped


def reference_price_cards(source, prices, existing=(), previous_public=()):
    cards = []
    replaced = {pricing_name(model["name"]) for model in prices["models"]
                if reference_price_is_mappable(model["reference_price"])}
    for old in existing:
        remaining = [model for model in old["models"] if pricing_name(model) not in replaced]
        if remaining:
            retained = copy.deepcopy(old)
            retained["models"] = remaining
            cards.append(retained)
    for model in prices["models"]:
        price = model["reference_price"]
        if not reference_price_is_mappable(price):
            continue
        token = price["billing_mode"] == "token"
        tiers = price.get("token_tiers" if token else "request_tiers", [])
        previous = existing_model_card(existing, model["name"])
        card = copy.deepcopy(previous) if previous else {}
        if card.get("billing_mode", "token") != price["billing_mode"]:
            card = {}
        for field in ("id", "channel_id", "created_at", "updated_at", "cuai_token_pricing",
                      "cuai_fixed_pricing", "round_to_cuai_quota"):
            card.pop(field, None)
        prior_intervals = card.get("intervals") or []
        card.update(platform=source["platform"], models=[model["name"]],
                    billing_mode=price["billing_mode"], intervals=[])
        for index, tier in enumerate(tiers):
            minimum, maximum = tier.get("min_context_exclusive", 0), tier.get("max_context_inclusive")
            # Context bounds identify token tiers. Request pricing also uses the tier label.
            prior = next((row for row in prior_intervals
                          if row.get("min_tokens", 0) == minimum and row.get("max_tokens") == maximum
                          and (token or row.get("tier_label") == tier["name"])), {})
            interval = copy.deepcopy(prior)
            for field in ("id", "pricing_id", "created_at", "updated_at"):
                interval.pop(field, None)
            interval.update(min_tokens=minimum, max_tokens=maximum, tier_label=tier["name"], sort_order=index)
            if token:
                for field in ("input_price", "output_price", "cache_read_price",
                              "cache_write_price", "cache_write_1h_price"):
                    if tier.get(field) is not None:
                        interval[field] = tier[field] / 1_000_000
                        interval.pop(field.replace("_price", "_multiplier"), None)
            else:
                interval["per_request_price"] = tier["price"]
            card["intervals"].append(interval)
        first = card["intervals"][0] if card["intervals"] else {}
        for field in ("input_price", "output_price", "cache_read_price", "cache_write_price",
                      "cache_write_1h_price"):
            if first.get(field) is not None and (field != "cache_write_1h_price" or tiers[0].get(field) is not None):
                card[field] = first[field]
        for field in ("image_input_price", "image_output_price"):
            if price.get(field) is not None:
                card[field] = price[field] / 1_000_000
        if price.get("default_request_price") is not None:
            card["per_request_price"] = price["default_request_price"]
        if token:
            card["use_custom_intervals"] = True
            if "service_tiers" in price:
                old_public = existing_model_card(previous_public, model["name"]) or {}
                for field in ("fast_multiplier", "flex_multiplier"):
                    if field in price["service_tiers"]:
                        card[field] = price["service_tiers"][field]
                    elif field in old_public and old_public[field] == card.get(field):
                        card.pop(field, None)
        if price.get("time_pricing") is not None:
            card["time_pricing"] = price["time_pricing"]
        else:
            card.pop("time_pricing", None)
        cards.append(card)
    return cards


def unpublished_price_dimensions(prices):
    missing = []
    optional = {"cache_read_price", "cache_write_price", "cache_write_1h_price"}
    for group in prices["groups"]:
        for model in group["models"]:
            quote = model["reference_price"]
            if quote is None:
                dimensions = ["all"]
            elif quote["billing_mode"] == "token":
                dimensions = sorted(field for field in optional
                                    if any(tier.get(field) is None for tier in quote["token_tiers"]))
                dimensions.extend(field for field in ("image_input_price", "image_output_price")
                                  if quote.get(field) is None)
            else:
                dimensions = ["default_request_price"] if quote.get("default_request_price") is None else []
            if dimensions:
                missing.append({"group_id": group["id"], "model": model["name"], "dimensions": dimensions})
    return missing


def read_selection_config(target, state):
    path = target / SELECTION
    try:
        selection = json.loads(path.read_text())
    except FileNotFoundError:
        if state["groups"]:
            raise ValueError("已有同步号池，请先提供 cuai-relay-pools.json；使用空列表可明确停用全部。") from None
        return {"enabled": [], "price_modes": {}}
    if not isinstance(selection, dict):
        raise ValueError("cuai-relay-pools.json 必须是号池选择配置。")
    if "openai_passthrough_default" in selection and type(selection["openai_passthrough_default"]) is not bool:
        raise ValueError("openai_passthrough_default 必须是布尔值。")
    if "mode" in selection:
        if (selection["mode"] != "all_authorized"
                or not {"mode", "excluded"} <= selection.keys() <= {"mode", "excluded", "price_modes", "openai_passthrough_default"}):
            raise ValueError("自动发现配置须使用 all_authorized 和 excluded。")
        field = "excluded"
    else:
        if not {"enabled"} <= selection.keys() <= {"enabled", "price_modes", "openai_passthrough_default"}:
            raise ValueError("手选配置须包含 enabled。")
        field = "enabled"
    if (not isinstance(selection[field], list)
            or any(not valid_pool_id(pool) for pool in selection[field])
            or len(set(selection[field])) != len(selection[field])):
        raise ValueError("cuai-relay-pools.json 的号池列表只接受不重复的 CUAI 公开号池 ID。")
    modes = selection.get("price_modes", {})
    if (not isinstance(modes, dict)
            or any(not valid_pool_id(pool) or mode not in PRICE_MODES for pool, mode in modes.items())):
        raise ValueError("price_modes 只接受公开号池 ID 对应 manual 或 follow_cuai_reference。")
    return {**selection, "price_modes": modes}


def relay_client(target):
    auth = json.loads((target / AUTHORIZATION).read_text())
    if not isinstance(auth["token"], str) or not SYNCHRONIZATION_TOKEN.fullmatch(auth["token"]):
        raise ValueError("本站保存的 CUAI 安装同步令牌无效，请重新授权。")
    return Client(BASE, auth["token"])


def catalog(target):
    client = relay_client(target)
    snapshot = catalog_snapshot(client)
    prices = checked_reference_prices(
        client.call("GET", REFERENCE_PRICES_ROUTE + "?currency=" + LEDGER_CURRENCY), snapshot)
    return {"revision": snapshot["revision"], "groups": snapshot["groups"],
            "catalog_view": snapshot.get("catalog_view", "legacy"),
            "reference_prices": prices["groups"], "reference_revision": prices["revision"]}


def catalog_snapshot(client, state=None):
    snapshot = checked_catalog(client.call("GET", CAPABILITY_CATALOG_ROUTE))
    if (state or {}).get("catalog_view") == "customer" and "catalog_view" not in snapshot:
        raise RuntimeError("主站返回旧版目录，无法确认用户端完整范围。已暂停本轮同步，避免误撤池。")
    settings = client.call_optional("GET", GROUP_SETTINGS_ROUTE) if isinstance(client, CLIENT_TYPE) else None
    if settings is not None:
        snapshot = merge_group_settings(snapshot, settings)
    return snapshot


def usage(target, pool_id, request_id=None, page=1, *, include_token_counts=False):
    if (not valid_pool_id(pool_id) or not positive_id(page)
            or request_id is not None and (not isinstance(request_id, str)
                or not REQUEST_ID.fullmatch(request_id) or HOST_TEXT.search(request_id))):
        raise ValueError("CUAI 公开号池 ID、请求 ID 或页码无效。")
    bound_local_client(target)
    query = {"group_id": pool_id, "page": page, "currency": LEDGER_CURRENCY}
    if request_id is not None:
        query["request_id"] = request_id
    if include_token_counts:
        query["include_token_counts"] = "true"
    result = relay_client(target).call("GET", USAGE_ROUTE + "?" + urlencode(query))
    if (not isinstance(result, dict) or result.get("currency") != LEDGER_CURRENCY
            or any(name in result and result[name] != value for name, value in
                   (("ledger_currency", LEDGER_CURRENCY), ("ledger_epoch", LEDGER_EPOCH)))
            or not isinstance(result.get("data"), list)):
        raise ValueError("CUAI 未返回人民币实扣账单，未进行币种换算。")
    fields = ("request_id", "created_at", "actual_cost")
    cache_fields = ("cache_read_tokens", "cache_creation_tokens")
    if include_token_counts:
        if result.get("includes_cache_token_counts") is not True:
            raise ValueError("当前 CUAI 接口未确认返回缓存 Token 计数。")
        fields += cache_fields
    records = []
    for row in result["data"]:
        if (not isinstance(row, dict) or not isinstance(row.get("request_id"), str)
                or row["request_id"] and (not REQUEST_ID.fullmatch(row["request_id"]) or HOST_TEXT.search(row["request_id"]))
                or type(row.get("actual_cost")) not in (int, float)
                or not math.isfinite(row["actual_cost"]) or row["actual_cost"] < 0):
            raise ValueError("CUAI 实扣账单包含无效的请求或金额。")
        contract_timestamp(row.get("created_at"))
        if include_token_counts and any(type(row.get(field)) is not int or row[field] < 0
                                        for field in cache_fields):
            raise ValueError("CUAI 实扣账单的缓存 Token 计数无效。")
        records.append({name: row[name] for name in fields})
    paging = {}
    for field in ("page", "page_size", "total"):
        if field in result:
            if type(result[field]) is not int or result[field] < 0:
                raise ValueError("CUAI 实扣账单的分页无效。")
            paging[field] = result[field]
    if include_token_counts:
        paging["includes_cache_token_counts"] = True
    return {"currency": LEDGER_CURRENCY, "data": records, **paging}


def local_url(target):
    override = os.environ.get("CUAI_LOCAL_URL")
    if override:
        return override
    return base_url(read_env(target, ("BIND_HOST", "PORT")))


def local_origin(target):
    origin = local_url(target)
    parts = urlsplit(origin)
    if (not parts.hostname or parts.username is not None or parts.path not in {"", "/"} or parts.query
            or parts.fragment or not (parts.scheme == "https" or parts.scheme == "http" and is_loopback(parts.hostname))):
        raise ValueError("本站管理凭据只通过 HTTPS 或本机回环 HTTP 发送。")
    return origin.rstrip("/")


def read_private_json(path):
    with path.open() as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError("本站会话必须保存在仅本人可读的普通文件中。")
        return json.load(stream)


def save_local_session(target, origin, email, response, import_fingerprint=None):
    if (not isinstance(response, dict)
            or not valid_bearer(response.get("access_token"))
            or not valid_bearer(response.get("refresh_token"))
            or type(response.get("expires_in")) is not int or response["expires_in"] <= 0
            or not isinstance(response.get("token_type", "Bearer"), str)
            or response.get("token_type", "Bearer").lower() != "bearer"):
        raise ValueError("本站未返回完整的原生登录会话。")
    expires_at = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=response["expires_in"])
    session = {"origin": origin, "email": email, "access_token": response["access_token"],
               "refresh_token": response["refresh_token"], "expires_at": expires_at.isoformat(),
               "identity_verified": import_fingerprint is None}
    if import_fingerprint is None:
        save_private(target / LOCAL_SESSION, session)
    else:
        save_private(target / LOCAL_PENDING_SESSION, {**session, "import_fingerprint": import_fingerprint})
    return session


def check_local_identity(profile, email):
    if (not isinstance(profile, dict) or not isinstance(profile.get("email"), str)
            or profile["email"].strip().casefold() != email.strip().casefold()
            or profile.get("role") != "admin"):
        raise ValueError("本站原生会话未验证为当前配置的管理员。")


def login_local_session(target, origin, env):
    client = Client(origin)
    response = client.call("POST", "/api/v1/auth/login", {
        "email": env["ADMIN_EMAIL"], "password": env["ADMIN_PASSWORD"],
    })
    if not isinstance(response, dict):
        raise ValueError("本站未返回有效的登录响应。")
    if response.get("requires_2fa"):
        if not sys.stdin.isatty():
            raise RuntimeError("本站管理员需要本人完成二次验证，请在交互式终端运行 sync.py local-login --target 安装目录。")
        temporary = response.get("temp_token")
        if not valid_bearer(temporary):
            raise ValueError("本站未返回有效的二次验证会话。")
        code = getpass("本站管理员验证器 6 位验证码（不回显）：").strip()
        if re.fullmatch(r"[0-9]{6}", code) is None:
            raise ValueError("验证码必须为 6 位数字。")
        response = client.call("POST", "/api/v1/auth/login/2fa", {
            "temp_token": temporary, "totp_code": code,
        })
    check_local_identity(response.get("user"), env["ADMIN_EMAIL"])
    return save_local_session(target, origin, env["ADMIN_EMAIL"], response)


def import_local_session(target, origin, email, session_file):
    supplied = read_private_json(session_file)
    if (not isinstance(supplied, dict) or not valid_bearer(supplied.get("refresh_token"))
            or not valid_bearer(supplied.get("access_token"))
            or supplied.get("origin", origin) != origin or supplied.get("email", email) != email):
        raise ValueError("本人提供的本站原生会话无效或属于其他站点。")
    original_pair = json.dumps([supplied["access_token"], supplied["refresh_token"]])
    fingerprint = hashlib.sha256(original_pair.encode()).hexdigest()
    try:
        pending = read_private_json(target / LOCAL_PENDING_SESSION)
    except FileNotFoundError:
        pending = {}
    if not isinstance(pending, dict):
        raise ValueError("本站待验证会话文件无效。")
    if pending.get("import_fingerprint") == fingerprint:
        if pending.get("origin") != origin or pending.get("email") != email:
            raise ValueError("本站地址或管理员已变更，请提供当前站点的新会话文件。")
        if (pending.get("identity_verified") is not False or not valid_bearer(pending.get("access_token"))
                or not valid_bearer(pending.get("refresh_token"))):
            raise ValueError("本站待验证会话文件无效。")
        contract_timestamp(pending.get("expires_at"))
        session = pending
    else:
        profile = Client(origin, supplied["access_token"]).call("GET", "/api/v1/user/profile")
        check_local_identity(profile, email)
        response = Client(origin).call("POST", "/api/v1/auth/refresh", {
            "refresh_token": supplied["refresh_token"],
        })
        session = save_local_session(target, origin, email, response, import_fingerprint=fingerprint)
    profile = Client(origin, session["access_token"]).call("GET", "/api/v1/user/profile")
    check_local_identity(profile, email)
    session.pop("import_fingerprint", None)
    session["identity_verified"] = True
    save_private(target / LOCAL_SESSION, session)
    return session


def local_login(target, session_file=None):
    env = read_env(target, ("ADMIN_EMAIL", "ADMIN_PASSWORD"))
    origin = local_origin(target)
    with (target / ".cuai-local-session.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if session_file is None:
            session = login_local_session(target, origin, env)
        else:
            session = import_local_session(target, origin, env["ADMIN_EMAIL"], session_file)
        (target / LOCAL_PENDING_SESSION).unlink(missing_ok=True)
    return {"private_file": str(target / LOCAL_SESSION), "expires_at": session["expires_at"]}


def local_client(target):
    env = read_env(target, ("ADMIN_EMAIL", "ADMIN_PASSWORD"))
    origin = local_origin(target)
    with (target / ".cuai-local-session.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            session = read_private_json(target / LOCAL_SESSION)
        except FileNotFoundError:
            session = login_local_session(target, origin, env)
        if (not isinstance(session, dict) or session.get("origin") != origin
                or session.get("email") != env["ADMIN_EMAIL"]
                or session.get("identity_verified") is not True
                or not valid_bearer(session.get("access_token"))
                or not valid_bearer(session.get("refresh_token"))):
            raise ValueError("本站会话与当前站点或管理员不符，请本人重新运行 local-login。")
        expires_at = contract_timestamp(session.get("expires_at"))
        if expires_at <= dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=60):
            try:
                response = Client(origin).call("POST", "/api/v1/auth/refresh", {
                    "refresh_token": session["refresh_token"],
                })
            except RuntimeError as error:
                raise RuntimeError("本站登录会话刷新未完成（{}）；会话失效时请本人重新运行 sync.py local-login。".format(error)) from None
            session = save_local_session(target, origin, env["ADMIN_EMAIL"], response)
    client = Client(origin)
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
    checked_native_cny_ledger(profile)
    return local


def checked_native_cny_ledger(profile):
    if (not isinstance(profile, dict) or profile.get("cuai_only") is not True
            or profile.get("ledger_currency") != LEDGER_CURRENCY
            or profile.get("ledger_epoch") != LEDGER_EPOCH):
        raise ValueError("本站尚未确认人民币账本迁移完成；旧 USD 运行版不能导入 CNY 价卡。请先升级并迁移本站。")
    return profile


def require_native_cny_ledger(local):
    return checked_native_cny_ledger(local.call("GET", STATUS_ROUTE))


def read_sync_state(target):
    try:
        state = json.loads((target / STATE).read_text())
    except FileNotFoundError:
        return None
    if any(not valid_pool_id(gid) for gid in state["groups"]):
        raise ValueError("旧号池使用数字 ID，请显式迁移已有映射后再连接 CUAI v2。")
    if any(link.get("price_mode", "manual") not in PRICE_MODES for link in state["groups"].values()):
        raise ValueError("本站保存的定价模式无效。")
    return state


def native_import(group):
    if group["platform"] != "gemini":
        return group
    names = {m["name"] for m in group["models"]}
    models = []
    for model in group["models"]:
        base, _, effort = model["name"].rpartition("-")
        if base.startswith("gemini-") and base in names and effort in {"low", "medium", "high"}:
            continue  # Native Gemini uses the published base ID and its separate reasoning settings.
        models.append(model)
    return dict(group, models=models)


def prepare_snapshot(target, snapshot, state=None, selection=None):
    checked_catalog(snapshot)
    if state is None:
        state = read_sync_state(target)
    if state is None:
        state = {"user_id": snapshot["user_id"], "groups": {}, "last_success": None}
    if snapshot["user_id"] != state["user_id"]:
        raise ValueError("目录属于另一个 CUAI 账号。")
    if selection is None:
        selection = read_selection_config(target, state)
    selected = ({group["id"] for group in snapshot["groups"]} - set(selection["excluded"])
                if selection.get("mode") == "all_authorized" else set(selection["enabled"]))
    active_sources = {g["id"]: native_import(g) for g in snapshot["groups"] if g["id"] in selected and g["models"]}
    return state, selected, active_sources, selection["price_modes"]


def active_keys(key_data, user_id, expected, at, unavailable=None):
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
            if unavailable is not None:
                unavailable[gid] = ("deleted" if entry["status"] == "deleted" else
                                    "expired" if expired or entry["status"] == "expired" else "inactive")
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


def public_group_settings(source):
    return {target: source[field] for field, target in PUBLIC_GROUP_SETTINGS.items()
            if field in source}


def public_group_setting_defaults():
    return {
        "long_context_pricing_enabled": False,
        "allow_image_generation": False,
        "image_count_billing": False,
        "peak_rate_enabled": False,
        "peak_start": "",
        "peak_end": "",
        "peak_rate_multiplier": 1.0,
    }


def unsupported_public_group_settings(source, group_id):
    return [{"group_id": group_id, "field": field, "reason": reason}
            for field, reason in UNSUPPORTED_PUBLIC_GROUP_FIELDS.items() if field in source]


def update_group_routing(local, group, changes):
    contract_timestamp(group["updated_at"])
    result = local.call("PATCH", LOCAL_ROUTING_ROUTE, {
        "group_id": group["id"], "expected_updated_at": group["updated_at"], **changes,
    })
    saved = local.call("GET", "/api/v1/admin/groups/" + str(group["id"]))
    if contract_timestamp(saved["updated_at"]) != contract_timestamp(result["updated_at"]):
        raise RuntimeError("本站号池在路由更新后又被修改；下次同步会重新读取。")
    return saved


def local_models(group, source):
    allowlist = group.get("model_allowlist") or {}
    return priced_models(group, [m["name"] for m in source["models"]
                                 if not allowlist.get("enabled") or m["name"] in allowlist.get("models", [])])


def priced_models(group, offered):
    # Exact prices explicitly configured in this downstream group. New public
    # aliases never receive the CUAI purchase price or an unrelated fallback.
    priced = {model.lower(): model for card in group.get("model_pricing") or [] for model in card["models"]}
    preferred = set((group.get("model_allowlist") or {}).get("models") or [])
    by_model = {}
    for model in offered:
        if model.lower() in priced:
            by_model.setdefault(model.lower(), []).append(model)
    return [min(spellings, key=lambda model: (model not in preferred, model != priced[key], model))
            for key, spellings in by_model.items()]


def comparable_price_content(value):
    if isinstance(value, list):
        return [comparable_price_content(item) for item in value]
    if not isinstance(value, dict):
        return value
    fields = {}
    for key, item in value.items():
        if key in {"id", "channel_id", "pricing_id", "created_at", "updated_at"}:
            continue
        if item is None or item is False or item == "" or item == [] or item == {}:
            continue
        fields[key] = comparable_price_content(item)
    return fields


def apply_reference_prices(local, group, source, prices):
    management = local.call("GET", LOCAL_PRICING_ROUTE)
    matches = [item for item in management["groups"] if item["native_id"] == group["id"]]
    if len(matches) != 1 or matches[0]["id"] != group["name"]:
        raise ValueError("本站公开配置与托管号池不匹配。")
    current = matches[0]
    current_public = (current.get("pricing") or {}).get("public_price_cards") or []
    cards = reference_price_cards(source, prices, group.get("model_pricing") or [], current_public)
    needs_intervals = any(card.get("use_custom_intervals") for card in cards)
    desired_long_context = source.get("long_context_pricing_enabled")
    if desired_long_context is None and needs_intervals:
        desired_long_context = True
    unmapped = [model["name"] for model in prices["models"]
               if model["reference_price"] is not None and not reference_price_is_mappable(model["reference_price"])]
    public_input = {"models": [model for model in prices["models"] if model["name"] not in unmapped]}
    # Preserve untouched public cards, while the changed models contain only
    # the monetary dimensions CUAI actually published.
    # Carry only previously public one-hour prices, never private sale fields.
    changed = {pricing_name(model["name"]) for model in public_input["models"]}
    quoted_names = {pricing_name(m["name"]) for m in public_input["models"] if m["reference_price"] is not None}
    prior_hours = []
    for card in current_public:
        names = [name for name in card["models"] if pricing_name(name) in quoted_names]
        if not names or card.get("billing_mode", "token") != "token":
            continue
        prior_hours.append({"models": names, "cache_write_1h_price": card.get("cache_write_1h_price"),
                            "intervals": [{k: tier[k] for k in ("min_tokens", "max_tokens", "cache_write_1h_price")
                                           if k in tier} for tier in card.get("intervals") or []]})
    public_cards = reference_price_cards(source, public_input, prior_hours)
    for card in current_public:
        retained = [model for model in card["models"] if pricing_name(model) not in changed]
        if retained:
            item = copy.deepcopy(card)
            item["models"] = retained
            public_cards.append(item)
    if (comparable_price_content(group.get("model_pricing") or []) == comparable_price_content(cards)
            and comparable_price_content(current_public) == comparable_price_content(public_cards)
            and (desired_long_context is None or
                 group.get("long_context_pricing_enabled") is desired_long_context)):
        return group, False
    # The API compares the supplied group timestamp inside the same transaction
    # as the price write, so concurrent owner changes remain visible.
    if current.get("updated_at") != group.get("updated_at"):
        raise RuntimeError("本站号池已被修改，当前价格同步已停止；下次同步会重新读取。")
    contract_timestamp(current.get("updated_at"))
    payload = {"group": current["id"], "expected_version": current["version"],
               "expected_updated_at": current["updated_at"], "model_pricing": cards,
               "public_price_cards": public_cards}
    if desired_long_context is not None:
        payload["long_context_pricing_enabled"] = desired_long_context
    local.call("PATCH", LOCAL_PRICING_ROUTE, payload)
    saved = local.call("GET", "/api/v1/admin/groups/" + str(group["id"]))
    if (comparable_price_content(saved.get("model_pricing") or []) != comparable_price_content(cards)
            or (desired_long_context is not None
                and saved.get("long_context_pricing_enabled") is not desired_long_context)):
        raise RuntimeError("本站未确认公开参考价写入，当前同步已停止。")
    published = local.call("GET", LOCAL_PRICING_ROUTE)
    saved_public = next((item.get("pricing", {}).get("public_price_cards", [])
                         for item in published["groups"] if item["native_id"] == group["id"]), None)
    if comparable_price_content(saved_public) != comparable_price_content(public_cards):
        raise RuntimeError("本站未确认公开参考价展示更新，当前同步已停止。")
    return saved, True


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
                              "previous_name": source.get("previous_name", source["name"])[:128].rstrip(),
                              "models": [model["name"] for model in source["models"]]} if source else {"models": []}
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
    models jsonb;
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
        -- A new native group has no console metadata yet. Reuse migration
        -- 253's identity scheme, hidden until the owner publishes it.
        IF spec IS NULL AND NOT (catalog ? native.name) THEN
            public_id := 'svc_' || substr(replace(gen_random_uuid()::text, '-', ''), 1, 24);
            entry := jsonb_build_object('public_id', public_id, 'public_name', 'AI ' || upper(right(public_id, 4)),
                                        'visible', false);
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
            IF spec ? 'name' AND entry->>'public_name' = spec->>'previous_name' THEN
                entry := entry || jsonb_build_object('name', spec->>'name', 'public_name', spec->>'name');
            END IF;
            entry := jsonb_build_object('name', entry->>'public_name', 'platform', spec->'platform',
                'pool_type', 'stable', 'catalog_models', spec->'models') || entry;
            models := spec->'models';
            entry := entry || jsonb_build_object('catalog_models', models);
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


def gpt_image_models(source):
    if source["platform"] != "openai":
        return []
    return [m["name"] for m in source["models"] if m["name"].lower().startswith("gpt-image-")]


def ensure_local_group(local, groups_by_id, name, source, link, state_file, state):
    if link["group_id"] is None:
        group = next((item for item in groups_by_id.values() if item["name"] == name), None)
        if group is None:
            payload = {
                "name": name, "description": source["name"], "platform": source["platform"],
                "rate_multiplier": 1, "subscription_type": "standard", "is_exclusive": True,
            }
            # Initialize only. Existing sale multipliers always belong to the station owner.
            if (source.get("allow_image_generation") and source.get("image_count_billing")
                    and gpt_image_models(source)):
                payload.update(allow_image_generation=True, image_count_billing=True,
                               image_rate_independent=True, image_rate_multiplier=1)
            group = local.call("POST", "/api/v1/admin/groups", payload, "relay-create-group-" + name)
        link["group_id"] = group["id"]
        groups_by_id[group["id"]] = group
        save_private(state_file, state)
    group = groups_by_id.get(link["group_id"])
    if group is None or group["name"] != name or group["platform"] != source["platform"]:
        raise ValueError("本地号池已删除或协议不同，需要显式核对映射。")
    settings = public_group_settings(source)
    previous = link.get("public_group_settings") or {}
    updates = {field: value for field, value in settings.items() if group.get(field) != value}
    # v1.5.1 recorded the initial source name only in the group description.
    old_name = link.setdefault("source_name", group.get("description") or source["name"])
    if old_name != source["name"] and group.get("description") == old_name:
        updates["description"] = source["name"]
    defaults = public_group_setting_defaults()
    for field, old_value in list(previous.items()):
        if field not in defaults:
            previous.pop(field, None)
            continue
        if field in settings:
            continue
        if group.get(field) == old_value:
            updates[field] = defaults[field]
        else:
            # The operator changed the setting after the last public sync.
            # Preserve that local change and stop tracking this field.
            previous.pop(field, None)
    if updates:
        auto_disabled = group["status"] == "inactive" and link.get("group_disabled_at") == group["updated_at"]
        save_private(state_file, state)
        group = update_local(local, "groups", group, updates)
        groups_by_id[group["id"]] = group
        if any(group.get(field) != value for field, value in updates.items()):
            raise RuntimeError("本站未确认公开分组设置已写入。")
        if auto_disabled and group["status"] == "inactive":
            link["group_disabled_at"] = group["updated_at"]
    for field, value in settings.items():
        previous[field] = value
    link["public_group_settings"] = previous
    save_private(state_file, state)
    if link.get("initializing"):
        if group["status"] != "inactive":
            # The legacy local create endpoint starts groups active. It has
            # no account at this point; only bind a key after disabling it.
            group = update_group_routing(local, group, {"status": "inactive"})
            if group["status"] != "inactive":
                raise RuntimeError("本站未确认新号池已停用；未绑定模型 Key。")
            groups_by_id[group["id"]] = group
        del link["initializing"]
        save_private(state_file, state)
    return group


def ensure_local_account(local, accounts_by_id, group, source, name, owner, models, key, link, state_file, state,
                         activate=True, openai_default=True):
    credential = {"base_url": BASE, "api_key": key}
    extra = {"cuai_relay_source": owner, "cuai_models": models}
    passthrough = {"anthropic": "anthropic_passthrough", "openai": "openai_passthrough"}.get(source["platform"])
    if passthrough == "anthropic_passthrough":
        extra[passthrough] = True
    fingerprint = hashlib.sha256(key.encode()).hexdigest()
    account = accounts_by_id.get(link["account_id"])
    created = False
    if link["account_id"] is None:
        account = next((item for item in accounts_by_id.values() if item["name"] == name), None)
        if account is None:
            if not activate and group["status"] != "inactive" and not link.get("local_group"):
                raise RuntimeError("未定价的新连接须先停用所属号池。")
            if passthrough == "openai_passthrough":
                extra[passthrough] = openai_default
            link["account_initializing"] = True
            save_private(state_file, state)
            result = local.call("POST", "/api/v1/admin/accounts", {
                "name": name, "platform": source["platform"], "type": "apikey", "credentials": credential,
                "extra": extra, "group_ids": [group["id"]], "concurrency": MANAGED_ACCOUNT_CONCURRENCY, "priority": 1,
                "expires_at": 1, "auto_pause_on_expired": True,
            }, "relay-create-account-" + name)
            link["account_id"] = result["id"]
            save_private(state_file, state)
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
            or group["id"] not in (account.get("group_ids") or [])
            or (link.get("account_initializing") and account["group_ids"] != [group["id"]])
            or (account.get("extra") or {}).get("cuai_relay_source") != owner):
        raise ValueError("本地连接已删除或关联发生变更，需要核对本站映射。")
    initialized = False
    if link.get("account_initializing"):
        expiry = account.get("expires_at")
        if expiry is not None:
            if not ((type(expiry) is int and expiry == 1) or
                    (isinstance(expiry, str) and re.fullmatch(r"[0-9-]+T[0-9:]+(?:\.0+)?(?:Z|[+-]\d\d:\d\d)", expiry)
                     and contract_timestamp(expiry) == dt.datetime.fromtimestamp(1, dt.timezone.utc))):
                raise ValueError("初始化连接的临时过期时间已被修改，请核对本站映射。")
            # The existing create endpoint commits an account before binding
            # groups. Expiry protects that interval; this single UPDATE makes
            # it inactive while removing only our temporary expiry.
            account = update_local(local, "accounts", account, {"status": "inactive", "expires_at": 0})
            accounts_by_id[account["id"]] = account
            if account["status"] != "inactive" or account.get("expires_at") is not None:
                raise RuntimeError("本站未确认初始化连接已停用并清除临时过期时间。")
        elif account["status"] != "inactive":
            raise ValueError("初始化连接的过期保护已变化，请核对本站映射。")
        link["account_disabled_at"] = account["updated_at"]
        initialized = True
        link.pop("account_initializing")
        save_private(state_file, state)
    existing = account.get("extra") or {}
    auto_disabled = bool(link.get("account_disabled_at") and account["status"] == "inactive"
                         and account["updated_at"] == link["account_disabled_at"])
    desired = {**existing, **extra}
    if passthrough in existing:
        desired[passthrough] = existing[passthrough]
    # A reconnect of an RC3 public-ID mapping can retain local sale cards,
    # while obsolete automatically imported CUAI cost metadata is discarded.
    desired.pop("cuai_upstream_cost_pricing", None)
    desired.pop("cuai_upstream_cost_metadata", None)
    desired = merge_public_model_capabilities(source, desired, link)
    updates = {}
    if account.get("concurrency") != MANAGED_ACCOUNT_CONCURRENCY:
        updates["concurrency"] = MANAGED_ACCOUNT_CONCURRENCY
    if existing != desired:
        updates["extra"] = desired
    if (link.get("key_fingerprint") != fingerprint or (account.get("credentials") or {}).get("base_url") != BASE
            or (account.get("credentials_status") or {}).get("has_api_key") is False):
        # The update API replaces non-secret fields. Preserve its redacted
        # connection settings, but never write old or masked secrets back.
        updates["credentials"] = {
            **{field: value for field, value in (account.get("credentials") or {}).items()
               if field not in SENSITIVE_CREDENTIAL_KEYS},
            **credential,
        }
    if activate and auto_disabled:
        updates["status"] = "active"
    if updates:
        account = update_local(local, "accounts", account, updates)
        accounts_by_id[account["id"]] = account
    if account.get("concurrency") != MANAGED_ACCOUNT_CONCURRENCY:
        raise RuntimeError("本站未确认 CUAI 托管连接的并发上限为 9999。")
    if passthrough and (account.get("extra") or {}).get(passthrough) != desired.get(passthrough):
        raise RuntimeError("本站未确认 CUAI 托管连接的透传设置。")
    if not activate:
        if account["status"] != "inactive":
            account = update_local(local, "accounts", account, {"status": "inactive"})
            accounts_by_id[account["id"]] = account
            link["account_disabled_at"] = account["updated_at"]
            updates["status"] = "inactive"
        elif auto_disabled:
            link["account_disabled_at"] = account["updated_at"]
        if account["status"] != "inactive":
            raise RuntimeError("本站未确认未定价连接已停用。")
    else:
        link.pop("account_disabled_at", None)
    link["key_fingerprint"] = fingerprint
    link.pop("disabled_by_sync", None)
    return account, bool(updates or created or initialized)


def merge_public_model_capabilities(source, extra, link):
    """Update public capabilities we own; missing fields and local edits remain."""
    field_map = {
        "reasoning": "reasoning", "reasoning_efforts": "supported_reasoning_levels",
        "default_reasoning_effort": "default_reasoning_level", "input_modalities": "input_modalities",
        "context_window": "context_window", "max_context_window": "max_context_window",
        "max_output_tokens": "max_output_tokens",
    }
    desired = copy.deepcopy(extra)
    snapshot = copy.deepcopy(desired.get("upstream_model_metadata") or {})
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("models", {}), dict):
        raise ValueError("本站模型能力快照格式无效。")
    metadata = snapshot.setdefault("models", {})
    workflows = copy.deepcopy(desired.get("cuai_relay_client_workflows") or {})
    if not isinstance(workflows, dict):
        raise ValueError("本站客户端工作流配置格式无效。")
    owned = link.setdefault("public_model_capabilities", {})
    published = {model["name"] for model in source["models"]}
    for name in owned.keys() - published:
        previous = owned.pop(name)
        record = copy.deepcopy(metadata.get(name) or {})
        if not isinstance(record, dict):
            raise ValueError("本站模型能力记录格式无效。")
        for field, value in previous.items():
            if field == "client_workflows":
                if workflows.get(name) == value:
                    workflows.pop(name, None)
            elif record.get(field) == value:
                record.pop(field, None)
        if not record or record == {"id": name}:
            metadata.pop(name, None)
        elif name in metadata:
            metadata[name] = record
    for model in source["models"]:
        name = model["name"]
        values = {target: copy.deepcopy(model[field]) for field, target in field_map.items() if field in model}
        previous = owned.setdefault(name, {})
        record = copy.deepcopy(metadata.get(name) or {"id": name})
        if not isinstance(record, dict):
            raise ValueError("本站模型能力记录格式无效。")
        for field, value in values.items():
            if field not in record or record[field] == value or record[field] == previous.get(field):
                record[field] = value
                previous[field] = copy.deepcopy(value)
        if values and record != metadata.get(name):
            metadata[name] = record
        if "client_workflows" in model:
            value = model["client_workflows"]
            if name not in workflows or workflows[name] == value or workflows[name] == previous.get("client_workflows"):
                workflows[name] = copy.deepcopy(value)
                previous["client_workflows"] = copy.deepcopy(value)
    if (metadata or extra.get("upstream_model_metadata")) and snapshot != extra.get("upstream_model_metadata"):
        snapshot.setdefault("source", "cuai_relay_public")
        desired["upstream_model_metadata"] = snapshot
    if workflows:
        desired["cuai_relay_client_workflows"] = workflows
    else:
        desired.pop("cuai_relay_client_workflows", None)
    return desired


def stop_local(local, records, resource, link, identifier, flag, state_file, state):
    record = records.get(link[identifier])
    if record is None or record["status"] != "active":
        return False
    if resource == "groups":
        updated = update_group_routing(local, record, {"status": "inactive"})
    else:
        updated = update_local(local, resource, record, {"status": "inactive"})
    if updated["status"] != "inactive":
        raise RuntimeError("本站未确认由同步停用的号池或连接已停止。")
    link[flag] = updated["updated_at"]
    records[record["id"]] = updated
    save_private(state_file, state)
    return True


def stop_managed_pool(local, groups, accounts, gid, link, state_file, state, *, clear_capabilities=True):
    group = groups.get(link["group_id"])
    account = accounts.get(link["account_id"])
    owned = not link.get("local_group")
    if owned and group and group["name"] != managed_name(state["user_id"], gid):
        raise ValueError("本地号池归属发生变更，需要核对本站映射。")
    group_stopped = owned and stop_local(local, groups, "groups", link, "group_id",
                               "group_disabled_at", state_file, state)
    if account and (account["type"] != "apikey" or link["group_id"] not in (account.get("group_ids") or [])
                    or (account.get("extra") or {}).get("cuai_relay_source") != {
                        "user_id": state["user_id"], "group_id": gid,
                    }):
        raise ValueError("本地连接归属或绑定发生变更，需要核对本站映射。")
    account_stopped = stop_local(local, accounts, "accounts", link, "account_id",
                                 "account_disabled_at", state_file, state)
    cleared = False
    for resource, records, identifier, flag in (
            ("groups", groups, "group_id", "group_disabled_at"),
            ("accounts", accounts, "account_id", "account_disabled_at")):
        record = records.get(link[identifier])
        if resource == "groups" and not owned:
            continue
        if record is None:
            continue
        if resource == "groups":
            if record["status"] != "inactive":
                raise RuntimeError("本站未确认撤回号池已停用；未清空模型路由。")
            allowlist = record.get("model_allowlist") or {}
            payload = {"model_allowlist": {**allowlist, "enabled": False, "models": []}}
            if allowlist.get("enabled") is False and not allowlist.get("models"):
                continue
        else:
            extra = record.get("extra") or {}
            desired = merge_public_model_capabilities({"models": []}, extra, link) if clear_capabilities else dict(extra)
            desired["cuai_models"] = []
            if extra == desired:
                continue
            payload = {"extra": desired}
        auto_disabled = record["status"] == "inactive" and link.get(flag) == record["updated_at"]
        updated = (update_group_routing(local, record, payload) if resource == "groups"
                   else update_local(local, resource, record, payload))
        if resource == "groups":
            saved = updated.get("model_allowlist") or {}
            empty = updated["status"] == "inactive" and saved.get("enabled") is False and not saved.get("models")
        else:
            empty = (updated.get("extra") or {}).get("cuai_models") == []
        if not empty:
            raise RuntimeError("本站未确认已清空撤回号池的模型目录。")
        records[record["id"]] = updated
        if auto_disabled:
            link[flag] = updated["updated_at"]
        save_private(state_file, state)
        cleared = True
    return group_stopped or account_stopped or cleared


def stop_managed_pools(local, groups, accounts, pool_ids, state_file, state, stopped=None):
    changed, invalid = 0, []
    for gid in sorted(pool_ids):
        try:
            did_stop = stop_managed_pool(local, groups, accounts, gid, state["groups"][gid], state_file, state)
            changed += did_stop
            if did_stop and stopped is not None:
                stopped.add(gid)
        except ValueError as error:
            invalid.append(str(error))
    if invalid:
        raise ValueError("；".join(invalid))
    return changed


def snapshot_changes(state, snapshot, price_snapshot, selected, stopped):
    prices = {group["id"]: group for group in price_snapshot["groups"]}
    observed = {}
    for group in snapshot["groups"]:
        if group["id"] not in selected:
            continue
        observed[group["id"]] = {
            "name": group["name"],
            "settings": {k: group[k] for k in PUBLIC_GROUP_OPTIONAL_FIELDS | {"platform"} if k in group},
            "capabilities": {m["name"]: {k: v for k, v in m.items() if k in PUBLIC_MODEL_FIELDS}
                             for m in group["models"]},
            "models": sorted(model["name"] for model in group["models"]),
            "reference_prices": {
                model["name"]: copy.deepcopy(model["reference_price"])
                for model in prices[group["id"]]["models"]
            },
        }
    previous = state.get("upstream_observed", {})
    previous_ids = (set(previous) if "upstream_observed" in state
                    else set(state["groups"]) if state.get("last_success") else set())
    changes = {
        "new_pools": sorted(observed.keys() - previous_ids),
        "removed_pools": sorted(previous_ids - observed.keys()),
        "stopped_pools": sorted(stopped),
        "models_added": [], "models_removed": [], "reference_price_changes": [],
        "renamed_pools": [], "settings_changed": [], "capabilities_changed": [],
    }
    for gid in sorted(observed.keys() & previous.keys()):
        before, after = previous[gid], observed[gid]
        old_name = before.get("name") or state["groups"].get(gid, {}).get("source_name")
        if old_name and old_name != after["name"]:
            changes["renamed_pools"].append({"group_id": gid, "from": old_name, "to": after["name"]})
        if "settings" in before and before["settings"] != after["settings"]:
            fields = sorted(k for k in before["settings"].keys() | after["settings"].keys()
                            if before["settings"].get(k) != after["settings"].get(k))
            changes["settings_changed"].append({"group_id": gid, "fields": fields})
        old_caps = before.get("capabilities", {})
        for field, models in (
            ("capabilities_changed", {m for m in old_caps.keys() & after["capabilities"].keys()
                                      if old_caps[m] != after["capabilities"][m]}),
            ("models_added", set(after["models"]) - set(before["models"])),
            ("models_removed", set(before["models"]) - set(after["models"])),
            ("reference_price_changes", {
                model for model in after["reference_prices"].keys() & before["reference_prices"].keys()
                if after["reference_prices"][model] != before["reference_prices"][model]
            }),
        ):
            if models:
                changes[field].append({"group_id": gid, "models": sorted(models)})
    return observed, changes


def pool_review(state, sources, selection, accept=None, initial_selection=()):
    """An approved pool stays approved until withdrawal. Never grant a deleted key."""
    previous = state.get("upstream_observed", state["groups"])
    pending = {}
    for gid, group in sources.items():
        prior = state.get("pending_pools", {}).get(gid, {})
        link = state["groups"].get(gid, {})
        old_platform = link.get("platform") or previous.get(gid, {}).get("settings", {}).get("platform")
        if link and old_platform and old_platform != group["platform"]:
            pending[gid] = {"name": group["name"], "reason": "protocol_changed",
                            "platform": group["platform"], "previous_platform": old_platform,
                            "message": "协议变更，旧连接已暂停。请用 adopt 指定同协议的本站号池。"}
            continue
        if gid == accept or (link.get("local_group") and not link.get("account_id") and not prior):
            continue
        if prior.get("reason") == "deleted":
            pending[gid] = {**prior, "name": group["name"]}
            continue
        reason = prior.get("reason")
        if gid not in previous or not previous[gid].get("models", True):
            if gid in state["groups"]:
                reason = "reopened"
            elif selection.get("mode") == "all_authorized" and gid not in initial_selection:
                reason = "new"
        if reason in ("new", "reopened"):
            pending[gid] = {"name": group["name"], "reason": reason,
                            "message": ("号池恢复开放" if reason == "reopened" else "发现新号池")
                                       + "，请决定是否接入。"}
    return pending


def import_snapshot(target, snapshot, price_snapshot, local, at, state, selected, sources, keys, price_modes,
                    pre_stopped=(), pending_pools=None):
    state_file = target / STATE
    changed = 0
    waiting = []
    waiting_for_local_pricing = []
    image_settings = []
    stopped_pools = set(pre_stopped)
    observed, changes = snapshot_changes(state, snapshot, price_snapshot, selected, stopped_pools)
    if state["groups"] or keys:
        groups_by_id = {group["id"]: group for group in local.all("/api/v1/admin/groups")}
        accounts_by_id = {account["id"]: account for account in local.all("/api/v1/admin/accounts")}
        changed += stop_managed_pools(local, groups_by_id, accounts_by_id,
                                      state["groups"].keys() - keys.keys(), state_file, state, stopped_pools)
    openai_default = read_selection_config(target, state).get("openai_passthrough_default", True)
    prepared = {}
    reference_groups = {group["id"]: group for group in price_snapshot["groups"]}
    unmapped_reference_models = []
    unsupported_public_settings = []
    for gid in sorted(selected):
        if gid in reference_groups and gid not in keys:
            _, unmapped = reference_pricing_plan(reference_groups[gid], ())
            unmapped_reference_models.extend({"group_id": gid, "model": model} for model in unmapped)
    for gid in keys:
        source = sources[gid]
        name = managed_name(state["user_id"], gid)
        link = state["groups"].get(gid)
        created = link is None
        if created:
            if any(item["name"] == name for item in groups_by_id.values()):
                raise ValueError("本地号池名称冲突，请核对本站映射。")
            link = {"group_id": None, "account_id": None, "initializing": True,
                    "price_mode": price_modes.get(gid, "manual")}
            state["groups"][gid] = link
            save_private(state_file, state)
        link["platform"] = source["platform"]
        if link.get("local_group"):
            group = groups_by_id.get(link["group_id"])
            if not group or group["platform"] != source["platform"]:
                raise ValueError("本站目标组身份或协议已变化，请重新核对。")
            prepared[gid] = (group, link, link["connection_name"], created)
            continue
        link["price_mode"] = price_modes.get(gid, link.get("price_mode", "manual"))
        group = ensure_local_group(local, groups_by_id, name, source, link, state_file, state)
        unsupported_public_settings.extend(unsupported_public_group_settings(source, gid))
        prepared[gid] = (group, link, name, created)
    initialized = set()
    if state["groups"]:
        managed = {}
        for gid, link in state["groups"].items():
            group = groups_by_id.get(link["group_id"])
            if not link.get("local_group") and group and group["name"] == managed_name(state["user_id"], gid):
                # Older managed groups can still be missing an identity after
                # deselection. Repair the index without giving them a listing.
                managed[group["id"]] = sources[gid] if gid in prepared else None
                if gid in prepared and link["source_name"] != sources[gid]["name"]:
                    managed[group["id"]] = dict(sources[gid], previous_name=link["source_name"])
        initialized = initialize_public_catalog(target, groups_by_id, managed)
        for gid in prepared:
            state["groups"][gid]["source_name"] = sources[gid]["name"]
    for gid, key in keys.items():
        source = sources[gid]
        group, link, name, created = prepared[gid]
        disabled_at = link.get("group_disabled_at")
        restore = bool(disabled_at and group["status"] == "inactive" and group["updated_at"] == disabled_at)
        link.pop("group_disabled_by_sync", None)
        if not restore:
            link.pop("group_disabled_at", None)
        price_changed = False
        offered = [model["name"] for model in source["models"]]
        preferred = set((group.get("model_allowlist") or {}).get("models") or [])
        pricing_plan, unmapped = reference_pricing_plan(
            {"models": [row for row in reference_groups[gid]["models"] if row["name"] in offered]}, preferred)
        unmapped_reference_models.extend({"group_id": gid, "model": model} for model in unmapped)
        if link["price_mode"] == "follow_cuai_reference":
            quoted = {model["name"] for model in pricing_plan["models"]
                      if reference_price_is_mappable(model["reference_price"])}
            if quoted:
                group, price_changed = apply_reference_prices(local, group, source, pricing_plan)
                groups_by_id[group["id"]] = group
            offered = [model for model in offered if model in quoted]
        if restore and price_changed:
            # A new price needs the operator's approval before restarting a pool
            # that previously stopped selling.
            restore = False
            link.pop("group_disabled_at", None)
        available = priced_models(group, offered)
        if link["price_mode"] == "manual":
            priced = {model.lower() for model in available}
            pending = sorted(model for model in offered if model.lower() not in priced)
            if pending:
                waiting_for_local_pricing.append({"group_id": gid, "models": pending})
        updates = {}
        stopped = False
        # Only the original managed group belongs to the synchronizer. Additional
        # native bindings keep their own prices, visibility and access policies.
        bound = accounts_by_id.get(link["account_id"], {}).get("group_ids") or []
        shared = []
        for other_id in bound:
            other = groups_by_id.get(other_id)
            if other and other_id != group["id"] and other["platform"] == source["platform"]:
                shared.extend(local_models(other, source))
        if link.get("local_group"):
            available = local_models(group, source)
        elif available:
            desired = {"enabled": True, "models": available}
            if group.get("model_allowlist") != desired:
                updates["model_allowlist"] = desired
            if updates:
                group = update_group_routing(local, group, updates)
                groups_by_id[group["id"]] = group
        else:
            if shared:
                stopped = stop_local(local, groups_by_id, "groups", link, "group_id",
                                     "group_disabled_at", state_file, state)
            else:
                stopped = stop_managed_pool(local, groups_by_id, accounts_by_id, gid, link, state_file, state,
                                            clear_capabilities=False)
            if stopped:
                stopped_pools.add(gid)
            group = groups_by_id[group["id"]]
            waiting.append(gid)
        owner = {"user_id": state["user_id"], "group_id": gid}
        connection_models = list(dict.fromkeys(available + shared))
        account, account_changed = ensure_local_account(
            local, accounts_by_id, group, source, name, owner, connection_models, key, link, state_file, state,
            activate=bool(connection_models), openai_default=openai_default,
        )
        restored = bool(available and restore and account["status"] == "active")
        if restored:
            group = update_group_routing(local, group, {"status": "active"})
            link.pop("group_disabled_at", None)
        if available and (group["status"] != "active" or account["status"] != "active"):
            waiting.append(gid)
        images = gpt_image_models(source)
        if images:
            # Configuration readback only: no API keys, upstream details or inferred tool support.
            image_settings.append({
                "group_id": gid, "name": source["name"],
                "models_in_local_group": [m for m in images if m in available],
                "models_not_in_local_group": [m for m in images if m not in available],
                "group_active": group["status"] == "active",
                "account_active": account["status"] == "active",
                "schedulable": account.get("schedulable"),
                "allow_image_generation": group.get("allow_image_generation"),
                "image_count_billing": group.get("image_count_billing"),
                "image_rate_independent": group.get("image_rate_independent"),
                "image_rate_multiplier": group.get("image_rate_multiplier"),
            })
        changed += bool(created or price_changed or group["id"] in initialized
                        or updates or account_changed or restored or stopped)
    state["last_success"] = at.isoformat()
    state["catalog_view"] = snapshot.get("catalog_view", "legacy")
    state["revision"] = snapshot["revision"]
    state["reference_revision"] = price_snapshot["revision"]
    changes["stopped_pools"] = sorted(stopped_pools)
    state["upstream_observed"] = observed
    state["pending_pools"] = pending_pools or {}
    if any(changes.values()):
        state["last_changes"] = changes
        state["last_change_at"] = state["last_success"]
    state["waiting_for_local_activation"] = sorted(waiting)
    state["gpt_images"] = image_settings
    state["waiting_for_local_pricing"] = sorted(waiting_for_local_pricing, key=lambda item: item["group_id"])
    state["unmapped_reference_models"] = unmapped_reference_models
    state["unpriced_reference_models"] = [
        {"group_id": gid, "model": row["name"]}
        for gid in sorted(keys) if state["groups"][gid]["price_mode"] == "follow_cuai_reference"
        for row in reference_groups[gid]["models"] if row["reference_price"] is None
    ]
    save_private(state_file, state)
    return {"updated_groups": changed, "selected_groups": sorted(selected),
            "gpt_images": image_settings,
            "catalog_view": state["catalog_view"],
            "pending_pools": state["pending_pools"],
            "unavailable_selected_groups": sorted(selected - keys.keys() - {
                gid for gid, item in state["pending_pools"].items() if item["reason"] in ("new", "reopened")
            }),
            "waiting_for_local_activation": state["waiting_for_local_activation"], "revision": snapshot["revision"],
            "waiting_for_local_pricing": state["waiting_for_local_pricing"],
            "unpriced_reference_models": state["unpriced_reference_models"],
            "reference_revision": price_snapshot["revision"],
            "unpublished_price_dimensions": [
                item for item in unpublished_price_dimensions(price_snapshot) if item["group_id"] in selected
            ],
            "unmapped_reference_models": unmapped_reference_models,
            "unsupported_public_settings": unsupported_public_settings,
            "changes": changes,
            "last_success": state["last_success"], "real_model_call_verified": False}


def adopt_pool(target, local, state, source, group_id, confirm):
    gid = source["id"]
    groups = {g["id"]: g for g in local.all("/api/v1/admin/groups")}
    group = groups.get(group_id)
    if not group or group["platform"] != source["platform"] or not local_models(group, source):
        raise ValueError("请选择同协议、已手填对应模型价卡且允许该模型的本站号池。")
    if any(link["group_id"] == group_id for link in state["groups"].values()):
        raise ValueError("目标号池已有托管映射。")
    previous = state["groups"].get(gid)
    accounts = {a["id"]: a for a in local.all("/api/v1/admin/accounts")}
    name = managed_name(state["user_id"], gid) + "-local-" + str(group_id)
    if any(a["name"] == name for a in accounts.values()):
        raise ValueError("目标连接名称冲突，未接管任何已有账号。")
    plan = {"pool_id": gid, "target_group_id": group_id, "platform": group["platform"],
            "rate_multiplier": group["rate_multiplier"], "priced_models": local_models(group, source),
            "old_group_id": previous and previous["group_id"], "confirmed": confirm}
    if not confirm:
        return plan
    if previous:
        stop_managed_pool(local, groups, accounts, gid, previous, target / STATE, state)
        state.setdefault("retired_bindings", []).append({"pool_id": gid, "group_id": previous["group_id"],
                                                          "account_id": previous["account_id"]})
    state["groups"][gid] = {"group_id": group_id, "local_group": group["name"], "platform": group["platform"],
                            "connection_name": name, "account_id": None, "price_mode": "manual"}
    state["pending_pools"].pop(gid)
    save_private(target / STATE, state)
    return plan


def synchronize(target, local=None, *, all_authorized=False, follow_new=False, accept=None, decline=None,
                renew=None, adopt=None, confirm=False):
    if all_authorized and follow_new:
        raise ValueError("follow-all 和 follow-new 不能同时使用。")
    with (target / ".cuai-sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if local is None:
            local = bound_local_client(target)
        else:
            require_native_cny_ledger(local)
        state = read_sync_state(target)
        decision = accept or decline
        if decision and (not valid_pool_id(decision) or decision not in (state or {}).get("pending_pools", {})):
            raise ValueError("请先用 review 核对待处理公开号池 ID。")
        selection = None
        remote = None
        prefetched_snapshot = None
        prefetched_prices = None
        deselected_updates = 0
        stopped = set()
        if follow_new:
            # A manual enabled list is deliberately not expanded by ordinary
            # `once`/`watch`.  Migrate it only after a complete public
            # catalog (and its reference prices) has been validated, so a
            # temporary CUAI outage cannot change the saved selection.
            previous = read_selection_config(target, state or {"groups": {}})
            remote = relay_client(target)
            prefetched_snapshot = catalog_snapshot(remote, state)
            prefetched_prices = checked_reference_prices(
                remote.call("GET", REFERENCE_PRICES_ROUTE + "?currency=" + LEDGER_CURRENCY), prefetched_snapshot)
            visible = {group["id"] for group in prefetched_snapshot["groups"]}
            if previous.get("mode") == "all_authorized":
                excluded = list(previous["excluded"])
            else:
                excluded = sorted(visible - set(previous["enabled"]))
            selection = {"mode": "all_authorized", "excluded": excluded,
                         "price_modes": previous["price_modes"]}
            if "openai_passthrough_default" in previous:
                selection["openai_passthrough_default"] = previous["openai_passthrough_default"]
            save_private(target / SELECTION, selection)
        elif all_authorized:
            previous = read_selection_config(target, state or {"groups": {}})
            selection = {"mode": "all_authorized", "excluded": previous.get("excluded", []),
                         "price_modes": previous["price_modes"]}
            if "openai_passthrough_default" in previous:
                selection["openai_passthrough_default"] = previous["openai_passthrough_default"]
            save_private(target / SELECTION, selection)
        if state is not None:
            if selection is None:
                selection = read_selection_config(target, state)
            deselected = (state["groups"].keys() & set(selection["excluded"])
                          if selection.get("mode") == "all_authorized"
                          else state["groups"].keys() - set(selection["enabled"]))
            if deselected and not adopt:
                local = local or bound_local_client(target)
                groups = {group["id"]: group for group in local.all("/api/v1/admin/groups")}
                accounts = {account["id"]: account for account in local.all("/api/v1/admin/accounts")}
                deselected_updates = stop_managed_pools(local, groups, accounts, deselected,
                                                        target / STATE, state, stopped)
        client = remote or relay_client(target)
        snapshot = prefetched_snapshot or catalog_snapshot(client, state)
        prices = prefetched_prices or checked_reference_prices(
            client.call("GET", REFERENCE_PRICES_ROUTE + "?currency=" + LEDGER_CURRENCY), snapshot)
        state, selected, sources, price_modes = prepare_snapshot(target, snapshot, state, selection)
        if selection is None:
            selection = read_selection_config(target, state)
        if decision and decision not in sources:
            raise ValueError("该池已撤回、没有可用模型或不在选择范围，未执行本次决定。")
        if decline:
            if selection.get("mode") == "all_authorized":
                selection["excluded"].append(decline)
            else:
                selection["enabled"].remove(decline)
            save_private(target / SELECTION, selection)
            selected.remove(decline)
            sources.pop(decline)
        initial = ()
        if not state.get("last_success"):
            if all_authorized:
                initial = selected
            elif follow_new:
                initial = previous.get("enabled", [])
        # Older installations may lack a saved platform. Use their native binding
        # before reconciliation so a protocol change cannot reissue a wrong key.
        if any(g in sources and not v.get("platform") for g, v in state["groups"].items()):
            platforms = {g["id"]: g["platform"] for g in local.all("/api/v1/admin/groups")}
            for link in state["groups"].values():
                link.setdefault("platform", platforms.get(link["group_id"]))
        pending = pool_review(state, sources, selection, accept, initial)
        if accept in pending and not adopt:
            raise ValueError("协议已变化，请用 adopt 指定同协议目标号池。")
        if adopt:
            return adopt_pool(target, local, state, sources[accept], adopt, confirm)
        if renew:
            if state["pending_pools"][accept]["reason"] != "deleted":
                raise ValueError("仅可续接已删除的托管 Key。")
            auth = read_private_json(target / AUTHORIZATION)
            if not positive_id(auth.get("id")):
                raise ValueError("本站缺少有效安装授权编号。")
            owner, route = owner_session(*renew)
            receipt = owner.call("POST", f"{route}/{auth['id']}/pools/{accept}/renew", {})
            if receipt.get("group_id") != accept or type(receipt.get("renewed")) is not bool:
                raise RuntimeError("主站未确认单池续接。")
        for gid in pending:
            sources.pop(gid)
        local = local or bound_local_client(target)
        at = dt.datetime.now(dt.timezone.utc)
        keys = {}
        if sources:
            key_data = client.call("POST", KEYS_ROUTE, {"group_ids": sorted(sources)})
            unavailable = {}
            keys = active_keys(key_data, state["user_id"], sources, at, unavailable)
            for gid, reason in unavailable.items():
                message = {"deleted": "托管 Key 已删除。站主可用 renew 单池重新授权，原 Key 不会复活。",
                           "expired": "托管 Key 已过期，请核对有效期或放弃接入。",
                           "inactive": "托管 Key 未启用，请核对状态或放弃接入。"}[reason]
                pending[gid] = {"name": sources[gid]["name"], "reason": reason, "message": message}
        for group in snapshot["groups"]:
            if group["id"] in pending:
                pending[group["id"]]["models"] = [m["name"] for m in group["models"]]
        result = import_snapshot(target, snapshot, prices, local, at, state, selected, sources, keys, price_modes,
                                 pre_stopped=stopped, pending_pools=pending)
        result["updated_groups"] += deselected_updates
        result["selection_mode"] = selection.get("mode", "enabled")
        return result


def connect(target, session_file, days, session_kind=None, installation_name=None):
    preflight(target)
    local = bound_local_client(target)
    if not (target / SELECTION).exists() and not (target / STATE).exists():
        save_private(target / SELECTION, {"mode": "all_authorized", "excluded": [], "price_modes": {}})
    authorization = None
    if not (target / AUTHORIZATION).is_file():
        authorization = authorize(target, session_file, days, session_kind=session_kind,
                                  installation_name=installation_name)
    result = synchronize(target, local)
    if authorization is not None:
        result["authorization"] = authorization
    return result


def sync_service_unit(target, executable, interval, origin):
    script = target / ".cuai-sync-runtime/scripts/sync.py"
    # systemd uses its own argument parsing, so quote paths as JSON strings.
    command = " ".join(json.dumps(v.replace("%", "%%"), ensure_ascii=False)
                       for v in [executable, str(script), "watch", "--target", str(target), "--interval", str(interval)])
    return (
        "[Unit]\nDescription=CUAI authorized pool and price synchronization\nAfter=network-online.target\n"
        "[Service]\nType=simple\nExecStart=" + command + "\nRestart=on-failure\nRestartSec=30\n"
        "NoNewPrivileges=true\nPrivateTmp=true\nUMask=0077\nEnvironment=PYTHONUNBUFFERED=1\n"
        + ("Environment=" + json.dumps("CUAI_LOCAL_URL=" + origin.replace("%", "%%"), ensure_ascii=False) + "\n"
           if origin is not None else "")
        + "[Install]\nWantedBy=multi-user.target\n"
    )


def check_existing_sync_service(target, path, service):
    effective = subprocess.run(
        ["systemctl", "show", service, "--property=LoadState", "--property=FragmentPath", "--property=DropInPaths"],
        check=True, capture_output=True, text=True,
    )
    fields = dict(line.split("=", 1) for line in effective.stdout.splitlines() if "=" in line)
    if not path.exists() and not path.is_symlink():
        if (fields.get("LoadState") != "not-found" or fields.get("FragmentPath") != ""
                or fields.get("DropInPaths") != ""):
            raise RuntimeError("同名同步服务来自其他位置或附加配置，未覆盖脚本；请先核对。")
        return
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("已有同步服务不是本工具生成的普通文件，请先核对。")
    text = path.read_text()
    commands = [line.removeprefix("ExecStart=") for line in text.splitlines() if line.startswith("ExecStart=")]
    origins = [line.removeprefix("Environment=") for line in text.splitlines()
               if line.startswith('Environment="CUAI_LOCAL_URL=')]
    try:
        if len(commands) != 1 or len(origins) > 1:
            raise ValueError("ambiguous service")
        decoder, values, rest = json.JSONDecoder(), [], commands[0]
        while rest:
            value, end = decoder.raw_decode(rest)
            if not isinstance(value, str):
                raise ValueError("invalid service argument")
            values.append(value.replace("%%", "%"))
            rest = rest[end:].lstrip()
        executable, script, action, target_flag, old_target, interval_flag, interval = values
        if (not Path(executable).is_absolute()
                or re.fullmatch(r"python(?:3(?:\.[0-9]+)?)?", Path(executable).name) is None
                or script != str(target / ".cuai-sync-runtime/scripts/sync.py")
                or (action, target_flag, old_target, interval_flag) != ("watch", "--target", str(target), "--interval")
                or not interval.isdigit() or not 10 <= int(interval) <= 3600):
            raise ValueError("foreign service")
        origin = json.loads(origins[0]).removeprefix("CUAI_LOCAL_URL=").replace("%%", "%") if origins else None
        if origin is not None:
            parts = urlsplit(origin)
            if (not parts.hostname or parts.username is not None or parts.path not in {"", "/"}
                    or parts.query or parts.fragment
                    or not (parts.scheme == "https" or parts.scheme == "http" and is_loopback(parts.hostname))):
                raise ValueError("invalid origin")
        if text != sync_service_unit(target, executable, int(interval), origin):
            raise ValueError("custom service")
    except (ValueError, TypeError):
        raise RuntimeError("已有同步服务包含其他命令或自定义配置，未覆盖脚本；请先核对。") from None
    if (fields.get("LoadState") != "loaded"
            or fields.get("FragmentPath") != str(path) or fields.get("DropInPaths") != ""):
        raise RuntimeError("同步服务的实际来源或附加配置不同，未覆盖脚本；请先核对。")


def install_service(target, interval):
    if os.geteuid() != 0 or not shutil.which("systemctl"):
        raise RuntimeError("后台自动同步需要在 Linux 主机以 root 运行 install-service；不会自动提权。")
    state = target / STATE
    if (not (target / AUTHORIZATION).is_file() or not state.is_file()
            or not json.loads(state.read_text()).get("last_success")):
        raise RuntimeError("请先成功执行 connect 或 once，再安装后台服务。")
    name = "cuai-sync-" + hashlib.sha256(str(target).encode()).hexdigest()[:12]
    service = name + ".service"
    path = Path("/etc/systemd/system") / (name + ".service")
    unit = sync_service_unit(target, sys.executable, interval, local_origin(target))
    check_existing_sync_service(target, path, service)
    runtime = target / ".cuai-sync-runtime"
    scripts = runtime / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    # Stage complete files before replacing the runtime used on the next restart.
    with tempfile.TemporaryDirectory(prefix=".update-", dir=runtime) as staging:
        staging = Path(staging)
        for filename in ("sync.py", "onboard.py", "deploy.py"):
            shutil.copy2(Path(__file__).parent / filename, staging / filename)
        for filename in ("sync.py", "onboard.py", "deploy.py"):
            os.replace(staging / filename, scripts / filename)
    with tempfile.NamedTemporaryFile(mode="w", prefix=".cuai-sync-", dir=path.parent, delete=False) as output:
        temporary_unit = Path(output.name)
        output.write(unit)
    try:
        temporary_unit.chmod(0o644)
        os.replace(temporary_unit, path)
    finally:
        temporary_unit.unlink(missing_ok=True)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", service], check=True)
    subprocess.run(["systemctl", "restart", service], check=True)
    subprocess.run(["systemctl", "is-active", "--quiet", service], check=True)
    return {"service": service, "interval_seconds": interval, "active": True,
            "runtime_sha256": {filename: hashlib.sha256((scripts / filename).read_bytes()).hexdigest()
                               for filename in ("sync.py", "onboard.py", "deploy.py")}}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["preflight", "connect", "authorize", "catalog", "usage", "local-login",
                                      "once", "follow-all", "follow-new", "review", "join", "skip", "adopt", "renew",
                                      "watch", "install-service"])
    p.add_argument("--target", type=Path)
    p.add_argument("--local-url", help="anonymous preflight for an existing site URL")
    p.add_argument("--session-file", type=Path)
    p.add_argument("--local-session-file", type=Path, help="private native downstream session for local-login")
    p.add_argument("--session-kind", choices=["browser", "native"])
    p.add_argument("--installation-name")
    p.add_argument("--pool-id")
    p.add_argument("--local-group-id", type=int)
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--request-id")
    p.add_argument("--include-token-counts", action="store_true", help="include billed cache token counts in usage")
    p.add_argument("--page", type=int, default=1)
    p.add_argument("--days", type=int, default=365)
    p.add_argument("--interval", type=int, default=10)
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
    if a.action == "adopt" and not positive_id(a.local_group_id):
        p.error("adopt requires --local-group-id")
    if a.action != "adopt" and (a.local_group_id is not None or a.confirm):
        p.error("--local-group-id and --confirm are only for adopt")
    if a.action not in {"connect", "authorize", "renew"} and (a.session_file or a.session_kind):
        p.error("session options require connect, authorize or renew")
    if a.installation_name and a.action not in {"connect", "authorize"}:
        p.error("--installation-name requires connect or authorize")
    if a.local_session_file is not None and a.action != "local-login":
        p.error("--local-session-file requires local-login")
    if a.action in {"usage", "join", "skip", "adopt", "renew"} and not a.pool_id:
        p.error(a.action + " requires --pool-id")
    if a.pool_id and a.action not in {"usage", "join", "skip", "adopt", "renew"}:
        p.error("--pool-id requires usage, join, skip, adopt or renew")
    if a.action != "usage" and (a.request_id or a.page != 1 or a.include_token_counts):
        p.error("--request-id, --page and --include-token-counts are only for usage")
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
            elif a.action == "review":
                state = read_sync_state(target) or {}
                result = {field: state.get(field) for field in
                          ("catalog_view", "last_success", "last_change_at", "last_changes", "pending_pools",
                           "waiting_for_local_activation", "waiting_for_local_pricing",
                           "unmapped_reference_models", "unpriced_reference_models", "gpt_images")}
            elif a.action == "renew":
                result = synchronize(target, accept=a.pool_id, renew=(a.session_file, a.session_kind))
            elif a.action == "adopt":
                result = synchronize(target, accept=a.pool_id, adopt=a.local_group_id, confirm=a.confirm)
                if a.confirm:
                    result["sync"] = synchronize(target)
            elif a.action == "join":
                result = synchronize(target, accept=a.pool_id)
            elif a.action == "skip":
                result = synchronize(target, decline=a.pool_id)
            elif a.action == "local-login":
                result = local_login(target, a.local_session_file)
            elif a.action == "usage":
                result = usage(target, a.pool_id, a.request_id, a.page, include_token_counts=a.include_token_counts)
            elif a.action == "install-service":
                result = install_service(target, a.interval)
            elif a.action == "follow-all":
                result = synchronize(target, all_authorized=True)
            elif a.action == "follow-new":
                result = synchronize(target, follow_new=True)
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
