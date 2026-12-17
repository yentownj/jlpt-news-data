#!/usr/bin/env python3
"""Push newly published daily JLPT news URLs to IndexNow.

Designed to run after the daily news workflow has successfully pushed its data
to GitHub. The live site is checked first (waiting briefly for the Worker's
upstream cache to refresh), and any network/API failure is logged as a warning
without failing the main publishing workflow.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_HOST = "jlpt.toolyoyo.com"
DEFAULT_KEY = "88fef51472a3957ca61e517074b66544"
DEFAULT_ENDPOINT = "https://api.indexnow.org/indexnow"
LANG_PREFIXES = ("", "/zh-cn", "/zh-tw", "/ja", "/ko", "/vi", "/th", "/id")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
USER_AGENT = "JCode-IndexNow-Publisher/1.0"


def warn(message: str) -> None:
    print(f"::warning::{message}", flush=True)


def build_urls(base_url: str, date: str) -> list[str]:
    """Build canonical news URLs (no legacy ?lang= query) for every locale."""
    base = base_url.rstrip("/")
    urls: list[str] = []
    seen: set[str] = set()
    # Detail pages first (most important for indexing), then localized hubs.
    for prefix in LANG_PREFIXES:
        for path in (f"{prefix}/news/{date}", f"{prefix}/news"):
            url = f"{base}{path}"
            if url not in seen:
                seen.add(url)
                urls.append(url)
    return urls


def load_date_from_latest(repo_root: Path) -> str:
    latest_path = repo_root / "data" / "latest.json"
    try:
        with latest_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return validate_date(str(data.get("date", "")))
    except Exception as exc:
        warn(f"IndexNow skipped: unable to read a valid date from {latest_path}: {exc}")
        return ""


def validate_date(date: str) -> str:
    date = (date or "").strip()
    if not DATE_RE.match(date):
        raise ValueError(f"invalid date {date!r}, expected YYYY-MM-DD")
    return date


def http_get(url: str, timeout: int = 15) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(4096)
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except Exception as exc:
        warn(f"IndexNow live check failed for {url}: {exc}")
        return 0, b""


def verify_key_file(base_url: str, key: str) -> bool:
    key_url = f"{base_url.rstrip('/')}/{key}.txt"
    status, body = http_get(key_url)
    if status != 200:
        warn(f"IndexNow skipped: key file {key_url} returned HTTP {status}")
        return False
    if body.decode("utf-8", "replace").strip() != key:
        warn(f"IndexNow skipped: key file {key_url} content does not match key")
        return False
    return True


def wait_until_live(urls: list[str], wait_seconds: int, poll_interval: int) -> bool:
    """Wait until every submitted URL returns HTTP 200, bounded by wait_seconds."""
    deadline = time.time() + max(0, wait_seconds)
    last_pending = urls
    while True:
        pending = []
        for url in urls:
            status, _ = http_get(url)
            if status != 200:
                pending.append((url, status))
        if not pending:
            return True
        last_pending = [f"{url} (HTTP {status})" for url, status in pending]
        remaining = deadline - time.time()
        if remaining <= 0:
            break
        time.sleep(min(max(1, poll_interval), remaining))
    warn(
        "IndexNow skipped: published news URLs are not live yet after "
        f"{wait_seconds}s: {', '.join(last_pending[:4])}"
    )
    return False


def submit(endpoint: str, payload: dict, timeout: int = 30) -> bool:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            resp_body = resp.read(512).decode("utf-8", "replace")
        if status in (200, 202):
            print(
                f"IndexNow accepted: HTTP {status}, {len(payload['urlList'])} URLs submitted."
            )
            return True
        warn(f"IndexNow request returned HTTP {status}: {resp_body}")
        return False
    except urllib.error.HTTPError as exc:
        resp_body = exc.read(512).decode("utf-8", "replace")
        warn(f"IndexNow request failed: HTTP {exc.code} {resp_body}")
        return False
    except Exception as exc:
        warn(f"IndexNow request failed: {exc}")
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", default="", help="News date YYYY-MM-DD (defaults to data/latest.json)")
    parser.add_argument("--base-url", default=f"https://{DEFAULT_HOST}")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--key", default=os.environ.get("INDEXNOW_KEY", DEFAULT_KEY))
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--wait-seconds", type=int, default=360)
    parser.add_argument("--poll-interval", type=int, default=15)
    parser.add_argument("--dry-run", action="store_true", help="Print payload without live-check or POST")
    parser.add_argument("--skip-live-check", action="store_true", help="Skip live 200 checks (for local tests)")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    date = validate_date(args.date) if args.date else load_date_from_latest(repo_root)
    if not date:
        print("No new or updated news URLs; skipping IndexNow submission.")
        return 0

    base_url = args.base_url.rstrip("/")
    key = args.key.strip()
    key_location = f"https://{args.host}/{key}.txt"
    urls = build_urls(base_url, date)
    if not urls:
        print("No new or updated news URLs; skipping IndexNow submission.")
        return 0

    payload = {
        "host": args.host,
        "key": key,
        "keyLocation": key_location,
        "urlList": urls,
    }

    if args.dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if not args.skip_live_check:
        if not verify_key_file(base_url, key):
            return 0
        if not wait_until_live(urls, args.wait_seconds, args.poll_interval):
            return 0

    submit(args.endpoint, payload)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # Never break the release workflow on IndexNow issues.
        warn(f"IndexNow push aborted without failing the release: {exc}")
        sys.exit(0)