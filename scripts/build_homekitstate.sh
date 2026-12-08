#!/usr/bin/env bash
# Build HomeKitState.app (Mac Catalyst) signed by your Apple Developer team.
#   scripts/build_homekitstate.sh   -> build/HomeKitState/Build/Products/Debug-maccatalyst/HomeKitState.app
# Needs xcodegen and Xcode signed in to your team, an explicit App ID with the
# HomeKit capability, and app/HomeKitState/Signing.local.xcconfig (see README).
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
proj_dir="$root/app/HomeKitState"
derived="$root/build/HomeKitState"
app="$derived/Build/Products/Debug-maccatalyst/HomeKitState.app"
xcb=(xcodebuild -project "$proj_dir/HomeKitState.xcodeproj" -scheme HomeKitState
     -destination 'platform=macOS,variant=Mac Catalyst' -configuration Debug)

command -v xcodegen >/dev/null || { echo "build_homekitstate: xcodegen not found (brew install xcodegen)" >&2; exit 1; }
(cd "$proj_dir" && xcodegen generate --quiet)

errlog="$(mktemp)"
trap 'rm -f "$errlog"' EXIT
if ! settings="$("${xcb[@]}" -showBuildSettings 2>"$errlog")"; then
  cat "$errlog" >&2
  echo "build_homekitstate: xcodebuild -showBuildSettings failed (output above); check Xcode and $proj_dir/project.yml" >&2
  exit 1
fi
team="$(awk -F' = ' '$1 ~ /^ *DEVELOPMENT_TEAM$/ {print $2; exit}' <<<"$settings")"
bundle="$(awk -F' = ' '$1 ~ /^ *PRODUCT_BUNDLE_IDENTIFIER$/ {print $2; exit}' <<<"$settings")"
if [ -z "$team" ] || [ "$team" = YOUR_TEAM_ID ] || [[ "$bundle" == com.example.* ]]; then
  cat >&2 <<EOF
build_homekitstate: signing placeholders still in effect (team '$team', bundle id '$bundle').
Create $proj_dir/Signing.local.xcconfig with:
  DEVELOPMENT_TEAM = <your team id>
  PRODUCT_BUNDLE_IDENTIFIER = <your explicit App ID with the HomeKit capability>
EOF
  exit 1
fi

"${xcb[@]}" -derivedDataPath "$derived" \
  -allowProvisioningUpdates -allowProvisioningDeviceRegistration build

if ! codesign -d --entitlements - "$app" 2>/dev/null | grep -q com.apple.developer.homekit; then
  echo "build_homekitstate: $app is not signed with the HomeKit entitlement (check the App ID's capabilities)" >&2
  exit 1
fi

echo "Built $app (team $team, bundle id $bundle)"
echo "Install: rm -rf ~/Applications/HomeKitState.app && mkdir -p ~/Applications && ditto \"$app\" ~/Applications/HomeKitState.app"
echo "Run:     python3 scripts/homekit_state.py   (first run: allow HomeKit access when asked)"
