"""Check which Telegram bot token an orchestrated tenant resolves to, without printing it.

Run in YOUR terminal (not through an agent). Needs ORCHESTRATOR_BASE_URL and
ORCHESTRATOR_SERVICE_TOKEN in the environment. Prints only: bot id, last 4 chars,
and the bot's @username as reported by Telegram getMe. The full token is never printed.

Usage: python scripts/check_telegram_token.py <host>
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from typing import Any


def _call(req: urllib.request.Request) -> dict:
    with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310  # nosec B310
        return json.load(resp)


def _find(obj: Any, key: str) -> Any:  # first value for `key` anywhere in nested JSON
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = _find(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find(v, key)
            if r is not None:
                return r
    return None


def main() -> int:
    """Print which Telegram bot the given host resolves to."""
    host = sys.argv[1]
    base = os.environ["ORCHESTRATOR_BASE_URL"].rstrip("/")
    if not base.startswith("https://"):
        print("the orchestrator address must start with https://")
        return 1
    auth = {"Authorization": f"Bearer {os.environ['ORCHESTRATOR_SERVICE_TOKEN']}"}

    rt = _call(urllib.request.Request(f"{base}/v1/runtime/by-host?host={host}", headers=auth))  # noqa: S310
    tenant = rt.get("tenant") or _find(rt, "tenant") or _find(rt, "tenant_id")
    ref = None
    for p in _find(rt, "publishers") or []:
        if isinstance(p, dict) and p.get("type") == "telegram":
            ref = p.get("credentials_ref")
    ref = ref or (_find(rt, "credentials_refs") or {}).get("telegram")
    print(f"tenant={tenant} telegram_credentials_ref={ref}")
    if not (tenant and ref):
        print("tenant or telegram ref missing in runtime config")
        return 1

    creds = _call(
        urllib.request.Request(  # noqa: S310
            f"{base}/v1/credentials/resolve",
            data=json.dumps({"credentials_ref": ref}).encode(),
            headers={**auth, "X-Tenant": str(tenant), "Content-Type": "application/json"},
            method="POST",
        )
    )
    token = creds["bot_token"]
    print(f"version={creds.get('version')} bot_id={token.split(':')[0]} last4={token[-4:]}")
    me = _call(urllib.request.Request(f"https://api.telegram.org/bot{token}/getMe"))
    print(f"telegram getMe ok={me.get('ok')} username=@{me.get('result', {}).get('username')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
