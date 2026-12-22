"""The one admin identity test setups sign in as (not collected: no ``test_`` prefix).

An admin cookie counts only while its ``email`` claim is on the Auth0 allowlist in force for the
request. Test setups that mint an admin cookie therefore mint it for ``ADMIN_EMAIL`` and put
``ADMIN_EMAIL`` on the allowlist: ``ADMIN_LOGIN_EMAILS`` in standalone mode (see ``ADMIN_ALLOWLIST_ENV``),
the runtime config's Auth0 admin emails in orchestrated mode.
"""

from __future__ import annotations

ADMIN_EMAIL = "admin@example.test"

# Standalone allowlist env, merged into a setup's Auth0 env vars.
ADMIN_ALLOWLIST_ENV = {"ADMIN_LOGIN_EMAILS": ADMIN_EMAIL}
