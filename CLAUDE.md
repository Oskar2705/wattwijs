# Wattwijs – notes for coding agents

Self-hosted home energy dashboard: FastAPI back end in `app/`, plain HTML/CSS/JS front end in `app/static/` (no build step, no framework), SQLite in `DATA_DIR`. The iPhone app in `ios/` is a thin shell around the same web app.

## Layout
- `app/integrations/` – one file per device brand, registered with `@register(role, key, ...)`. Roles: grid, battery, solar, heatpump, aircon, heating (live `run(src)` loops) and panels, prices (providers). Template: `_template.py`. Selection: `<ROLE>_INTEGRATION`, otherwise inferred from legacy env vars in `integrations.selected()`.
- `app/state.py` – live snapshot; house = grid + solar + battery AC output.
- `app/daylight.py` – is it dark? A silent inverter at night counts as 0 W, not as an outage.
- `app/comparelog.py` keeps the hourly solar forecast and meter readings (sends nothing); `app/comparebattery.py` compares the battery's real control with our own plan on the same days.
- `app/backup.py` – nightly copy of the database to `DATA_DIR/backup` (not in demo mode).
- `app/panels.py` – per-panel check (compare with neighbours in the same row of `PANEL_LAYOUT`).
- `app/prices.py`, `app/notifier.py`, `app/push.py`, `app/exportwatch.py` – prices/costs, push messages, Web Push, export push.
- `app/batteryplan.py` (pure planner), `app/batterycontrol.py` (sends the plan), `app/testbattery.py` (short test on a real battery that restores its settings), `app/checkplan.py` (what smart charging would have yielded on the stored history).
- `app/batterywatch.py` – read-only, runs whenever a battery is configured: which mode the battery is in (`steering` from the integration), every settings change in table `battery_modes`, "tech" alerts, and today's and this month's yield for the card. Smart charging limits set in the app live in `kv` (`batterycontrol.limits()`).
- `app/batteryview.py` – read-only, for the battery part of the price chart: measured level today, what our plan would do per quarter ("laadt", "levert", "bewaart") and the expected saving per day. In `proef` this is our plan, not what the battery's own app will do; keep that difference visible. While the maker's AI mode steers, its time slots are logged in table `battery_slots`. For Geschiedenis it keeps our first plan of each day (`battery_plan_day`) and puts both plans next to what the battery did.
- `app/apns.py` – push to the iOS app through Apple (APNs); the web app uses Web Push. Both share the subscription table and per-type settings in `app/push.py`.
- `ios/` – iOS app and widget, see below.
- tado allows 100 API requests a day without Auto-Assist: keep polling sparse and don't refetch after commands.
- `tests/` – pytest, recorded device responses. Run `pytest -q`.

## Rules
- Integrations are **read-only**: never change device settings. Only exceptions: the `aircon` and `heating` roles, and only on an explicit user action in the Klimaat tab (`src.control`). `AIRCO_CONTROL=0` makes the air conditioners read-only. One role may act on its own: `battery`, only through `app/batterycontrol.py` and only with `BATTERY_CONTROL=1` (default off). There the resting state is always the battery's own control, charge commands expire by themselves, and the user can switch it off in the app.
- Never crash a loop: catch, `src.error(msg)`, back off, retry.
- The UI text is **Dutch**, short plain sentences, for a non-technical user. Code comments and docs may be English.
- No personal data in the repo: no real IPs, serials, site IDs, names or addresses. Screenshots only from `DEMO=1`.
- Static assets are cache-busted automatically (`ASSET_VERSION`); no manual version bumps needed.

## Run locally
```bash
pip install -r requirements.txt pytest
DEMO=1 DATA_DIR=./data uvicorn app.main:app --reload
```

## iOS app (`ios/`)
SwiftUI, iOS 17+, iPhone only. Full setup guide: `ios/README.md`.
- `App/` – `WKWebView` that loads the server address, plus push registration and an offline screen. `Widget/` – home screen widget. `Shared/` – code used by both.
- The Xcode project is generated: edit `project.yml`, never `*.xcodeproj` (git-ignored), and run `xcodegen` after changing it or adding files.
- Own name, bundle ID, Team ID and server address go in `ios/Local.xcconfig` (git-ignored). `Config.xcconfig` keeps neutral defaults.
- Installed apps lag behind the server, so keep these compatible with older builds:
  - page ↔ app: `window.feithNative`, the `feith` message handler (`enablePush`, `disablePush`) and the `feith-native-push` event (`PushManager.swift`, `renderPushNative` in `app.js`);
  - `POST /api/push/apns`;
  - the `/api/live` fields the widget reads (`Shared/LiveData.swift`).
- The app and widget send no login, so they don't work with `BASIC_AUTH_USER` set. Protect the server another way, such as Tailscale.
- Building needs a Mac with Xcode 26+ (Apple refuses uploads from older versions). CI compiles the app and widget unsigned on pull requests that change `ios/` (`.github/workflows/ios.yml`). The manual *TestFlight* workflow (`testflight.yml`, `ios/ci/testflight.py`) builds, signs and uploads on a GitHub Mac, with the App Store Connect key from the repository secrets. Its logs are public: never print settings or full xcodebuild output, and never keep the signed app as an artifact. Push and the widget can only be fully tested on a real iPhone.

## Roll out
Never roll out, upload a build or change `.env` unless the user asks.

**Web app and server** (`app/`): no app build needed, but every phone gets the change at once. TestFlight does not protect against a mistake here.
1. `pytest -q`, and check the change with `DEMO=1`.
2. Merge to `main` once CI is green.
3. On the Raspberry Pi that runs the container, over SSH from your own PC (through Tailscale): `ssh <user>@<pi> wattwijs/uitrol.sh`. It pulls `main`, builds the image on the Pi while the old version keeps running, checks that the app starts and lists the sources. If the build or the start fails, it puts the old version back. `.env` and `data/` stay as they are.
4. Read the last lines: `GELUKT`, `NIETS NIEUWS` or `MISLUKT`. The script only checks that the app starts, so look at the changed screen yourself too.
5. Something wrong after all? `uitrol.sh terug` puts back the version from before the last rollout, without a rebuild. Fix or revert `main` before the next rollout, or the same version comes back.

The script also applies a change in `.env`.

**iOS app** (`ios/`): only for changes in `ios/`, or when the current build nears 90 days (TestFlight builds expire).
1. If the build needs a server change, roll out the server first.
2. Merge to `main`, then run the *TestFlight* workflow in GitHub Actions. It numbers the build itself.
3. Or on a Mac: raise `CURRENT_PROJECT_VERSION` in `project.yml`, run `xcodegen`, then Product → Archive → Distribute App → TestFlight. Use a number above the last workflow build.
4. Test on the maintainer's own iPhone first: opening the app, a notification, the widget.
5. Only then give the build to the other testers. This needs two internal TestFlight groups; create the second one **without** "Enable automatic distribution" and add the tested build by hand. With one automatic group, everyone gets an untested build.

Push to the app needs `data/apns.p8` and `APNS_KEY_ID`, `APNS_TEAM_ID` and `APNS_TOPIC` (= the bundle ID) in `.env`. Builds run from Xcode use Apple's sandbox, TestFlight builds use production; the app reports which. Never commit the key.
