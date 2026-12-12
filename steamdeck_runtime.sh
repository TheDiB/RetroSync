#!/bin/sh
# Experimental cooperative launcher. Use only a trusted private local fixture.
# Never create, truncate, replace or unlink the lock file here.
set -eu

blocked() {
    printf 'RetroSync runtime blocked: %s\n' "$*" >&2
    exit 125
}

case "$#" in
    4) fixture_config=false ;;
    5) [ "$5" = "--fixture-config" ] || blocked "Unexpected arguments"
       fixture_config=true ;;
    *) blocked "Unexpected arguments" ;;
esac
[ "$1" = "--lock-device" ] && [ "$3" = "--lock-inode" ] ||
    blocked "Unexpected arguments"
case "$2" in
    ''|*[!0123456789]*|0[0123456789]*) blocked "Invalid lock device" ;;
esac
case "$4" in
    ''|*[!0123456789]*|0*) blocked "Invalid lock inode" ;;
esac
expected_identity="$2:$4"
case "$0" in
    /*/steamdeck_runtime.sh) root=${0%/*} ;;
    *) blocked "Expected absolute launcher path" ;;
esac

[ "$(realpath -e -- "$root")" = "$root" ] ||
    blocked "Noncanonical fixture directory"
uid=$(id -u) || blocked "Cannot identify user"
[ -d "$root" ] && [ ! -L "$root" ] ||
    blocked "Invalid fixture directory"
[ "$(stat -c '%u:%a' -- "$root")" = "$uid:700" ] ||
    blocked "Expected private owned fixture directory"

case "$(pwd -P)" in
    */steamapps/common/RetroArch) ;;
    *) blocked "Unexpected working directory" ;;
esac
[ -f ./retroarch ] && [ -x ./retroarch ] ||
    blocked "RetroArch unavailable"
[ -x /usr/bin/flock ] || blocked "flock unavailable"

lock="$root/retrosync.lock"
[ -f "$lock" ] && [ ! -L "$lock" ] ||
    blocked "Invalid lock file"
[ "$(stat -c '%u:%a:%h' -- "$lock")" = "$uid:600:1" ] ||
    blocked "Unsafe lock metadata"
identity=$(stat -c '%d:%i' -- "$lock") ||
    blocked "Cannot identify lock"
[ "$identity" = "$expected_identity" ] ||
    blocked "Host lock identity mismatch"

# Read-only open: Linux flock supports exclusive locks on local files
# opened read-only. The trusted directory must not be mutated concurrently.
# Redirect a function call rather than the special builtin exec.
# On success exec replaces the shell, so emulator exit codes are untouched.
run_locked() {
    fd="/proc/self/fd/3"
    [ -f "$fd" ] || blocked "Invalid lock descriptor"
    [ "$(stat -L -c '%u:%a:%h' -- "$fd")" = "$uid:600:1" ] ||
        blocked "Unsafe descriptor metadata"
    [ "$(stat -L -c '%d:%i' -- "$fd")" = "$identity" ] ||
        blocked "Lock identity changed"
    if /usr/bin/flock -n -E 75 3; then
        :
    else
        rc=$?
        [ "$rc" -eq 75 ] && exit 75
        blocked "Cannot acquire lock"
    fi
    [ ! -L "$lock" ] &&
        [ "$(stat -c '%d:%i' -- "$lock")" = "$identity" ] ||
        blocked "Lock path changed after acquisition"
    current_dir=$(pwd) || blocked "Cannot identify working directory"
    export LD_LIBRARY_PATH="${LD_LIBRARY_PATH-}:$current_dir" ||
        blocked "Cannot configure library path"
    if [ "$fixture_config" = true ]; then
        for config in "$root/retroarch.base.cfg" "$root/retroarch.test.cfg"; do
            [ -f "$config" ] && [ ! -L "$config" ] &&
                [ -r "$config" ] || blocked "Invalid fixture configuration"
            [ "$(stat -c '%u:%a:%h' -- "$config")" = "$uid:600:1" ] ||
                blocked "Unsafe fixture configuration metadata"
        done
        exec ./retroarch --config "$root/retroarch.base.cfg" \
            --appendconfig "$root/retroarch.test.cfg"
    fi
    exec ./retroarch
    blocked "Cannot execute RetroArch"
}

run_locked 3< "$lock" || blocked "Cannot open lock"
