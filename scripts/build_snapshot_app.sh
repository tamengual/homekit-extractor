#!/usr/bin/env bash
# Build HomeKitSnapshot.app with swiftc and sign it.
#   scripts/build_snapshot_app.sh                                   release build -> build/HomeKitSnapshot.app
#   scripts/build_snapshot_app.sh --test-source DB --test-dest DIR  test build -> build/test/HomeKitSnapshot.app
# Env: SIGN_IDENTITY (default "-", ad-hoc), BUNDLE_ID (default io.github.homekit-extractor.snapshot).
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
src="$root/snapshot/HomeKitSnapshot"
bundle_id="${BUNDLE_ID:-io.github.homekit-extractor.snapshot}"
out="$root/build"
flags=()
test_source="" test_dest=""

while [ $# -gt 0 ]; do
  case "$1" in
    --test-source) test_source="${2:?--test-source needs a path}"; shift 2 ;;
    --test-dest) test_dest="${2:?--test-dest needs a directory}"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
if [ -n "$test_source$test_dest" ]; then
  [ -n "$test_source" ] && [ -n "$test_dest" ] || { echo "--test-source and --test-dest go together" >&2; exit 2; }
  out="$root/build/test"
  bundle_id="$bundle_id.test"
  flags=(-D SNAPSHOT_TEST)
fi

app="$out/HomeKitSnapshot.app"
rm -rf "$app"
mkdir -p "$app/Contents/MacOS"
sources=("$src/main.swift")
if [ ${#flags[@]} -gt 0 ]; then
  esc() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
  printf 'let testSourcePath = "%s"\nlet testDestDir = "%s"\n' "$(esc "$test_source")" "$(esc "$test_dest")" > "$out/TestPaths.swift"
  sources+=("$out/TestPaths.swift")
fi

swiftc -O ${flags[@]+"${flags[@]}"} -o "$app/Contents/MacOS/HomeKitSnapshot" "${sources[@]}"
cp "$src/Info.plist" "$app/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier $bundle_id" "$app/Contents/Info.plist"
codesign --force --options runtime --sign "${SIGN_IDENTITY:--}" "$app"
codesign --verify --strict "$app"

echo "Built $app (bundle id $bundle_id, signed with ${SIGN_IDENTITY:--})"
if [ ${#flags[@]} -eq 0 ]; then
  echo "Next: mkdir -p ~/Applications && cp -R \"$app\" ~/Applications/, grant it Full Disk Access (System Settings > Privacy & Security),"
  echo "then run: open -W ~/Applications/HomeKitSnapshot.app   (or: homed_extract.py --snapshot)"
  echo "Ad-hoc signing changes identity on every rebuild: redo the grant, or set SIGN_IDENTITY to a stable identity."
fi
