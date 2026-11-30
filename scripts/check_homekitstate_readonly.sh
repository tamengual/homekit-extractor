#!/bin/bash
# Fails if the HomeKitState app's sources reference any HomeKit API that
# changes a home: writes, notifications, action sets, setup, add/remove/
# update/assign calls, unblocking, enabling triggers, identify, or KVC
# writes. The app must stay read-only.
#
# Usage: scripts/check_homekitstate_readonly.sh [source-dir]
# Default source dir: app/HomeKitState/HomeKitState
set -euo pipefail

repo_root="$(cd "$(dirname "$0")/.." && pwd)"
src_dir="${1:-$repo_root/app/HomeKitState/HomeKitState}"

if [ ! -d "$src_dir" ]; then
    echo "check_homekitstate_readonly: no such directory: $src_dir" >&2
    exit 2
fi

files=()
while IFS= read -r -d '' f; do files+=("$f"); done < <(
    find "$src_dir" -type f \( -name '*.swift' -o -name '*.m' -o -name '*.mm' \
        -o -name '*.h' -o -name '*.c' \) -print0)

if [ "${#files[@]}" -eq 0 ]; then
    echo "check_homekitstate_readonly: no source files under $src_dir" >&2
    exit 2
fi

# Extended regex, matched case-sensitively anywhere in the file (comments too).
pattern='writeValue|enableNotification|updateAuthorizationData|executeActionSet'
pattern+='|(^|[^A-Za-z0-9_])execute[[:space:]]*\('
pattern+='|(^|[^A-Za-z0-9_])(add|remove|update|assign|unassign)[A-Z]'
pattern+='|(^|[^A-Za-z0-9_])identify|unblockAccessory|(^|[^A-Za-z0-9_])enable[[:space:]]*\('
pattern+='|setValue|startSearchingForNewAccessories|performAccessorySetup'
pattern+='|manageUsers|HMAccessorySetupManager|HMAccessoryBrowser'
pattern+='|HMCharacteristicWriteAction|HMEventTrigger|HMTimerTrigger|HMActionSet'

if grep -nE "$pattern" "${files[@]}"; then
    echo "check_homekitstate_readonly: FAIL, mutating HomeKit API referenced above" >&2
    exit 1
fi

echo "check_homekitstate_readonly: OK, ${#files[@]} files in $src_dir, no mutating HomeKit API"
