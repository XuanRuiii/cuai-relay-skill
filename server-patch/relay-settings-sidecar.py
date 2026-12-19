#!/usr/bin/env python3
"""Public CUAI relay group settings bridge for the deployed Sub2API binary."""
import hashlib
import http.server
import json
import math
import os
import re
import subprocess
import urllib.error
import urllib.request


TOKEN_RE = re.compile(r"cuai_sync_[0-9a-f]{64}")
PUBLIC_ID_RE = re.compile(r"svc_[0-9a-f]{24}")
LISTEN_HOST = os.environ.get("RELAY_SETTINGS_LISTEN_HOST", "127.0.0.1")
LISTEN_PORT = int(os.environ.get("RELAY_SETTINGS_LISTEN_PORT", "3117"))
LOCAL_ORIGIN = os.environ.get("RELAY_SETTINGS_LOCAL_ORIGIN", "http://127.0.0.1:3105")
CATALOG_KEY = "service_group_setting.catalog"
SETTING_FIELDS = (
    "long_context_pricing_enabled",
    "allow_image_generation",
    "image_count_billing",
    "peak_enabled",
    "peak_start",
    "peak_end",
    "peak_multiplier",
    "subscription_type",
)
DB_SETTING_FIELDS = {
    "long_context_pricing_enabled": "long_context_pricing_enabled",
    "allow_image_generation": "allow_image_generation",
    "image_count_billing": "image_count_billing",
    "peak_enabled": "peak_rate_enabled",
    "peak_start": "peak_start",
    "peak_end": "peak_end",
    "peak_multiplier": "peak_rate_multiplier",
    "subscription_type": "subscription_type",
}


def json_error(handler, status, message):
    body = json.dumps({"code": status, "message": message}, ensure_ascii=False).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def psql_json(sql):
    env = os.environ.copy()
    password = env.get("DATABASE_PASSWORD")
    if not all(env.get(key) for key in ("DATABASE_HOST", "DATABASE_PORT", "DATABASE_USER", "DATABASE_DBNAME")):
        raise RuntimeError("database environment is incomplete")
    command = [
        "psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1",
        "-h", env["DATABASE_HOST"], "-p", env["DATABASE_PORT"],
        "-U", env["DATABASE_USER"], "-d", env["DATABASE_DBNAME"],
        "-c", sql,
    ]
    if password:
        env["PGPASSWORD"] = password
    result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=8)
    if result.returncode:
        raise RuntimeError("database query failed")
    output = result.stdout.strip()
    if not output:
        return None
    return json.loads(output)


def sql_literal(value):
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("invalid SQL value")
    return "'" + value.replace("'", "''") + "'"


def validate_token(raw):
    return isinstance(raw, str) and TOKEN_RE.fullmatch(raw) is not None


def authorize(raw):
    if not validate_token(raw):
        return None
    token_hash = hashlib.sha256(raw.encode()).hexdigest()
    row = psql_json(
        "SELECT row_to_json(t) FROM ("
        "SELECT a.user_id, a.manage_keys, a.expires_at "
        "FROM cuai_relay_authorizations a JOIN users u ON u.id=a.user_id "
        f"WHERE a.token_hash={sql_literal(token_hash)} "
        "AND a.revoked_at IS NULL AND a.expires_at>NOW() "
        "AND u.status='active' AND u.deleted_at IS NULL"
        ") t"
    )
    return row


def local_catalog(raw):
    request = urllib.request.Request(
        LOCAL_ORIGIN + "/api/v2/relay/catalog",
        headers={"Accept": "application/json", "Authorization": "Bearer " + raw,
                 "Host": os.environ.get("RELAY_SETTINGS_UPSTREAM_HOST", "cuai.de5.net")},
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            data = json.load(response)
    except (OSError, ValueError, urllib.error.HTTPError) as error:
        raise RuntimeError("public catalog unavailable") from error
    payload = data.get("data") if isinstance(data, dict) else None
    if (not isinstance(payload, dict) or payload.get("schema_version") != 2
            or payload.get("complete") is not True or not isinstance(payload.get("user_id"), int)
            or not isinstance(payload.get("revision"), str) or not isinstance(payload.get("groups"), list)):
        raise RuntimeError("public catalog is incomplete")
    return payload


def database_groups():
    fields = ", ".join(["name"] + [DB_SETTING_FIELDS[field] for field in SETTING_FIELDS])
    rows = psql_json(
        "SELECT COALESCE(json_agg(row_to_json(t)), '[]'::json) FROM ("
        f"SELECT {fields} FROM groups WHERE deleted_at IS NULL"
        ") t"
    )
    return {row["name"]: row for row in (rows or []) if isinstance(row, dict) and isinstance(row.get("name"), str)}


def database_catalog():
    row = psql_json(
        "SELECT value::json FROM settings WHERE key=" + sql_literal(CATALOG_KEY)
    )
    if not isinstance(row, dict):
        raise RuntimeError("public catalog metadata is unavailable")
    return row


def group_settings(raw):
    catalog = local_catalog(raw)
    metadata = database_catalog()
    groups_by_name = database_groups()
    result = []
    for public_group in catalog["groups"]:
        public_id = public_group.get("id")
        if not isinstance(public_id, str) or not PUBLIC_ID_RE.fullmatch(public_id):
            raise RuntimeError("public catalog contains an invalid pool ID")
        source_name = next(
            (name for name, entry in metadata.items()
             if isinstance(entry, dict) and entry.get("public_id") == public_id),
            None,
        )
        if source_name is None or source_name not in groups_by_name:
            raise RuntimeError("public pool metadata does not match the group inventory")
        row = groups_by_name[source_name]
        output = {"id": public_id}
        for field in SETTING_FIELDS:
            value = row.get(DB_SETTING_FIELDS[field])
            if field == "peak_enabled":
                value = bool(value)
            elif field in {"long_context_pricing_enabled", "allow_image_generation", "image_count_billing"}:
                value = bool(value)
            elif field == "peak_rate_multiplier":
                if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                    raise RuntimeError("public peak multiplier is invalid")
            output[field] = value
        output["peak_timezone"] = os.environ.get("TZ", "UTC")
        result.append(output)
    result.sort(key=lambda item: item["id"])
    envelope = {
        "schema_version": 2,
        "complete": True,
        "user_id": catalog["user_id"],
        "catalog_revision": catalog["revision"],
        "groups": result,
    }
    digest = hashlib.sha256(
        json.dumps(envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    envelope["revision"] = digest
    return envelope


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.split("?", 1)[0] != "/api/v2/relay/group-settings":
            json_error(self, 404, "not found")
            return
        raw = self.headers.get("Authorization", "")
        if raw.startswith("Bearer "):
            raw = raw[7:]
        try:
            if authorize(raw) is None:
                json_error(self, 401, "A delegated CUAI sync credential is required")
                return
            payload = group_settings(raw)
            body = json.dumps({"code": 0, "data": payload}, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception:
            json_error(self, 503, "Public relay settings unavailable")

    def log_message(self, *_):
        return


if __name__ == "__main__":
    http.server.ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler).serve_forever()
