"""Bouwt de iOS-app op een Mac van GitHub en zet hem in TestFlight (zie ios/README.md).

De app wordt eerst zonder certificaat gebouwd. Pas bij het exporteren ondertekent Apple hem, met de
App Store Connect API-sleutel. Zo hoeft er geen certificaat of wachtwoord in GitHub te staan en
maakt niet elke build een nieuw ontwikkelcertificaat aan.

    python3 ios/ci/testflight.py --archive-only   bouwen zonder sleutel (de controle in CI)
    python3 ios/ci/testflight.py --no-upload      ook ondertekenen en nakijken, niet uploaden
    python3 ios/ci/testflight.py                  alles, en uploaden naar TestFlight

De logs van een openbare repo zijn voor iedereen te lezen: laat alleen fouten van xcodebuild zien.
"""

from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

IOS = Path(__file__).resolve().parent.parent
API = "https://api.appstoreconnect.apple.com/v1/"
Api = Callable[..., dict[str, Any]]


# ---------------- App Store Connect ----------------


def make_api(key_file: str, key_id: str, issuer: str) -> Api:
    import jwt

    key = Path(key_file).read_text()

    def call(method: str, path: str, params: dict[str, str] | None = None, body: Any = None) -> dict[str, Any]:
        now = int(time.time())
        token = jwt.encode({"iss": issuer, "iat": now, "exp": now + 600, "aud": "appstoreconnect-v1"}, key,
                           algorithm="ES256", headers={"kid": key_id})
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                errors = json.loads(exc.read())["errors"]
                reason = "; ".join(f"{e.get('title')}: {e.get('detail')}" for e in errors)
            except (ValueError, KeyError):
                reason = exc.reason
            raise SystemExit(f"App Store Connect weigert {method} {path.split('/')[0]} ({exc.code}): {reason}") from None

    return call


def ensure_bundle_id(api: Api, identifier: str, name: str, push: bool = False) -> str:
    """Zorgt dat de bundle-ID bestaat (met meldingen aan) en geeft het Team ID terug."""
    # Het filter geeft ook ID's die er alleen op lijken, zoals de widget bij de app.
    found = api("GET", "bundleIds", {"filter[identifier]": identifier, "limit": "200"})["data"]
    item = next((b for b in found if b["attributes"]["identifier"] == identifier), None)
    if item is None:
        item = api("POST", "bundleIds", body={"data": {"type": "bundleIds", "attributes": {
            "identifier": identifier, "name": name, "platform": "IOS"}}})["data"]
        print(f"Bundle-ID voor {name} aangemaakt.")
    if push:
        have = api("GET", f"bundleIds/{item['id']}/bundleIdCapabilities")["data"]
        if not any(c["attributes"]["capabilityType"] == "PUSH_NOTIFICATIONS" for c in have):
            api("POST", "bundleIdCapabilities", body={"data": {
                "type": "bundleIdCapabilities", "attributes": {"capabilityType": "PUSH_NOTIFICATIONS"},
                "relationships": {"bundleId": {"data": {"type": "bundleIds", "id": item["id"]}}}}})
            print("Meldingen aangezet voor de bundle-ID.")
    return item["attributes"]["seedId"]


def find_app(api: Api, identifier: str) -> str | None:
    found = api("GET", "apps", {"filter[bundleId]": identifier})["data"]
    return next((a["id"] for a in found if a["attributes"]["bundleId"] == identifier), None)


def check_automatic_testers(api: Api, app_id: str, allow_more: bool = False) -> None:
    """Stopt als een nieuwe build ongetest bij anderen terechtkomt.

    Een interne groep met automatische distributie krijgt elke build meteen. Dat hoort alleen de groep van
    degene die test te zijn. Namen van groepen en testers komen niet in de (openbare) log.
    """
    groups = api("GET", "betaGroups", {"filter[app]": app_id, "limit": "200"})["data"]
    automatic = [g for g in groups if g["attributes"].get("isInternalGroup") and g["attributes"].get("hasAccessToAllBuilds")]
    testers = {t["id"] for g in automatic
               for t in api("GET", f"betaGroups/{g['id']}/betaTesters", {"limit": "200"})["data"]}
    print(f"Testgroepen: {len(groups)}, waarvan met automatische distributie: {len(automatic)} "
          f"({len(testers)} tester(s) krijgen deze build meteen).")
    if not testers:
        raise SystemExit("Niemand krijgt deze build vanzelf. Maak in TestFlight een interne groep met automatische "
                         "distributie en zet jezelf erin.")
    if len(testers) > 1 and not allow_more:
        raise SystemExit("Meer dan één tester zou deze build ongetest krijgen. Zet de anderen in een interne groep "
                         "zonder automatische distributie, of start de taak met 'meer_testers' aan.")


# ---------------- bouwen ----------------


def xcodebuild(*args: str) -> None:
    r = subprocess.run(["xcodebuild", *args], cwd=IOS, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if r.returncode:
        lines = r.stdout.splitlines()
        errors = [x for x in lines if re.search(r"error[: ]|FAILED", x)]
        print("\n".join(errors or lines[-40:]))
        raise SystemExit(f"xcodebuild {args[0]} is mislukt")


def archive(path: Path, build: str) -> Path:
    subprocess.run(["xcodegen", "--quiet"], cwd=IOS, check=True)
    xcodebuild("archive", "-project", "Wattwijs.xcodeproj", "-scheme", "Wattwijs", "-configuration", "Release",
               "-destination", "generic/platform=iOS", "-archivePath", str(path),
               f"CURRENT_PROJECT_VERSION={build}", "CODE_SIGNING_ALLOWED=NO")
    app = next((path / "Products/Applications").glob("*.app"))
    for bundle in (app, *(app / "PlugIns").glob("*.appex")):
        if plistlib.loads((bundle / "Info.plist").read_bytes()).get("UIDeviceFamily") != [1]:
            raise SystemExit(f"{bundle.name} is niet alleen voor de iPhone gebouwd; Apple weigert de upload dan.")
    # Zonder handtekening raakt het exporteren de rechten kwijt, en dan komen er geen meldingen aan.
    # Daarom een lege (ad-hoc) handtekening mét de rechten; het exporteren vervangt die. Van binnen naar buiten.
    for appex in (app / "PlugIns").glob("*.appex"):
        subprocess.run(["codesign", "--force", "--sign", "-", str(appex)], check=True, capture_output=True)
    subprocess.run(["codesign", "--force", "--sign", "-", "--entitlements", str(IOS / "App/Wattwijs.entitlements"),
                    str(app)], check=True, capture_output=True)
    if "aps-environment" not in entitlements(app):
        raise SystemExit("Het recht op meldingen ontbreekt in de build.")
    return app


def entitlements(app: Path) -> dict[str, Any]:
    out = subprocess.run(["codesign", "-d", "--entitlements", "-", "--xml", str(app)], check=True, capture_output=True)
    return plistlib.loads(out.stdout) if out.stdout else {}


def export(archive_path: Path, out: Path, team: str, auth: list[str], destination: str) -> None:
    options = out.with_suffix(".plist")
    options.write_bytes(plistlib.dumps({
        "method": "app-store-connect", "destination": destination, "signingStyle": "automatic", "teamID": team,
        "testFlightInternalTestingOnly": True, "manageAppVersionAndBuildNumber": False}))
    xcodebuild("-exportArchive", "-archivePath", str(archive_path), "-exportPath", str(out),
               "-exportOptionsPlist", str(options), "-allowProvisioningUpdates", *auth)


def check_ipa(folder: Path, bundle_id: str) -> None:
    unpacked = folder / "ipa"
    subprocess.run(["ditto", "-x", "-k", str(next(folder.glob("*.ipa"))), str(unpacked)], check=True)
    app = next((unpacked / "Payload").glob("*.app"))
    info = plistlib.loads((app / "Info.plist").read_bytes())
    if info["CFBundleIdentifier"] != bundle_id:
        raise SystemExit("De build heeft een andere bundle-ID dan ingesteld.")
    if entitlements(app).get("aps-environment") != "production":
        raise SystemExit("De build kan geen meldingen van Apples gewone server krijgen.")
    if not list((app / "PlugIns").glob("*.appex")):
        raise SystemExit("De widget zit niet in de build.")
    print("Ondertekend, met meldingen en widget.")


def setting(text: str, key: str) -> str:
    m = re.search(rf"^[ \t]*{key}[ \t]*=[ \t]*(.+?)[ \t]*$", text, re.M)
    if not m:
        raise SystemExit(f"{key} ontbreekt in IOS_LOCAL_XCCONFIG")
    return m.group(1)


def main(args: list[str]) -> None:
    build = os.environ.get("BUILD_NUMBER") or "1"
    tmp = Path(tempfile.mkdtemp())
    path = tmp / "Wattwijs.xcarchive"
    if "--archive-only" in args:
        archive(path, build)
        print("App en widget bouwen zonder fouten.")
        return

    missing = [k for k in ("ASC_KEY_P8", "ASC_KEY_ID", "ASC_ISSUER_ID", "IOS_LOCAL_XCCONFIG") if not os.environ.get(k)]
    if missing:
        raise SystemExit("Deze secrets ontbreken nog in GitHub: " + ", ".join(missing))
    local = os.environ["IOS_LOCAL_XCCONFIG"].replace("\r", "")
    name, bundle_id, url = (setting(local, k) for k in ("APP_DISPLAY_NAME", "WATTWIJS_BUNDLE_ID", "WATTWIJS_URL"))
    for value in (name, bundle_id, url, url.replace("/$()/", "//")):
        print(f"::add-mask::{value}")
    (IOS / "Local.xcconfig").write_text(local + "\n")

    key_file = tmp / "AuthKey.p8"
    key_file.touch(mode=0o600)
    key_file.write_text(os.environ["ASC_KEY_P8"].replace("\r", "").strip() + "\n")
    key_id, issuer = os.environ["ASC_KEY_ID"].strip(), os.environ["ASC_ISSUER_ID"].strip()
    api = make_api(str(key_file), key_id, issuer)
    team = ensure_bundle_id(api, bundle_id, name, push=True)
    print(f"::add-mask::{team}")
    ensure_bundle_id(api, f"{bundle_id}.widget", f"{name} widget")

    upload = "--no-upload" not in args
    if upload:
        app_id = find_app(api, bundle_id)
        if not app_id:
            raise SystemExit("De bundle-ID staat klaar, maar de app zelf nog niet. Maak hem aan in App Store Connect "
                             "(Apps, +, New App) en start deze taak opnieuw.")
        check_automatic_testers(api, app_id, os.environ.get("ALLOW_MORE_TESTERS") == "true")

    archive(path, build)
    auth = ["-authenticationKeyPath", str(key_file), "-authenticationKeyID", key_id,
            "-authenticationKeyIssuerID", issuer]
    export(path, tmp / "export", team, auth, "export")
    check_ipa(tmp / "export", bundle_id)
    if upload:
        export(path, tmp / "upload", team, auth, "upload")
        print(f"Build {build} is geüpload. Na 5 tot 30 minuten verwerken staat hij in TestFlight.")


if __name__ == "__main__":
    main(sys.argv[1:])
