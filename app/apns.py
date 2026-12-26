"""Pushmeldingen naar de iOS-app via Apple Push Notification service (APNs).

De webapp op het beginscherm krijgt zijn meldingen via Web Push (zie push.py). De iOS-app
registreert zich bij Apple en geeft zijn apparaattoken aan de server; die stuurt de melding
dan rechtstreeks naar Apple. Daarvoor is één sleutel nodig uit het Apple-ontwikkelaarsaccount
(Certificates, Identifiers & Profiles → Keys → Apple Push Notifications service):

    APNS_KEY_FILE=/data/apns.p8     (standaard: apns.p8 in DATA_DIR)
    APNS_KEY_ID=ABC123DEFG          (de Key ID van die sleutel)
    APNS_TEAM_ID=XYZ987TEAM         (je Team ID)
    APNS_TOPIC=nl.voorbeeld.wattwijs  (de bundle-ID van de app)

Builds uit TestFlight en de App Store gebruiken Apples productieserver, builds die je rechtstreeks
vanuit Xcode op een telefoon zet de testserver ('sandbox'); de app geeft zelf door welke het is.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

from .config import config

log = logging.getLogger(__name__)

PRODUCTION = "https://api.push.apple.com"
SANDBOX = "https://api.sandbox.push.apple.com"
TOKEN_MAX_AGE = 45 * 60  # Apple wil een token van maximaal een uur oud, en niet vaker dan elke 20 min een nieuwe
GONE = {"BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic", "ExpiredToken"}

_lock = threading.Lock()
_jwt: tuple[float, str] = (0.0, "")


def key_path() -> str:
    return config.apns_key_file or os.path.join(config.data_dir, "apns.p8")


def configured() -> bool:
    return bool(config.apns_key_id and config.apns_team_id and config.apns_topic and os.path.exists(key_path()))


def _auth_token() -> str:
    global _jwt
    with _lock:
        made, tok = _jwt
        if tok and time.time() - made < TOKEN_MAX_AGE:
            return tok
        import jwt

        with open(key_path()) as f:
            key = f.read()
        tok = jwt.encode({"iss": config.apns_team_id, "iat": int(time.time())}, key, algorithm="ES256",
                         headers={"kid": config.apns_key_id})
        _jwt = (time.time(), tok)
        return tok


def build_payload(p: dict[str, Any]) -> dict[str, Any]:
    """Zelfde inhoud als de webmelding: titel, tekst, en de plek in de app om te openen."""
    return {
        "aps": {
            "alert": {"title": p.get("title") or "", "body": p.get("body") or ""},
            "sound": "default",
            "thread-id": p.get("tag") or "algemeen",  # meldingen van dezelfde soort worden samen gegroepeerd
        },
        "url": p.get("url") or "/",
    }


def send_sync(sub: dict[str, Any], p: dict[str, Any], base: str | None = None) -> tuple[bool, str]:
    """Verstuurt één melding. Bij een token dat niet meer bestaat begint de tekst met 410,
    zodat push._deliver het apparaat opruimt (net als bij een verlopen webabonnement)."""
    import httpx

    if not configured():
        return False, "APNs niet ingesteld (APNS_KEY_ID, APNS_TEAM_ID, APNS_TOPIC en de sleutel)"
    url = f"{base or (SANDBOX if sub.get('sandbox') else PRODUCTION)}/3/device/{sub['token']}"
    headers = {
        "authorization": f"bearer {_auth_token()}",
        "apns-topic": config.apns_topic,
        "apns-push-type": "alert",
        "apns-priority": "10",
        "apns-expiration": str(int(time.time()) + 12 * 3600),
    }
    if p.get("tag"):
        headers["apns-collapse-id"] = str(p["tag"])[:64]  # nieuwere melding van dezelfde soort vervangt de oude
    try:
        with httpx.Client(http2=True, timeout=15) as client:
            r = client.post(url, json=build_payload(p), headers=headers)
    except Exception as exc:  # noqa: BLE001
        return False, f"APNs onbereikbaar: {exc}"
    if r.status_code == 200:
        return True, "ok"
    try:
        reason = r.json().get("reason") or ""
    except ValueError:
        reason = r.text[:100]
    if r.status_code == 410 or reason in GONE:
        return False, f"410 {reason}"
    return False, f"{r.status_code} {reason}".strip()
