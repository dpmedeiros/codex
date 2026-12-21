#!/usr/bin/env bash
# Exercise the fresh-checkout entry point with isolated build and verifier fixtures.
set -euo pipefail
umask 077

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
fixture=$(mktemp -d)
trap 'rm -rf -- "$fixture"' EXIT
checkout="$fixture/fresh checkout"
output="$fixture/verified output"

make_checkout() {
    local scripts="$checkout/scripts/conocidex"
    mkdir -p -- "$scripts" "$fixture/bin" "$fixture/home" "$checkout/codex-rs/core"
    if [[ ! -x "$script_dir/build-conocidex.sh" ]]; then
        printf 'Missing fresh-checkout entry point %s/build-conocidex.sh\n' "$script_dir" >&2
        return 127
    fi
    cp -- "$script_dir/build-conocidex.sh" "$script_dir/upstream-version.py" "$scripts/"
    printf '{"fixtureSchema": true}\n' > "$checkout/codex-rs/core/config.schema.json"
    printf '[toolchain]\nchannel = "1.77.0"\n' > "$checkout/codex-rs/rust-toolchain.toml"
    printf '[workspace.package]\nversion = "0.0.0"\n' > "$checkout/codex-rs/Cargo.toml"
    git init --quiet "$checkout"
    install -m 0755 -- /usr/bin/true "$fixture/stock executable"
}

make_tools() {
    local scripts="$checkout/scripts/conocidex"
    cat > "$fixture/bin/rustc" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
selected=${RUSTUP_TOOLCHAIN:-workspace-default}
if [[ ${1:-} = +* ]]; then selected=${1#+}; shift; fi
[[ "$*" = -vV && "$PWD" = */source/codex-rs ]]
printf 'rustc %s\n' "$selected" >> "$FIXTURE/toolchains"
printf 'host: x86_64-unknown-linux-gnu\n'
STUB

    cat > "$fixture/bin/cargo" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
selected=${RUSTUP_TOOLCHAIN:-workspace-default}
if [[ ${1:-} = +* ]]; then selected=${1#+}; shift; fi
printf 'cargo %s\n' "$selected" >> "$FIXTURE/toolchains"
[[ "$PWD" = */source/codex-rs ]]
grep -Fxq 'version = "0.180.0-alpha.11"' Cargo.toml
[[ "$STABLE_GIT_COMMIT" = "$(git -C "$FIXTURE_CHECKOUT" rev-parse HEAD)" ]]
[[ -f "$RUSTY_V8_ARCHIVE" && "${RUSTY_V8_ARCHIVE##*/}" = fixture.a.gz ]]
[[ -f "$RUSTY_V8_SRC_BINDING_PATH" && "${RUSTY_V8_SRC_BINDING_PATH##*/}" = fixture.rs ]]
if [[ "$*" = 'update --workspace' ]]; then
    printf 'stamp\n' >> "$FIXTURE/actions"
    exit 0
fi
if [[ "$*" = 'fetch --locked --target x86_64-unknown-linux-gnu' ]]; then
    printf 'fetch\n' >> "$FIXTURE/actions"
    exit 0
fi
[[ "$1" = build && " $* " = *' --locked '* ]]
printf 'build\n' >> "$FIXTURE/actions"
[[ ! -f "$FIXTURE/fail-build" ]] || exit 5
artifacts="$CARGO_TARGET_DIR/debug"
if [[ -n "$FIXTURE_ALT_ARTIFACTS" ]]; then
    artifacts="$CARGO_TARGET_DIR/$CARGO_BUILD_TARGET/debug"
fi
mkdir -p -- "$artifacts"
version=0.180.0-alpha.11
[[ ! -f "$FIXTURE/fail-version" ]] || version=0.0.0
printf '#!/bin/sh\nprintf "codex-cli %%s\\n" "%s"\n' "$version" > "$artifacts/codex"
chmod +x "$artifacts/codex"
install -m 0755 -- /usr/bin/true "$artifacts/codex-code-mode-host"
cat > "$artifacts/codex-write-config-schema" <<'SCHEMA'
#!/usr/bin/env bash
set -euo pipefail
[[ "$1" = --out ]]
printf 'schema\n' >> "$FIXTURE/actions"
if [[ -f "$FIXTURE/fail-schema" ]]; then
    printf '{}\n' > "$2"
else
    cp -- "$FIXTURE_CHECKOUT/codex-rs/core/config.schema.json" "$2"
fi
SCHEMA
chmod +x -- "$artifacts/codex-write-config-schema"
python3 - "$artifacts" <<'CARGO_MESSAGES'
import json
from pathlib import Path
import sys

artifacts = Path(sys.argv[1])
for package, target in (
    ("codex-cli", "codex"),
    ("codex-code-mode-host", "codex-code-mode-host"),
    ("codex-config-schema", "codex-write-config-schema"),
):
    print(json.dumps({
        "reason": "compiler-artifact",
        "package_id": f"path+file:///fixture/{package}#0.0.0",
        "target": {"name": target, "kind": ["bin"]},
        "executable": str(artifacts / target),
    }))
print(json.dumps({"reason": "build-finished", "success": True}))
CARGO_MESSAGES
STUB

    cat > "$scripts/resolve-rusty-v8.py" <<'STUB'
import os
from pathlib import Path
import sys

checkout, target, cache = sys.argv[1:]
assert checkout == os.environ["FIXTURE_CHECKOUT"]
assert target == "x86_64-unknown-linux-gnu"
cache = Path(cache)
cache.mkdir(parents=True, exist_ok=True)
for name in ("fixture.a.gz", "fixture.rs"):
    artifact = cache / name
    artifact.write_bytes(b"fixture")
    print(artifact)
STUB

    cat > "$scripts/verify-conocidex.sh" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
[[ "$1" = "$FIXTURE_CHECKOUT" && "${2##*/}" = conocidex ]]
[[ "$3" = "$FIXTURE/stock executable" && -x "$3" ]]
[[ -x "$2" && -x "$(dirname -- "$2")/codex-code-mode-host" ]]
[[ ! -e "$FIXTURE_OUTPUT" && ! -L "$FIXTURE_OUTPUT" ]]
printf 'verify\n' >> "$FIXTURE/actions"
[[ ! -f "$FIXTURE/fail-verifier" ]]
STUB
    # Cargo fixtures are shell scripts rather than ELF executables.
    printf '#!/bin/sh\nexit 0\n' > "$fixture/bin/strip"
    chmod +x -- "$fixture/bin/"* "$scripts/verify-conocidex.sh"
}

run_build() (
    cd -- "$fixture"
    env -i HOME="$fixture/home" PATH="$fixture/bin:$PATH" FIXTURE="$fixture" \
        FIXTURE_CHECKOUT="$checkout" FIXTURE_OUTPUT="$output" \
        CARGO_TARGET_DIR="$fixture/target" CONOCIDEX_CARGO_TARGET_DIR="$fixture/target" \
        CONOCIDEX_V8_CACHE_DIR="$fixture/v8" \
        FIXTURE_ALT_ARTIFACTS="${FIXTURE_ALT_ARTIFACTS:-}" \
        RUSTUP_TOOLCHAIN="${FIXTURE_RUSTUP_TOOLCHAIN:-}" \
        CARGO_BUILD_TARGET=x86_64-unknown-linux-gnu \
        "$checkout/scripts/conocidex/build-conocidex.sh" "$output" "$fixture/stock executable"
)

check_failed_build() {
    local stage=$1 expected_actions=$2
    : > "$fixture/actions"
    touch -- "$fixture/fail-$stage"
    if run_build > "$fixture/$stage.log" 2>&1; then
        printf 'Build reported success after %s failed.\n' "$stage" >&2
        return 1
    fi
    if [[ -e "$output" || -L "$output" || "$(<"$fixture/actions")" != "$expected_actions" ]]; then
        cat -- "$fixture/$stage.log" >&2
        printf 'Unexpected output or stage sequence after %s failed.\n' "$stage" >&2
        return 1
    fi
    if grep -Fq 'Built and verified Conocidex ' "$fixture/$stage.log"; then
        printf 'Build claimed success after %s failed.\n' "$stage" >&2
        return 1
    fi
    rm -- "$fixture/fail-$stage"
    printf 'PASS: %s failure left the output unpublished.\n' "$stage"
}

check_selected_artifacts() {
    output="$fixture/target-specific output"
    install -m 0755 -- /usr/bin/false "$fixture/target/debug/codex" || return 1
    install -m 0755 -- /usr/bin/false "$fixture/target/debug/codex-code-mode-host" || return 1
    FIXTURE_ALT_ARTIFACTS=1 run_build > "$fixture/alternate.log" 2>&1 || {
        cat -- "$fixture/alternate.log" >&2
        return 1
    }
    if ! "$output/conocidex" || ! "$output/codex-code-mode-host"; then
        printf 'Bundle contains stale default-target executables instead of the files Cargo reported.\n' >&2
        return 1
    fi
    printf 'PASS: the bundle uses the artifact paths Cargo reported for this build.\n'
}

check_workspace_toolchain() {
    output="$fixture/pinned toolchain output"
    : > "$fixture/toolchains"
    FIXTURE_RUSTUP_TOOLCHAIN=non-workspace-override run_build > "$fixture/pin.log" 2>&1 || {
        cat -- "$fixture/pin.log" >&2
        return 1
    }
    if [[ $(<"$fixture/toolchains") != $'rustc 1.77.0\ncargo 1.77.0\ncargo 1.77.0\ncargo 1.77.0' ]]; then
        printf 'Build did not select the checkout-pinned toolchain for rustc, Cargo fetch, and Cargo build.\n' >&2
        cat -- "$fixture/toolchains" >&2
        return 1
    fi
    printf 'PASS: rustc and Cargo use the checkout pin despite the inherited override.\n'
}

make_checkout
make_tools
git -C "$checkout" add --all
git -C "$checkout" -c user.name='Conocidex fixture' -c user.email='fixture@example.invalid' \
    commit --quiet -m 'Fixture checkout'
git clone --quiet "$checkout" "$fixture/upstream"
upstream_git() {
    git -C "$fixture/upstream" -c user.name=Fixture -c user.email=fixture@example.invalid "$@"
}
printf '[workspace.package]\nversion = "0.180.0-alpha.11"\n' > "$fixture/upstream/codex-rs/Cargo.toml"
upstream_git commit --quiet -am 'Release 0.180.0-alpha.11'
upstream_git tag rust-v0.180.0-alpha.11
printf 'ahead of the fork\n' > "$fixture/upstream/later"
upstream_git add later
upstream_git commit --quiet -m 'Unreleased source changes'
printf '[workspace.package]\nversion = "0.180.0-alpha.12"\n' > "$fixture/upstream/codex-rs/Cargo.toml"
upstream_git commit --quiet -am 'Release 0.180.0-alpha.12'
upstream_git tag rust-v0.180.0-alpha.12
git config --file "$fixture/home/.gitconfig" "url.$fixture/upstream.insteadOf" https://github.com/openai/codex.git
check_failed_build build $'stamp\nfetch\nbuild'
check_failed_build schema $'stamp\nfetch\nbuild\nschema'
check_failed_build version $'stamp\nfetch\nbuild\nschema'
check_failed_build verifier $'stamp\nfetch\nbuild\nschema\nverify'
: > "$fixture/actions"
run_build > "$fixture/success.log"
test "$(<"$fixture/actions")" = $'stamp\nfetch\nbuild\nschema\nverify'
test -x "$output/conocidex"
test -x "$output/codex-code-mode-host"
test "$("$output/conocidex" --version)" = 'codex-cli 0.180.0-alpha.11'
grep -Fxq 'version = "0.0.0"' "$checkout/codex-rs/Cargo.toml"
revision=$(git -C "$checkout" rev-parse HEAD)
test "$(<"$output/source-revision")" = "$revision"
grep -Fxq "Built and verified Conocidex $revision at $output." "$fixture/success.log"
printf 'PASS: a fresh checkout published only the verified executable bundle.\n'
failed=0
check_selected_artifacts || failed=1
check_workspace_toolchain || failed=1
exit "$failed"
