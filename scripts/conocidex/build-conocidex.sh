#!/usr/bin/env bash
# Build and verify a Linux bundle from a clean checkout.
set -Eeuo pipefail
umask 077

usage() {
    printf 'Usage: %s OUTPUT_DIR [STOCK_BINARY]\n' "${0##*/}" >&2
    exit 2
}

die() {
    printf 'Conocidex build: %s\n' "$*" >&2
    exit 1
}

require_clean_checkout() {
    local changes
    changes=$(git -C "$checkout" status --porcelain --untracked-files=normal)
    [[ -z "$changes" ]] || die "Commit or remove local changes in $checkout before building."
}

build_binaries() (
    cd -- "$checkout/codex-rs"
    local toolchain host_target v8_paths
    local -a v8_pair
    toolchain=$(python3 -c '
import sys
import tomllib

with open(sys.argv[1], "rb") as manifest:
    channel = tomllib.load(manifest).get("toolchain", {}).get("channel")
if not isinstance(channel, str) or not channel:
    sys.exit("The workspace rust-toolchain.toml must specify a toolchain channel.")
print(channel)
' rust-toolchain.toml)
    host_target=$(rustc "+$toolchain" -vV | sed -n 's/^host: //p')
    [[ -n "$host_target" ]] || die "Could not resolve the workspace toolchain's host target."
    v8_paths=$(python3 "$tooling/resolve-rusty-v8.py" "$checkout" "$host_target" "$v8_cache")
    mapfile -t v8_pair <<<"$v8_paths"
    [[ ${#v8_pair[@]} = 2 && -f ${v8_pair[0]} && -f ${v8_pair[1]} ]] \
        || die "Could not resolve the two verified Codex V8 artifacts."
    export RUSTY_V8_ARCHIVE=${v8_pair[0]} RUSTY_V8_SRC_BINDING_PATH=${v8_pair[1]}
    cargo "+$toolchain" fetch --locked --target "$host_target"
    cargo "+$toolchain" build --locked --jobs 2 --package codex-cli --bin codex \
        --package codex-code-mode-host --bin codex-code-mode-host \
        --package codex-config-schema --bin codex-write-config-schema \
        --message-format=json-render-diagnostics | report_artifact_paths
)

report_artifact_paths() {
    # Cargo reports the executable paths for this invocation, including a configured target triple.
    python3 -c '
import json
import sys
from pathlib import Path

required = ("codex", "codex-code-mode-host", "codex-write-config-schema")
executables = {}
for line in sys.stdin:
    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        print(line, file=sys.stderr, end="")
        continue
    if message.get("reason") != "compiler-artifact":
        continue
    target = message["target"]
    name = target["name"]
    path = message.get("executable")
    if name not in required or target["kind"] != ["bin"] or path is None:
        continue
    if not Path(path).is_absolute() or "\n" in path:
        sys.exit(f"Cargo reported an invalid executable path for {name}: {path!r}")
    if name in executables and executables[name] != path:
        sys.exit(f"Cargo reported multiple executables for {name}. Build one target at a time.")
    executables[name] = path

missing = [name for name in required if name not in executables]
if missing:
    sys.exit("Missing Cargo executables: " + ", ".join(missing))
for name in required:
    print(executables[name])
'
}

cleanup() {
    local result=$?
    trap - EXIT
    if (( result != 0 )); then
        printf 'Conocidex build stopped during %s.\n' "$stage" >&2
    fi
    if [[ -n "$staging" ]]; then
        rm -rf --one-file-system -- "$staging" || true
    fi
    exit "$result"
}

tooling=$(dirname -- "$(readlink -f -- "$0")")
checkout_path=$tooling
if [[ ${1:-} = --checkout ]]; then
    (( $# >= 3 )) || usage
    checkout_path=$2
    shift 2
fi
(( $# == 1 || $# == 2 )) || usage

stage=preflight
staging=''
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
checkout=$(git -C "$checkout_path" rev-parse --show-toplevel) || die "Choose a Conocidex Git checkout."
revision=$(git -C "$checkout" rev-parse --verify HEAD)
require_clean_checkout
[[ ! -e "$1" && ! -L "$1" ]] || die "Output already exists at $1."
output=$(realpath -m -- "$1")
case "$output" in
    "$checkout"|"$checkout"/*) die "Choose an output directory outside the source checkout." ;;
esac
stock=${2:-${CONOCIDEX_STOCK_BINARY:-}}
if [[ -n "$stock" ]]; then
    stock=$(realpath -e -- "$stock")
    [[ -f "$stock" && -x "$stock" ]] || die "Stock binary is not executable at $stock."
fi

cache=${XDG_CACHE_HOME:-"$HOME/.cache"}/conocidex
v8_cache=${CONOCIDEX_V8_CACHE_DIR:-"$cache/rusty-v8"}
export CARGO_TARGET_DIR=${CONOCIDEX_CARGO_TARGET_DIR:-"$cache/target"}
export CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0 STABLE_GIT_COMMIT="$revision"
[[ "$CARGO_TARGET_DIR" = /* && "$v8_cache" = /* ]] || die "Cargo and V8 cache paths must be absolute."
mkdir -p -- "$CARGO_TARGET_DIR" "$(dirname -- "$output")"
staging=$(mktemp -d -- "$(dirname -- "$output")/.conocidex-build.XXXXXXXX")

stage="build cache lock"
# Keep concurrent builds from replacing the artifacts while this run copies them.
exec 8>"$CARGO_TARGET_DIR/.conocidex-build.lock"
flock 8

stage="locked dependency fetch and compilation"
printf 'Building Conocidex revision %s.\n' "$revision"
build_binaries > "$staging/cargo-executables"
mapfile -t executables < "$staging/cargo-executables"

stage="configuration schema check and packaging"
"${executables[2]}" --out "$staging/config.schema.json"
cmp "$checkout/codex-rs/core/config.schema.json" "$staging/config.schema.json" \
    || die "The Conocidex config schema needs regeneration."

bundle="$staging/bundle"
mkdir -- "$bundle"
install -m 0755 -- "${executables[0]}" "$bundle/conocidex"
install -m 0755 -- "${executables[1]}" "$bundle/codex-code-mode-host"
if command -v strip >/dev/null; then
    strip --strip-unneeded -- "$bundle/conocidex" "$bundle/codex-code-mode-host"
fi
printf '%s\n' "$revision" > "$bundle/source-revision"
exec 8>&-

stage="executable regression gate"
verification=("$tooling/verify-conocidex.sh" "$checkout" "$bundle/conocidex")
if [[ -n "$stock" ]]; then verification+=("$stock"); fi
"${verification[@]}"
[[ "$(git -C "$checkout" rev-parse --verify HEAD)" = "$revision" ]] || die "Checkout revision changed during the build."
require_clean_checkout

stage="verified bundle output"
# GNU mv can report success when --no-clobber skips a destination created during the build.
mv -Tn -- "$bundle" "$output"
[[ ! -e "$bundle" ]] || die "Output already exists at $output."
printf 'Built and verified Conocidex %s at %s.\n' "$revision" "$output"
