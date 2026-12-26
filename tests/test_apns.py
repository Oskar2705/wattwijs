import asyncio
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app import apns, push
from app.config import config


class FakeApple:
    """Doet zich voor als Apples pushserver: neemt de melding aan en onthoudt wat er binnenkwam."""

    def __init__(self, status=200, reason=""):
        self.received = []
        svc = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                svc.received.append((self.path, {k.lower(): v for k, v in self.headers.items()}, json.loads(body)))
                out = json.dumps({"reason": reason}).encode() if reason else b""
                self.send_response(status)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"


@pytest.fixture
def apple(monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())
    path = os.path.join(tempfile.mkdtemp(), "apns.p8")
    with open(path, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    monkeypatch.setattr(config, "apns_key_file", path)
    monkeypatch.setattr(config, "apns_key_id", "KEY1234567")
    monkeypatch.setattr(config, "apns_team_id", "TEAM123456")
    monkeypatch.setattr(config, "apns_topic", "nl.test.wattwijs")
    monkeypatch.setattr(apns, "_jwt", (0.0, ""))
    for s in push.subscriptions():
        push.unsubscribe(s["endpoint"])

    def start(status=200, reason=""):
        svc = FakeApple(status, reason)
        monkeypatch.setattr(apns, "PRODUCTION", svc.url)
        monkeypatch.setattr(apns, "SANDBOX", svc.url)
        return svc

    start.public_key = key.public_key()
    return start


def test_ios_app_gets_broadcast(apple):
    svc = apple()
    token = "ab" * 32
    endpoint, prefs = push.subscribe_apns(token, False, {"tech": False}, "iPhone-app")
    assert endpoint == f"apns:{token}" and prefs["panels"] is True
    sent = asyncio.run(push.broadcast("panels", "✅ Zonnepaneel 1.1.4 werkt weer normaal", "De melding is gesloten.",
                                      url="/#panelen", tag="panel-X"))
    assert sent == 1
    path, headers, body = svc.received[0]
    assert path == f"/3/device/{token}"
    assert headers["apns-topic"] == "nl.test.wattwijs" and headers["apns-collapse-id"] == "panel-X"
    claims = jwt.decode(headers["authorization"].split()[1], apple.public_key, algorithms=["ES256"])
    assert claims["iss"] == "TEAM123456"
    assert jwt.get_unverified_header(headers["authorization"].split()[1])["kid"] == "KEY1234567"
    assert body["aps"]["alert"]["title"].startswith("✅ Zonnepaneel") and body["url"] == "/#panelen"
    # instellingen per soort melding gelden ook voor de app
    assert asyncio.run(push.broadcast("tech", "x", "y")) == 0


def test_uninstalled_app_is_removed(apple):
    apple(410, "Unregistered")
    endpoint, _ = push.subscribe_apns("cd" * 32, False, None, None)
    assert asyncio.run(push.broadcast("panels", "t", "b")) == 0
    assert push.get_prefs(endpoint) is None


def test_bad_token_rejected():
    with pytest.raises(ValueError):
        push.subscribe_apns("geen-token", False, None, None)
