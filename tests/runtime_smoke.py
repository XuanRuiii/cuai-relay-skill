#!/usr/bin/env python3
"""Exercise the reviewed archive with a real, disposable Docker Compose stack."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.request

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/cuai-relay-deploy/scripts"
sys.path.insert(0, str(SCRIPTS))

from deploy import base_url, compose, installed, read_env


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
        if api(base, "GET", "/api/v2/relay/status", token) != {"cuai_only": True}:
            raise RuntimeError("Runtime is missing its CUAI-only policy")
        checks.append("authenticated_cuai_only_policy")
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
