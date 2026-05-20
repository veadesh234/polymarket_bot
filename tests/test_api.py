from __future__ import annotations

from fastapi.testclient import TestClient

from app.api import app

client = TestClient(app)


def test_health():
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_status_exposes_flags_without_secrets():
    resp = client.get("/status")
    assert resp.status_code == 200
    body = resp.json()
    assert "auto_execute_enabled" in body
    assert "kill_switch" in body
    assert "version" in body
    # never leak credentials
    assert "wallet_private_key" not in body
    assert "twilio_auth_token" not in body
