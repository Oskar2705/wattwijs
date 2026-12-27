"""Het uploadscript voor TestFlight, tegen een nagebootste App Store Connect (bouwen kan alleen op een Mac)."""

import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("testflight", Path(__file__).parent.parent / "ios/ci/testflight.py")
testflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(testflight)


class FakeApple:
    def __init__(self, ids=()):
        self.ids = [self._item(i) for i in ids]
        self.caps: list[str] = []
        self.posts: list[str] = []

    @staticmethod
    def _item(identifier):
        return {"id": f"id-{identifier}", "attributes": {"identifier": identifier, "seedId": "TEAM123456"}}

    def __call__(self, method, path, params=None, body=None):
        if method == "POST":
            self.posts.append(path)
            attrs = body["data"]["attributes"]
            if path == "bundleIds":
                self.ids.append(self._item(attrs["identifier"]))
                return {"data": self.ids[-1]}
            self.caps.append(attrs["capabilityType"])
            return {"data": {}}
        if path == "bundleIds":  # Apple zoekt ruim: ook de widget komt mee
            return {"data": [i for i in self.ids if i["attributes"]["identifier"].startswith(params["filter[identifier]"])]}
        return {"data": [{"attributes": {"capabilityType": c}} for c in self.caps]}


def test_bundle_id_wordt_een_keer_aangemaakt_met_meldingen():
    apple = FakeApple(ids=["nl.test.app.widget"])
    for _ in range(2):
        assert testflight.ensure_bundle_id(apple, "nl.test.app", "Test", push=True) == "TEAM123456"
    assert apple.posts == ["bundleIds", "bundleIdCapabilities"]


def test_instellingen_lezen():
    text = "APP_DISPLAY_NAME = Test\nWATTWIJS_URL = https:/$()/test.example\nLEEG =\nVOL = x\n"
    assert testflight.setting(text, "WATTWIJS_URL") == "https:/$()/test.example"
    with pytest.raises(SystemExit):
        testflight.setting(text, "LEEG")


def test_ontbrekende_secrets_worden_genoemd(monkeypatch):
    for k in ("ASC_KEY_P8", "ASC_KEY_ID", "ASC_ISSUER_ID", "IOS_LOCAL_XCCONFIG"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(SystemExit, match="ASC_KEY_P8"):
        testflight.main([])


def _groups(*groups):
    """Nagebootste testgroepen: (automatisch, testers)."""
    def call(method, path, params=None, body=None):
        if path == "betaGroups":
            return {"data": [{"id": str(i), "attributes": {"isInternalGroup": True, "hasAccessToAllBuilds": auto}}
                             for i, (auto, _) in enumerate(groups)]}
        return {"data": [{"id": t} for t in groups[int(path.split("/")[1])][1]]}
    return call


def test_alleen_de_eigen_tester_krijgt_een_build_vanzelf():
    testflight.check_automatic_testers(_groups((True, ["ik"]), (False, ["ander"])), "app")


@pytest.mark.parametrize("groups", [
    [(True, ["ik", "ander"])],                 # samen in één automatische groep
    [(True, ["ik"]), (True, ["ander"])],       # tweede groep per ongeluk ook automatisch
    [(False, ["ik"])],                         # niemand krijgt hem vanzelf
])
def test_upload_stopt_bij_verkeerde_testgroepen(groups):
    with pytest.raises(SystemExit):
        testflight.check_automatic_testers(_groups(*groups), "app")
