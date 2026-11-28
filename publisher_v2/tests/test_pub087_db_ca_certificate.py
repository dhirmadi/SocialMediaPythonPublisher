"""PUB-087: verify the database server's TLS certificate.

The Hetzner Postgres CA ships in the slug at ``certs/hetzner-sqlca.crt`` so that
``PGSSLMODE=verify-full`` + ``PGSSLROOTCERT=/app/certs/hetzner-sqlca.crt`` make
asyncpg refuse any server whose certificate that CA did not sign.
"""

from __future__ import annotations

import hashlib
import ssl
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CA_PATH = REPO_ROOT / "certs" / "hetzner-sqlca.crt"
CONFIG_DOC = REPO_ROOT / "docs_v2" / "05_Configuration" / "CONFIGURATION.md"
PINNED_SHA256 = "0C:2F:66:73:68:A8:03:14:E2:45:5E:1D:FF:FE:89:64:85:4D:9D:11:2F:C6:F5:A3:68:CF:D2:AE:93:6A:74:27"


def test_pub087_ca_file_loads_as_single_certificate() -> None:
    """AC1: exactly one PEM block, starting at byte 0, loadable as a CA file."""
    text = CA_PATH.read_text(encoding="ascii")
    assert text.startswith("-----BEGIN CERTIFICATE-----")
    assert text.count("-----BEGIN CERTIFICATE-----") == 1
    ssl.create_default_context(cafile=str(CA_PATH))


def test_pub087_ca_file_matches_pinned_fingerprint() -> None:
    """AC2: the SHA-256 of the DER encoding equals the pinned Hetzner CA fingerprint."""
    der = ssl.PEM_cert_to_DER_cert(CA_PATH.read_text(encoding="ascii"))
    fingerprint = ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())
    assert fingerprint == PINNED_SHA256


def test_pub087_ca_file_has_no_private_key() -> None:
    """AC3: the committed file is a public certificate only."""
    assert "PRIVATE KEY" not in CA_PATH.read_text(encoding="ascii")


def test_pub087_configuration_doc_documents_pgssl_vars() -> None:
    """AC5: the configuration doc carries the operator-facing literals."""
    text = CONFIG_DOC.read_text(encoding="utf-8")
    for required in (
        "PGSSLMODE=verify-full",
        "PGSSLROOTCERT=/app/certs/hetzner-sqlca.crt",
        "sslmode=",
        "ssl=",
        "fetlife-staging-org",
    ):
        assert required in text, required
