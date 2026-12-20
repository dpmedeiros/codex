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
    cp -- "$script_dir/build-conocidex.sh" "$scripts/"
    printf '{"fixtureSchema": true}\n' > "$checkout/codex-rs/core/config.schema.json"
    git init --quiet "$checkout"
    install -m 0755 -- /usr/bin/true "$fixture/stock executable"
}

make_tools() {
    local scripts="$checkout/scripts/conocidex"
    cat > "$fixture/bin/rustc" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
[[ "$*" = -vV && "$PWD" = "$FIXTURE_CHECKOUT/codex-rs" ]]
printf 'host: x86_64-unknown-linux-gnu\n'
STUB

    cat > "$fixture/bin/cargo" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
[[ "$PWD" = "$FIXTURE_CHECKOUT/codex-rs" ]]
[[ "$STABLE_GIT_COMMIT" = "$(git rev-parse HEAD)" ]]
[[ -f "$RUSTY_V8_ARCHIVE" && "${RUSTY_V8_ARCHIVE##*/}" = fixture.a.gz ]]
[[ -f "$RUSTY_V8_SRC_BINDING_PATH" && "${RUSTY_V8_SRC_BINDING_PATH##*/}" = fixture.rs ]]
if [[ "$*" = 'fetch --locked --target x86_64-unknown-linux-gnu' ]]; then
    printf 'fetch\n' >> "$FIXTURE/actions"
    exit 0
fi
[[ "$1" = build && " $* " = *' --locked '* ]]
printf 'build\n' >> "$FIXTURE/actions"
[[ ! -f "$FIXTURE/fail-build" ]] || exit 5
mkdir -p -- "$CARGO_TARGET_DIR/debug"
install -m 0755 -- /usr/bin/true "$CARGO_TARGET_DIR/debug/codex"
install -m 0755 -- /usr/bin/true "$CARGO_TARGET_DIR/debug/codex-code-mode-host"
cat > "$CARGO_TARGET_DIR/debug/codex-write-config-schema" <<'SCHEMA'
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
chmod +x -- "$CARGO_TARGET_DIR/debug/codex-write-config-schema"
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
    chmod +x -- "$fixture/bin/"* "$scripts/verify-conocidex.sh"
}

run_build() (
    cd -- "$fixture"
    env -i HOME="$fixture/home" PATH="$fixture/bin:$PATH" FIXTURE="$fixture" \
        FIXTURE_CHECKOUT="$checkout" FIXTURE_OUTPUT="$output" \
        CARGO_TARGET_DIR="$fixture/target" CONOCIDEX_CARGO_TARGET_DIR="$fixture/target" \
        CONOCIDEX_V8_CACHE_DIR="$fixture/v8" \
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

make_checkout
make_tools
git -C "$checkout" add --all
git -C "$checkout" -c user.name='Conocidex fixture' -c user.email='fixture@example.invalid' \
    commit --quiet -m 'Fixture checkout'
check_failed_build build $'fetch\nbuild'
check_failed_build schema $'fetch\nbuild\nschema'
check_failed_build verifier $'fetch\nbuild\nschema\nverify'
: > "$fixture/actions"
run_build > "$fixture/success.log"
test "$(<"$fixture/actions")" = $'fetch\nbuild\nschema\nverify'
test -x "$output/conocidex"
test -x "$output/codex-code-mode-host"
revision=$(git -C "$checkout" rev-parse HEAD)
test "$(<"$output/source-revision")" = "$revision"
grep -Fxq "Built and verified Conocidex $revision at $output." "$fixture/success.log"
printf 'PASS: a fresh checkout published only the verified executable bundle.\n'
