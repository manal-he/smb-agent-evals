import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from smb_agent.agent.llm.mock import MockLLM
from smb_agent.agent.service import AgentService
from smb_agent.api.app import create_app

EMAIL = {
    "from": "new.person@example.com",
    "from_name": "New Person",
    "subject": "Devis",
    "body": "Bonjour, je voudrais un devis pour 2 mitigeurs. Maison construite en 1990, "
    "3 rue du Test, 69000 Villedemo.",
}


def client_for(settings, **overrides):
    s = settings.model_copy(update=overrides)
    return TestClient(create_app(s, AgentService(s, llm=MockLLM())))


def sign(secret: str, raw: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


def test_dev_mode_flow_webhook_to_approval(settings):
    with client_for(settings) as c:
        assert c.get("/healthz").json()["ok"]
        run = c.post("/webhooks/inbound-email", json=EMAIL).json()
        assert run["status"] == "awaiting_approval" and run["needs_attention"] is True
        full = c.get(f"/runs/{run['run_id']}").json()
        assert [t["name"] for t in full["trace"]][:2] == ["find_customer", "upsert_customer"]
        done = c.post(f"/runs/{run['run_id']}/approvals", json={"decisions": {"A1": True}, "approver": "me"}).json()
        assert done["status"] == "completed" and done["approvals"][0]["approver"] == "me"
        again = c.post(f"/runs/{run['run_id']}/approvals", json={"decisions": {"A1": True}, "approver": "me"})
        assert again.status_code == 409
        assert c.get("/runs/nope").status_code == 404


def test_webhook_by_message_id_and_inbox(settings):
    with client_for(settings) as c:
        assert {m["id"] for m in c.get("/inbox").json()["messages"]} >= {"M-1001", "M-1004"}
        run = c.post("/webhooks/inbound-email", json={"message_id": "M-1004"}).json()
        assert run["status"] == "closed_spam" and run["needs_attention"] is False
        assert c.post("/webhooks/inbound-email", json={"subject": "x"}).status_code == 422


def test_hmac_and_token_auth(settings):
    secret = "test-secret-value"
    with client_for(settings, webhook_secret=SecretStr(secret)) as c:
        raw = json.dumps(EMAIL).encode()
        assert c.post("/webhooks/inbound-email", content=raw).status_code == 401
        bad = c.post("/webhooks/inbound-email", content=raw, headers={"X-Signature": sign("wrong", raw)})
        assert bad.status_code == 401
        ok = c.post("/webhooks/inbound-email", content=raw, headers={"X-Signature": sign(secret, raw)})
        assert ok.status_code == 200
        tok = c.post("/webhooks/inbound-email", content=raw, headers={"X-Webhook-Token": secret})
        assert tok.status_code == 200


@pytest.mark.parametrize("path", ["/runs", "/inbox"])
def test_prod_fails_closed_without_secrets(settings, path):
    with client_for(settings, env="prod") as c:
        assert c.post("/webhooks/inbound-email", json=EMAIL).status_code == 503
        assert c.get(path).status_code == 503


def test_bearer_token_required_when_configured(settings):
    with client_for(settings, env="prod", api_token=SecretStr("api-test-token")) as c:
        assert c.get("/runs").status_code == 401
        assert c.get("/runs", headers={"Authorization": "Bearer api-test-token"}).status_code == 200


def test_ui_served(settings):
    with client_for(settings) as c:
        html = c.get("/").text
        assert "Atelier Demo" in html and "innerHTML" not in html  # DOM built with textContent only
