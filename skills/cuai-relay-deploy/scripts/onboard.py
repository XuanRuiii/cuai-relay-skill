#!/usr/bin/env python3
"""Shared credential handling for CUAI relay synchronization."""
import json
import os
import tempfile
import urllib.request

BASE = "https://cuai.de5.net"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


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



if __name__ == "__main__":
    raise SystemExit("旧版全量开户入口已停用。请使用 sync.py connect 接入账号，默认自动发现已发布且获授权的号池。")
