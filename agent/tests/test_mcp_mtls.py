"""The agent relies on ADK to present the Agent Identity's workload certificate to
mcp-shop. These tests pin that ADK behaviour, so an ADK upgrade that drops it fails
here instead of in production (401 from mcp-shop's mTLS URL)."""

import datetime
import json
from pathlib import Path

import google.auth
import google.auth.credentials
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from shop_agent.agent import shop_tools


class _FakeCredentials(google.auth.credentials.Credentials):
    def refresh(self, request):
        self.token = "access-token"


def _write_workload_certificate_config(directory: Path) -> Path:
    """The layout Agent Runtime mounts under /var/run/secrets/workload-spiffe-credentials."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "agent")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / "certificates.pem"
    key_path = directory / "private_key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    config = directory / "credentials.json"
    config.write_text(
        json.dumps(
            {"cert_configs": {"workload": {"cert_path": str(cert_path), "key_path": str(key_path)}}}
        )
    )
    return config


@pytest.fixture
def no_client_certificate(monkeypatch, tmp_path):
    monkeypatch.delenv("GOOGLE_API_USE_CLIENT_CERTIFICATE", raising=False)
    monkeypatch.delenv("CLOUDSDK_CONTEXT_AWARE_CERTIFICATE_CONFIG_FILE_PATH", raising=False)
    # Points at a file that does not exist, so no default config is picked up either.
    monkeypatch.setenv("GOOGLE_API_CERTIFICATE_CONFIG", str(tmp_path / "missing.json"))
    monkeypatch.setattr(google.auth, "default", lambda **_: (_FakeCredentials(), "test-project"))


async def test_adk_presents_the_workload_certificate_to_mcp_shop(
    no_client_certificate, monkeypatch, tmp_path
):
    monkeypatch.setenv(
        "GOOGLE_API_CERTIFICATE_CONFIG", str(_write_workload_certificate_config(tmp_path))
    )

    transport = await shop_tools._mcp_session_manager._get_mtls_transport()

    assert transport is not None
    try:
        assert transport._auth_session._is_mtls is True
    finally:
        await transport.aclose()


async def test_without_a_workload_certificate_mcp_uses_plain_https(no_client_certificate):
    assert await shop_tools._mcp_session_manager._get_mtls_transport() is None
