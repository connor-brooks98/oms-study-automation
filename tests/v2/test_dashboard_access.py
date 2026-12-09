"""Cloudflare Access guards the public dashboard host; unknown hosts are refused."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from oms_hub.app import create_app
from oms_hub.config import Settings
from oms_hub.security.access import AccessIdentity, AccessTokenInvalid

PUBLIC_HOST = "study.example.com"
_OPEN_APPS: list[tuple[TestClient, Any]] = []


@pytest.fixture(autouse=True)
def _close_apps() -> None:
    yield
    while _OPEN_APPS:
        client, app = _OPEN_APPS.pop()
        client.close()
        app.state.database.close()


class AcceptingAccessVerifier:
    def verify(self, assertion: str) -> AccessIdentity:
        assert assertion == "valid-cloudflare-jwt"
        now = datetime.now(UTC)
        return AccessIdentity(
            email="connor@example.com", subject="connor", issued_at=now, expires_at=now
        )


class RejectingAccessVerifier:
    def verify(self, assertion: str) -> AccessIdentity:
        del assertion
        raise AccessTokenInvalid("not_yet_valid")


def _prepared_client(tmp_path: Path) -> tuple[TestClient, Any]:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        database_url=f"sqlite:///{tmp_path / 'hub.db'}",
        allow_local_access=True,
        public_hostname=PUBLIC_HOST,
        cloudflare_access_issuer="https://study.cloudflareaccess.com",
        cloudflare_access_audience="audience",
        cloudflare_access_allowed_email="connor@example.com",
    )
    app = create_app(settings)
    app.state.access_verifier = AcceptingAccessVerifier()
    prepared = (TestClient(app), app)
    _OPEN_APPS.append(prepared)
    return prepared


def test_dashboard_access_matrix(tmp_path) -> None:
    client, _ = _prepared_client(tmp_path)

    assert client.get("/health/live").status_code == 200
    public = {"host": PUBLIC_HOST, "cf-access-jwt-assertion": "valid-cloudflare-jwt"}
    assert client.get("/lectures", headers=public).status_code == 200
    assert client.get("/lectures", headers={"host": PUBLIC_HOST}).status_code == 401
    assert client.get("/health", headers={"host": "unknown.example"}).status_code == 400


def test_invalid_access_assertion_logs_only_safe_reason(tmp_path, caplog) -> None:
    client, app = _prepared_client(tmp_path)
    app.state.access_verifier = RejectingAccessVerifier()

    with caplog.at_level("WARNING", logger="oms_hub.app"):
        response = client.get(
            "/lectures",
            headers={"host": PUBLIC_HOST, "cf-access-jwt-assertion": "sentinel-private-jwt"},
        )

    assert response.status_code == 401
    assert response.json() == {"detail": "Cloudflare Access identity is invalid"}
    messages = [record.getMessage() for record in caplog.records if record.name == "oms_hub.app"]
    assert messages == ["cloudflare_access_validation_failed reason=not_yet_valid"]
    logged = "\n".join(messages)
    for sensitive in ("sentinel-private-jwt", "connor@example.com", "audience", "/lectures"):
        assert sensitive not in logged
