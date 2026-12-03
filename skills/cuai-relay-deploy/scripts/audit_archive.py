#!/usr/bin/env python3
"""Reject a runtime ZIP containing hostnames from a private supplier inventory."""
import argparse
import json
from pathlib import Path
import re
import sys
import zipfile

from onboard import BASE


def audit(archive, inventory):
    hosts = {line.strip().lower().rstrip(".") for line in inventory.read_text().splitlines() if line.strip()}
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    public_host = BASE.split("://", 1)[1]
    if not hosts or public_host in hosts or any(not re.fullmatch(rf"{label}(?:\.{label})+", host) for host in hosts):
        raise ValueError("私有清单须逐行列出有效的供应商主机名。请排除 CUAI 公开域名。")
    variants = set()
    for host in hosts:
        for value in (host, host.replace(".", r"\.")):
            variants.update(value.encode(encoding) for encoding in ("ascii", "utf-16-le", "utf-16-be"))
    size = max(map(len, variants))
    pattern = re.compile(b"|".join(re.escape(value) for value in sorted(variants)))
    files = matches = 0
    with zipfile.ZipFile(archive) as bundle:
        for entry in bundle.infolist():
            if entry.is_dir():
                continue
            files += 1
            found = pattern.search(entry.filename.lower().encode()) is not None
            with bundle.open(entry) as stream:
                overlap = b""
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    if not found:
                        span = overlap + block.lower()
                        found = pattern.search(span) is not None
                        overlap = span[-(size - 1):]
            matches += int(found)
    return {"files_scanned": files, "files_with_inventory_matches": matches}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--private-host-file", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = audit(args.archive, args.private_host_file)
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile):
        print("包审查失败。请核对 ZIP 和私有主机名清单。", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return int(result["files_with_inventory_matches"] != 0 or result["files_scanned"] == 0)


if __name__ == "__main__":
    raise SystemExit(main())
