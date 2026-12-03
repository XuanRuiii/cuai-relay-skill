#!/usr/bin/env python3
"""Create personal CUAI keys for the signed-in user's eligible service groups."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import urllib.error
import urllib.request

BASE = "https://cuai.de5.net"
SUPPORTED = {"openai", "anthropic", "gemini"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class API:
    def __init__(self, token):
        self.token = token
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, method, path, payload=None, idempotency=None):
        headers = {"Authorization": "Bearer " + self.token, "Accept": "application/json"}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        if idempotency:
            headers["Idempotency-Key"] = idempotency
        req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=30) as response:
                envelope = json.load(response)
        except urllib.error.HTTPError as error:
            raise RuntimeError("CUAI 接口 {} 返回 HTTP {}；未输出响应体或凭据。".format(path.split("?")[0], error.code)) from None
        if envelope.get("code") != 0:
            raise RuntimeError("CUAI 接口 {} 未成功；请检查登录状态和账号权限。".format(path.split("?")[0]))
        return envelope["data"]


def save_private(path, data):
    fd, name = tempfile.mkstemp(prefix=".cuai-state-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def provision(api, target):
    marker = json.loads((target / ".cuai-install.json").read_text())
    user = api.request("GET", "/api/v1/auth/me")
    user_id = user["id"]
    output = target / ".cuai-upstreams.json"
    state = {"upstream": BASE, "user_id": user_id, "connections": [], "local_import_complete": False}
    previous = {}
    if output.exists():
        old = json.loads(output.read_text())
        if old["user_id"] != user_id or old["upstream"] != BASE:
            raise ValueError("已有号池配置属于其他 CUAI 用户，不能覆盖。")
        previous = {x["group_id"]: x for x in old.get("inactive_connections", []) + old["connections"]}
    state["connections"] = list(previous.values())
    state["provision_complete"] = False
    groups = api.request("GET", "/api/v1/groups/available")
    existing = {}
    page = 1
    while True:
        data = api.request("GET", "/api/v1/keys?page={}&page_size=1000".format(page))
        for item in data["items"]:
            existing.setdefault(item["name"], []).append(item)
        if page >= data["pages"]:
            break
        page += 1
    created = 0
    skipped = []
    completed = []
    for group in groups:
        if group["platform"] not in SUPPORTED:
            skipped.append({"id": group["id"], "name": group["name"], "platform": group["platform"]})
            continue
        name = "cuai-relay/{}/group-{}".format(marker["project_name"], group["id"])
        matches = existing.get(name, [])
        if len(matches) > 1:
            raise ValueError("发现重复安装 Key 名称，请先在 CUAI 检查该组。")
        if matches:
            key = matches[0]
        else:
            payload = {"name": name, "group_id": group["id"]}
            idem = hashlib.sha256("{}:{}:{}".format(user_id, marker["project_name"], group["id"]).encode()).hexdigest()
            key = api.request("POST", "/api/v1/keys", payload, idem)
            created += 1
        if key["user_id"] != user_id or key["group_id"] != group["id"] or key["status"] != "active":
            raise ValueError("已有 Key 的用户、号池或状态不匹配；没有重置该 Key。")
        if not key["key"]:
            raise ValueError("接口没有返回可用 Key，无法生成连接配置。")
        connection = dict(previous.get(group["id"], {}))
        connection.update(
            group_id=group["id"], group_name=group["name"], platform=group["platform"],
            key_id=key["id"], api_key=key["key"], base_url=BASE,
        )
        completed.append(connection)
        state["connections"] = [x for x in state["connections"] if x["group_id"] != group["id"]]
        state["connections"].append(connection)
        save_private(output, state)
    active_ids = {x["group_id"] for x in completed}
    state["inactive_connections"] = [x for x in state["connections"] if x["group_id"] not in active_ids]
    state["connections"] = completed
    state["skipped_groups"] = skipped
    state["provision_complete"] = True
    save_private(output, state)
    return {"user_id": user_id, "created_keys": created, "configured_groups": len(state["connections"]),
            "unsupported_groups": len(skipped), "private_configuration": str(output),
            "local_import_complete": False, "real_model_call_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-file", required=True, type=Path)
    parser.add_argument("--target", required=True, type=Path)
    args = parser.parse_args()
    try:
        session = json.loads(args.session_file.read_text())
        token = session["access_token"]
        if not isinstance(token, str) or not token.strip():
            raise ValueError("会话文件缺少 access_token。")
        result = provision(API(token), args.target.expanduser().resolve())
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        print("号池配置未完成：" + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
