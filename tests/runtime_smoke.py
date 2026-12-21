#!/usr/bin/env python3
"""Exercise the reviewed archive with a real, disposable Docker Compose stack."""
import argparse
import copy
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.request

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/cuai-relay-deploy/scripts"
sys.path.insert(0, str(SCRIPTS))

from deploy import base_url, compose, installed, read_env
from sync import Client, LOCAL_ROUTING_ROUTE, apply_reference_prices, initialize_public_catalog, update_group_routing


def request(base, method, path, token=None, payload=None):
    headers = {"Accept": "application/json", "Origin": base}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    operation = urllib.request.Request(
        base + path, data=data, headers=headers, method=method
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        response = opener.open(operation, timeout=20)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        return response.status, response.read()


def api(base, method, path, token=None, payload=None):
    status, raw = request(base, method, path, token, payload)
    result = json.loads(raw)
    if status != 200 or result.get("code") != 0:
        raise RuntimeError(f"{method} {path} failed with HTTP {status}")
    return result["data"]


def pricing_api(base, method, token, payload=None):
    path = "/api/v1/admin/relay/group-pricing"
    status, raw = request(base, method, path, token, payload)
    result = json.loads(raw)
    if status != 200 or result.get("success") is not True:
        raise RuntimeError(f"Native reference pricing {method} failed with HTTP {status}")
    return result["data"]


def verify_reference_pricing(target, base, token):
    path = "/api/v1/admin/relay/group-pricing"
    for method in ("GET", "PATCH"):
        status, _ = request(base, method, path, payload={} if method == "PATCH" else None)
        if status != 401:
            raise RuntimeError("Reference pricing accepted an anonymous request")
    public = {
        "platform": "openai", "models": ["runtime-price-model"], "billing_mode": "token",
        "input_price": 2e-6, "output_price": 6e-6, "intervals": [],
    }
    prior = {**public, "input_price": 1e-6, "output_price": 3e-6, "cache_read_price": .4e-6}
    group = api(base, "POST", "/api/v1/admin/groups", token, {
        "name": "runtime-price-pool", "description": "retained description",
        "platform": "openai", "rate_multiplier": 1.8, "is_exclusive": True,
        "subscription_type": "standard", "long_context_pricing_enabled": False,
        "model_pricing": [prior],
        "model_allowlist": {"enabled": True, "models": ["runtime-price-model"]},
    })
    group = api(base, "PUT", f"/api/v1/admin/groups/{group['id']}", token, {"status": "inactive"})
    groups = api(base, "GET", "/api/v1/admin/groups?page=1&page_size=1000", token)["items"]
    initialize_public_catalog(target, {row["id"]: row for row in groups}, {
        group["id"]: {"name": "Runtime reference pool", "platform": "openai",
                      "models": [{"name": "runtime-price-model"}]},
    })
    marker, _ = installed(target)
    fixture = json.dumps({"runtime-price-pool": {
        "basis_ratio": 1.7, "cost_ratio": .75, "operator_note": "retained",
    }})
    sql = (
        "INSERT INTO settings(key,value,updated_at) VALUES "
        "('service_group_setting.pricing','" + fixture + "',now()) "
        "ON CONFLICT(key) DO UPDATE SET value="
        "(settings.value::jsonb || EXCLUDED.value::jsonb)::text,updated_at=now();"
    )
    subprocess.run(
        compose(target, marker) + [
            "exec", "-T", "postgres", "sh", "-ec",
            'exec psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
        ],
        input=sql, text=True, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    current = next(row for row in pricing_api(base, "GET", token)["groups"]
                   if row["native_id"] == group["id"])
    native = {**public, "cache_read_price": .4e-6}
    change = {
        "group": current["id"], "expected_version": current["version"],
        "expected_updated_at": current["updated_at"], "model_pricing": [native],
        "public_price_cards": [public], "long_context_pricing_enabled": True,
    }
    pricing_api(base, "PATCH", token, change)
    saved = api(base, "GET", f"/api/v1/admin/groups/{group['id']}", token)
    if (saved["rate_multiplier"] != 1.8 or saved["status"] != "inactive"
            or saved["description"] != "retained description"
            or saved["long_context_pricing_enabled"] is not True):
        raise RuntimeError("Reference synchronization changed the owner's group settings")
    if (saved["model_pricing"][0]["input_price"] != 2e-6
            or saved["model_pricing"][0]["cache_read_price"] != .4e-6):
        raise RuntimeError("Reference synchronization lost a local unpublished dimension")
    updated = next(row for row in pricing_api(base, "GET", token)["groups"]
                   if row["native_id"] == group["id"])
    exposed = updated["pricing"]["public_price_cards"][0]
    if (updated["pricing"]["basis_ratio"] != 1.7 or updated["pricing"]["cost_ratio"] != .75):
        raise RuntimeError("Reference synchronization changed display or procurement multipliers")
    if exposed["input_price"] != 2e-6 or exposed.get("cache_read_price") is not None:
        raise RuntimeError("Public reference cards contain a local unpublished price")
    status, _ = request(base, "PATCH", path, token, change)
    if status != 409:
        raise RuntimeError("Reference pricing accepted a stale snapshot")

    # Two writers use the same real PostgreSQL snapshot. Exactly one may commit.
    changes = []
    for amount in (4e-6, 5e-6):
        contender = copy.deepcopy(change)
        contender["expected_version"] = updated["version"]
        contender["expected_updated_at"] = updated["updated_at"]
        contender["model_pricing"][0]["input_price"] = amount
        contender["public_price_cards"][0]["input_price"] = amount
        changes.append(contender)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda payload: request(base, "PATCH", path, token, payload)[0], changes))
    if sorted(results) != [200, 409]:
        raise RuntimeError(f"Concurrent reference writes returned {sorted(results)}")
    final = api(base, "GET", f"/api/v1/admin/groups/{group['id']}", token)
    if final["rate_multiplier"] != 1.8 or final["status"] != "inactive":
        raise RuntimeError("Concurrent reference writes changed the owner settings")

    # A native admin edit after a read must also invalidate the import snapshot.
    stale = next(row for row in pricing_api(base, "GET", token)["groups"]
                 if row["native_id"] == group["id"])
    api(base, "PUT", f"/api/v1/admin/groups/{group['id']}", token, {"rate_multiplier": 2.1})
    change["expected_version"], change["expected_updated_at"] = stale["version"], stale["updated_at"]
    owner_edit_status, _ = request(base, "PATCH", path, token, change)
    if owner_edit_status != 409:
        raise RuntimeError("Reference import overwrote a native administrator edit")
    latest = api(base, "GET", f"/api/v1/admin/groups/{group['id']}", token)
    local = Client(base, token)
    latest, changed = apply_reference_prices(
        local, latest,
        {"platform": "openai"},
        {"models": [{"name": "runtime-price-model", "reference_price": {
            "currency": "CNY", "billing_mode": "token", "price_unit": "million_tokens",
            "token_tiers": [{"name": "standard", "input_price": 8.0, "output_price": 12.0}],
        }}]},
    )
    if not changed or latest["rate_multiplier"] != 2.1:
        raise RuntimeError("Skill reference synchronization did not preserve the native owner rate")
    if latest["model_pricing"][0]["input_price"] != 8e-6:
        raise RuntimeError("Skill did not install the final public unit price")

    routing = {"status": "active", "model_allowlist": {"enabled": True, "models": ["runtime-price-model"]}}
    status, _ = request(base, "PATCH", LOCAL_ROUTING_ROUTE, payload={})
    if status != 401:
        raise RuntimeError("Managed routing accepted an anonymous request")
    current = api(base, "PUT", f"/api/v1/admin/groups/{group['id']}", token, {"rate_multiplier": 2.4})
    status, _ = request(base, "PATCH", LOCAL_ROUTING_ROUTE, token, {
        "group_id": latest["id"], "expected_updated_at": latest["updated_at"], **routing,
    })
    if status != 409:
        raise RuntimeError("Managed routing accepted a stale snapshot")
    routed = update_group_routing(local, current, routing)
    if (routed["status"] != "active" or routed["model_allowlist"] != routing["model_allowlist"]
            or routed["rate_multiplier"] != 2.4 or routed["model_pricing"][0]["input_price"] != 8e-6):
        raise RuntimeError("Managed routing did not preserve administrator pricing")
    return {
        "database": "real PostgreSQL", "anonymous_denied": True,
        "native_jwt_verified": True, "public_native_cards_verified": True,
        "unpublished_cache_preserved": True, "owner_settings_preserved": True,
        "stale_snapshot_status": 409, "concurrent_statuses": sorted(results),
        "native_admin_edit_status": owner_edit_status,
        "skill_reference_sync_verified": True,
        "managed_routing_stale_status": status,
        "managed_routing_preserved_pricing": True,
    }


def run_deployment(target, *arguments):
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "deploy.py"),
            "deploy",
            "--target",
            str(target),
            *arguments,
        ],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode:
        diagnostics = [result.stderr, "\n".join(result.stdout.splitlines()[-30:])]
        if (target / ".cuai-install.json").is_file():
            marker, values = installed(target)
            logs = subprocess.run(
                compose(target, marker) + ["logs", "--no-color", "--tail", "80"],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            diagnostics.append(logs.stdout)
            message = "\n".join(diagnostics)
            for key in (
                "ADMIN_PASSWORD",
                "POSTGRES_PASSWORD",
                "JWT_SECRET",
                "TOTP_ENCRYPTION_KEY",
            ):
                message = message.replace(values[key], "[redacted]")
        else:
            message = "\n".join(diagnostics)
        raise RuntimeError(
            f"Docker deployment failed with exit {result.returncode}\n{message}"
        )
    result = json.loads(result.stdout.splitlines()[-1])
    if not result["containers_started"]:
        raise RuntimeError("Deployment did not start the containers")


def verify_container_networks(target, marker, values):
    container_ids = subprocess.check_output(
        compose(target, marker) + ["ps", "-q", "relay", "egress"], text=True
    ).split()
    containers = json.loads(
        subprocess.check_output(["docker", "inspect", *container_ids], text=True)
    )
    services = {
        container["Config"]["Labels"]["com.docker.compose.service"]: container
        for container in containers
    }
    relay = services["relay"]["NetworkSettings"]
    egress = services["egress"]["NetworkSettings"]
    network_ids = {
        network["NetworkID"]
        for service in (relay, egress)
        for network in service["Networks"].values()
    }
    networks = json.loads(
        subprocess.check_output(["docker", "network", "inspect", *network_ids], text=True)
    )
    internal = {network["Id"]: network["Internal"] for network in networks}
    if not all(internal[network["NetworkID"]] for network in relay["Networks"].values()):
        raise RuntimeError("Application container has an external network")
    if not any(
        not internal[network["NetworkID"]]
        for network in egress["Networks"].values()
    ):
        raise RuntimeError("Ingress container has no external network")
    if any(relay["Ports"].values()):
        raise RuntimeError("Application container directly publishes a host port")
    published = egress["Ports"].get("8080/tcp") or []
    expected_binding = {"HostIp": values["BIND_HOST"], "HostPort": values["PORT"]}
    if expected_binding not in published:
        raise RuntimeError("Ingress container did not publish the configured host port")
    return {
        "ingress_service": "egress",
        "published_port": values["PORT"],
        "application_internal_network_only": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    arguments = parser.parse_args()
    target = arguments.target.resolve()
    if target.exists():
        raise RuntimeError("Smoke testing requires a fresh target directory")
    checks = []
    marker = None
    try:
        run_deployment(
            target,
            "--archive",
            str(arguments.archive.resolve()),
            "--sha256",
            arguments.sha256,
            "--admin-email",
            "runtime-smoke@example.invalid",
            "--health-timeout",
            "180",
        )
        marker, values = installed(target, arguments.sha256)
        base = base_url(values)
        checks.append("compose_build_start_and_health")
        network_checks = verify_container_networks(target, marker, values)
        checks.extend(
            ("host_port_published_by_egress", "application_internal_network_only")
        )
        if (target / ".env").stat().st_mode & 0o777 != 0o600:
            raise RuntimeError("Private environment file permissions differ")
        checks.append("private_environment_permissions")
        status, body = request(base, "GET", "/")
        if status != 200 or b"<html" not in body.lower():
            raise RuntimeError("Embedded customer console is unavailable")
        checks.append("embedded_customer_console")
        status, body = request(base, "GET", "/native/admin/dashboard")
        if status != 200 or b"<html" not in body.lower():
            raise RuntimeError("Embedded native dashboard is unavailable")
        checks.append("embedded_native_dashboard")
        status, _ = request(base, "GET", "/api/v2/relay/status")
        if status != 401:
            raise RuntimeError("CUAI-only status must require authentication")
        token = api(
            base,
            "POST",
            "/api/v1/auth/login",
            payload={
                "email": values["ADMIN_EMAIL"],
                "password": values["ADMIN_PASSWORD"],
            },
        )["access_token"]
        compliance = api(base, "GET", "/api/v1/admin/compliance", token)
        if compliance["required"]:
            api(
                base,
                "POST",
                "/api/v1/admin/compliance/accept",
                token,
                {"language": "en", "phrase": compliance["ack_phrase_en"]},
            )
        runtime_status = api(base, "GET", "/api/v2/relay/status", token)
        expected_status = {
            "cuai_only": True, "ledger_currency": "CNY", "ledger_epoch": "cny-v1",
            "currency": "CNY", "runtime_version": "2.3.0-cny1",
        }
        if any(runtime_status.get(key) != value for key, value in expected_status.items()):
            raise RuntimeError("Runtime is missing its CUAI-only policy")
        checks.append("authenticated_cuai_only_policy")
        reference_pricing = verify_reference_pricing(target, base, token)
        checks.append("reference_pricing_native_jwt_postgres_cas")
        status, body = request(
            base,
            "POST",
            "/api/v1/admin/accounts",
            token,
            {
                "name": "runtime-smoke-disallowed",
                "platform": "openai",
                "type": "apikey",
                "credentials": {
                    "api_key": "synthetic-runtime-smoke",
                    "base_url": "https://outside.example.invalid",
                },
                "group_ids": [],
                "priority": 1,
                "concurrency": 1,
            },
        )
        if status != 500 or json.loads(body) != {
            "code": 500,
            "message": "internal error",
        }:
            raise RuntimeError("Runtime did not reject a non-CUAI model account")
        rejected = api(
            base,
            "GET",
            "/api/v1/admin/accounts?search=runtime-smoke-disallowed",
            token,
        )
        if rejected["total"] != 0:
            raise RuntimeError("Rejected model destination was persisted")
        checks.append("foreign_model_destination_rejected")
        permitted = api(
            base,
            "POST",
            "/api/v1/admin/accounts",
            token,
            {
                "name": "runtime-smoke-permitted",
                "platform": "openai",
                "type": "apikey",
                "credentials": {
                    "api_key": "synthetic-runtime-smoke",
                    "base_url": "https://cuai.de5.net",
                },
                "group_ids": [],
                "priority": 1,
                "concurrency": 1,
            },
        )
        if permitted["id"] <= 0:
            raise RuntimeError("CUAI model account was not created")
        checks.append("cuai_model_destination_permitted")
        first_environment = (target / ".env").read_bytes()
        run_deployment(target)
        if (target / ".env").read_bytes() != first_environment:
            raise RuntimeError("Repeat deployment changed site credentials")
        checks.append("repeat_deployment_preserves_credentials")
        subprocess.run(compose(target, marker) + ["stop"], check=True)
        subprocess.run(compose(target, marker) + ["start"], check=True)
        from deploy import health

        health(read_env(target), 60)
        checks.append("compose_stop_start_and_persistent_database")
        token = api(
            base,
            "POST",
            "/api/v1/auth/login",
            payload={
                "email": values["ADMIN_EMAIL"],
                "password": values["ADMIN_PASSWORD"],
            },
        )["access_token"]
        if api(base, "GET", "/api/v1/admin/compliance", token)["required"]:
            raise RuntimeError("Database state was lost during restart")
        receipt = {
            "archive_sha256": arguments.sha256,
            "checks": checks,
            "network_checks": network_checks,
            "reference_pricing": reference_pricing,
            "passed": True,
            "real_model_call_verified": False,
        }
        arguments.receipt.write_text(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(receipt))
    finally:
        if (target / ".cuai-install.json").is_file():
            marker, _ = installed(target)
            subprocess.run(
                compose(target, marker) + ["down", "--volumes", "--remove-orphans"],
                check=True,
            )


if __name__ == "__main__":
    main()
