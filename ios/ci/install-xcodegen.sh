#!/bin/bash
# Zet een vaste versie van XcodeGen op een Mac van GitHub. Niet via Homebrew: dat bouwt hem op een Intel-Mac zelf (10+ minuten).
set -euo pipefail
version=2.49.0
sha256=ae5598b33a19ad1e23e775d6648f97375c3529c970905f489358a21055b65e53
cd "$RUNNER_TEMP"
curl -fsSL --retry 3 -o xcodegen.zip "https://github.com/yonaskolb/XcodeGen/releases/download/$version/xcodegen.zip"
echo "$sha256  xcodegen.zip" | shasum -a 256 -c -
unzip -q xcodegen.zip
echo "$RUNNER_TEMP/xcodegen/bin" >> "$GITHUB_PATH"
