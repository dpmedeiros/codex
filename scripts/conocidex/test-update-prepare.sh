#!/usr/bin/env bash
# Exercise the updater's Git transaction with local bare repositories and stubbed build tools.
set -euo pipefail
umask 077

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
fixture=$(mktemp -d)
trap 'rm -rf -- "$fixture"' EXIT
branches=(
    downstream/01-execution-outcomes
    downstream/02-human-approval
    downstream/03-agent-dispatch
    downstream/04-skill-lifecycle
    downstream/05-guide-delivery
    downstream/06-plugin-agent-roles
)

author_git() {
    git -C "$fixture/author" "$@"
}

commit() {
    author_git add --all
    author_git commit --quiet -m "$1"
}

make_repositories() {
    git init --quiet --bare --initial-branch=main "$fixture/origin.git"
    git init --quiet --bare --initial-branch=main "$fixture/upstream.git"
    git init --quiet --initial-branch=main "$fixture/author"
    author_git config user.name "Conocidex test fixture"
    author_git config user.email "fixture@example.invalid"
    author_git config rerere.enabled true
    author_git config rerere.autoupdate true
    mkdir -p -- "$fixture/author/codex-rs/core"
    printf '{"fixtureSchema": true}\n' > "$fixture/author/codex-rs/core/config.schema.json"
    printf '[toolchain]\nchannel = "1.77.0"\n' > "$fixture/author/codex-rs/rust-toolchain.toml"
    printf '[workspace.package]\nversion = "0.0.0"\n' > "$fixture/author/codex-rs/Cargo.toml"
    printf 'base\n' > "$fixture/author/shared.txt"
    commit "Fixture main"
    local old_main index branch
    old_main=$(author_git rev-parse HEAD)
    author_git branch unrelated "$old_main"
    for index in "${!branches[@]}"; do
        branch=${branches[$index]}
        author_git switch --quiet --create "$branch" "$old_main"
        printf 'feature %s\n' "$((index + 1))" > "$fixture/author/feature-$((index + 1)).txt"
        case "$index" in
            0) printf 'first\n' > "$fixture/author/shared.txt" ;;
            1) printf 'second\n' > "$fixture/author/shared.txt" ;;
        esac
        commit "Feature $((index + 1))"
    done
    author_git switch --quiet --create conocidex "$old_main"
    for branch in "${branches[@]}"; do
        if ! author_git merge --no-ff --no-commit "$branch" > "$fixture/merge.log" 2>&1; then
            [[ "$branch" = "${branches[1]}" && $(author_git diff --name-only --diff-filter=U) = shared.txt ]]
            printf 'first\nsecond\n' > "$fixture/author/shared.txt"
            author_git add -- shared.txt
        fi
        author_git commit --quiet -m "Integrate $branch into Conocidex"
    done
    printf 'Conocidex local change\n' > "$fixture/author/branding.txt"
    commit "Keep a Conocidex-only change"
    author_git push --quiet --all "$fixture/origin.git"
    local branding_commit
    branding_commit=$(author_git rev-parse HEAD)

    author_git switch --quiet main
    printf 'upstream moved\n' > "$fixture/author/upstream.txt"
    printf 'upstream branding\n' > "$fixture/author/branding.txt"
    commit "A new upstream main"
    author_git push --quiet "$fixture/upstream.git" main
    author_git switch --quiet --detach HEAD
    printf '[workspace.package]\nversion = "0.180.0-alpha.11"\n' > "$fixture/author/codex-rs/Cargo.toml"
    commit "Release 0.180.0-alpha.11"
    author_git tag rust-v0.180.0-alpha.11
    author_git push --quiet "$fixture/upstream.git" rust-v0.180.0-alpha.11
    author_git switch --quiet --detach main
    if author_git cherry-pick "$branding_commit" > "$fixture/cherry-pick-training.log" 2>&1; then
        printf 'Expected a conflict while training the Conocidex-only change.\n' >&2
        return 1
    fi
    test "$(author_git diff --name-only --diff-filter=U)" = branding.txt
    printf 'upstream branding\nConocidex local change\n' > "$fixture/author/branding.txt"
    author_git add -- branding.txt
    GIT_EDITOR=true author_git cherry-pick --continue
    author_git switch --quiet main
    git clone --quiet "$fixture/origin.git" "$fixture/maintenance"
    git -C "$fixture/maintenance" remote set-url origin https://github.com/dpmedeiros/codex.git
    git -C "$fixture/maintenance" remote add upstream https://github.com/openai/codex.git
    cp -a -- "$fixture/author/.git/rr-cache" "$fixture/maintenance/.git/"
}

make_tools() {
    mkdir -- "$fixture/bin" "$fixture/home" "$fixture/scripts" "$fixture/install"
    cp -- "$script_dir/update-conocidex.sh" "$script_dir/build-conocidex.sh" "$script_dir/upstream-version.py" "$fixture/scripts/"
    printf 'keep prior executable\n' > "$fixture/install/conocidex"

    cat > "$fixture/bin/git" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
case " $* " in
    *' fetch '*)
        exec "$REAL_GIT" -c "url.$FIXTURE/origin.git.insteadOf=https://github.com/dpmedeiros/codex.git" \
            -c "url.$FIXTURE/upstream.git.insteadOf=https://github.com/openai/codex.git" "$@"
        ;;
    *' push '*)
        if [[ ! -f "$FIXTURE/allow-local-push" ]]; then
            touch "$FIXTURE/unexpected-push"
            exit 1
        fi
        printf '%s\n' "$@" > "$FIXTURE/push-arguments"
        if [[ -f "$FIXTURE/race-push" ]]; then
            main=$("$REAL_GIT" --git-dir="$FIXTURE/origin.git" rev-parse main)
            "$REAL_GIT" --git-dir="$FIXTURE/origin.git" update-ref refs/heads/downstream/01-execution-outcomes "$main"
        fi
        exec "$REAL_GIT" -c "url.$FIXTURE/origin.git.insteadOf=https://github.com/dpmedeiros/codex.git" "$@"
        ;;
    *) exec "$REAL_GIT" "$@" ;;
esac
STUB

    cat > "$fixture/bin/gh" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
refs=(unused downstream/01-execution-outcomes downstream/02-human-approval downstream/03-agent-dispatch
      downstream/04-skill-lifecycle downstream/05-guide-delivery
      [9]=downstream/06-plugin-agent-roles)
case "$2" in
    repos/dpmedeiros/codex)
        printf 'main\n'
        ;;
    repos/dpmedeiros/codex/pulls/[1-5]|repos/dpmedeiros/codex/pulls/9)
        index=${2##*/}
        branch=${refs[$index]}
        base=$("$REAL_GIT" --git-dir="$FIXTURE/origin.git" rev-parse refs/heads/main)
        head=$("$REAL_GIT" --git-dir="$FIXTURE/origin.git" rev-parse "refs/heads/$branch")
        printf 'open\tmain\t%s\tdpmedeiros/codex\t%s\t%s\n' "$base" "$branch" "$head"
        ;;
    *) exit 1 ;;
esac
STUB

    cat > "$fixture/bin/rustc" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
[[ "$*" = '+1.77.0 -vV' ]]
printf 'host: x86_64-unknown-linux-gnu\n'
STUB

    cat > "$fixture/bin/cargo" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
[[ "$1" = +1.77.0 ]]
shift
[[ "${RUSTY_V8_ARCHIVE##*/}" = libv8-fixture.a.gz && -f "$RUSTY_V8_ARCHIVE" ]]
[[ "${RUSTY_V8_SRC_BINDING_PATH##*/}" = fixture-bindings.rs && -f "$RUSTY_V8_SRC_BINDING_PATH" ]]
grep -Fxq 'version = "0.180.0-alpha.11"' Cargo.toml
if [[ "$*" = 'update --workspace' || "$*" = 'fetch --locked --target x86_64-unknown-linux-gnu' ]]; then
    exit 0
fi
[[ "$1" = build ]]
touch "$FIXTURE/build-called"
mkdir -p -- "$CARGO_TARGET_DIR/debug"
printf '#!/bin/sh\nprintf "codex-cli 0.180.0-alpha.11\\n"\n' > "$CARGO_TARGET_DIR/debug/codex"
chmod 0755 "$CARGO_TARGET_DIR/debug/codex"
install -m 0755 /usr/bin/true "$CARGO_TARGET_DIR/debug/codex-code-mode-host"
cat > "$CARGO_TARGET_DIR/debug/codex-write-config-schema" <<'SCHEMA'
#!/usr/bin/env bash
set -euo pipefail
[[ "$1" = --out ]]
cp -- "$FIXTURE/author/codex-rs/core/config.schema.json" "$2"
SCHEMA
chmod +x -- "$CARGO_TARGET_DIR/debug/codex-write-config-schema"
python3 - "$CARGO_TARGET_DIR/debug" <<'CARGO_MESSAGES'
import json
from pathlib import Path
import sys

artifacts = Path(sys.argv[1])
for target in ("codex", "codex-code-mode-host", "codex-write-config-schema"):
    print(json.dumps({
        "reason": "compiler-artifact",
        "target": {"name": target, "kind": ["bin"]},
        "executable": str(artifacts / target),
    }))
print(json.dumps({"reason": "build-finished", "success": True}))
CARGO_MESSAGES
STUB

    cat > "$fixture/scripts/resolve-rusty-v8.py" <<'STUB'
import pathlib
import sys

checkout, target, cache = sys.argv[1:]
assert pathlib.Path(checkout).is_dir()
assert target == "x86_64-unknown-linux-gnu"
cache_dir = pathlib.Path(cache)
cache_dir.mkdir(parents=True, exist_ok=True)
for name in ("libv8-fixture.a.gz", "fixture-bindings.rs"):
    asset = cache_dir / name
    asset.write_text("stand-in V8 build input")
    print(asset)
STUB

    cat > "$fixture/scripts/verify-conocidex.sh" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
checkout=$1
test -x "$2"
test -x "$(dirname "$2")/codex-code-mode-host"
test "$(cat "$checkout/upstream.txt")" = "upstream moved"
test "$(cat "$checkout/shared.txt")" = "$(printf 'first\nsecond')"
test "$(cat "$checkout/branding.txt")" = "$(printf 'upstream branding\nConocidex local change')"
test "$(git -C "$checkout" rev-list --first-parent --merges --count origin/main..HEAD)" = 6
for number in 1 2 3 4 5 6; do
    test "$(cat "$checkout/feature-$number.txt")" = "feature $number"
done
git -C "$checkout" rev-parse HEAD > "$FIXTURE/verification-called"
[[ ! -f "$FIXTURE/fail-verifier" ]]
STUB
    # Cargo fixtures are shell scripts rather than ELF executables.
    printf '#!/bin/sh\nexit 0\n' > "$fixture/bin/strip"
    chmod +x -- "$fixture/bin/"* "$fixture/scripts/verify-conocidex.sh"
}

run_updater() {
    env -i HOME="$fixture/home" PATH="$fixture/bin:$PATH" REAL_GIT="$(command -v git)" FIXTURE="$fixture" \
        CONOCIDEX_STATE_DIR="$fixture/state" CONOCIDEX_REPOSITORY="$fixture/maintenance" \
        CONOCIDEX_BIN_DIR="$fixture/install" CONOCIDEX_NOTIFY=1 INVOCATION_ID="$notify_invocation" \
        bash "$fixture/scripts/update-conocidex.sh" "$@"
}

notification_checkpoint() {
    local expected_stage=$1 expected_revision=$2 report run_log
    report="$fixture/state/notifications/$notify_invocation"
    test -f "$report"
    grep -Fxq "stage=$expected_stage" "$report"
    grep -Fxq "revision=$expected_revision" "$report"
    run_log=$(sed -n 's/^log=//p' "$report")
    [[ "$run_log" = "$fixture/state/logs/"*.log && -f "$run_log" ]]
}

snapshot_fork() {
    git --git-dir="$fixture/origin.git" for-each-ref --format='%(refname) %(objectname)' refs/heads
}

make_repositories
make_tools
initial_refs=$(snapshot_fork)
printf -v notify_invocation '%032x' 1
if ! run_updater --prepare-only > "$fixture/prepared.log" 2>&1; then
    cat -- "$fixture/prepared.log" >&2
    exit 1
fi
test -f "$fixture/build-called"
test -f "$fixture/verification-called"
grep -Fxq "Prepared $(cat "$fixture/verification-called"). Build and regression checks passed." "$fixture/prepared.log"
test "$(snapshot_fork)" = "$initial_refs"
test ! -e "$fixture/unexpected-push"
test "$(cat "$fixture/install/conocidex")" = "keep prior executable"
test ! -e "$fixture/state/notifications/$notify_invocation"
printf 'PASS: prepare rebased all six branches, reused the recorded conflict resolution and preserved Conocidex commits.\n'

# A failing build gate must leave the active installation and GitHub refs alone.
printf -v notify_invocation '%032x' 2
touch "$fixture/fail-verifier"
if run_updater > "$fixture/verifier-failure.log" 2>&1; then
    printf 'Unexpected publication after the verifier failed.\n' >&2
    exit 1
fi
test "$(snapshot_fork)" = "$initial_refs"
test ! -e "$fixture/unexpected-push"
test "$(cat "$fixture/install/conocidex")" = "keep prior executable"
if grep -Eq '^Built and verified Conocidex |^Prepared |^Installed ' "$fixture/verifier-failure.log"; then
    printf 'Build or updater claimed success after verification failed.\n' >&2
    exit 1
fi
grep -Fq 'Conocidex build stopped during executable regression gate.' "$fixture/verifier-failure.log"
notification_checkpoint build-preflight "$(cat "$fixture/verification-called")"
test "$(cat "$fixture/state/notifications/$notify_invocation.stage")" = regression
rm -- "$fixture/fail-verifier"
printf 'PASS: verifier failure prevented publication and installation.\n'

# Prepare the same managed active link shape as an existing installation.
origin_git() {
    git --git-dir="$fixture/origin.git" "$@"
}
old_integration=$(origin_git rev-parse conocidex)
old_bundle="$fixture/state/releases/$old_integration-20261220T000000Z-1"
mkdir -- "$old_bundle"
install -m 0755 /usr/bin/true "$old_bundle/conocidex"
install -m 0755 /usr/bin/true "$old_bundle/codex-code-mode-host"
printf '%s\n' "$old_integration" > "$old_bundle/source-revision"
rm -- "$fixture/install/conocidex"
ln -s -- "$old_bundle/conocidex" "$fixture/install/conocidex"

# Simulate a concurrent writer changing only one leased branch just before the real local atomic push.
first_ref="refs/heads/${branches[0]}"
expected_first=$(origin_git rev-parse "$first_ref")
old_main=$(origin_git rev-parse main)
touch "$fixture/allow-local-push" "$fixture/race-push"
printf -v notify_invocation '%032x' 3
if run_updater > "$fixture/race.log" 2>&1; then
    printf 'Unexpected publication after a branch lease changed.\n' >&2
    exit 1
fi
grep -Fq 'stale info' "$fixture/race.log"
notification_checkpoint publish "$(cat "$fixture/verification-called")"
test "$(readlink -- "$fixture/install/conocidex")" = "$old_bundle/conocidex"
test ! -e "$fixture/install/conocidex.previous"
test "$(snapshot_fork)" = "${initial_refs/"$first_ref $expected_first"/"$first_ref $old_main"}"
origin_git update-ref "$first_ref" "$expected_first" "$old_main"
rm -- "$fixture/race-push"
printf 'PASS: one stale lease rejected the entire push and preserved the active installation.\n'

printf -v notify_invocation '%032x' 4
run_updater > "$fixture/publication.log" 2>&1
grep -Fxq -- '--atomic' "$fixture/push-arguments"
grep -Fxq -- "--force-with-lease=refs/heads/main:$old_main" "$fixture/push-arguments"
grep -Fxq -- "--force-with-lease=refs/heads/conocidex:$old_integration" "$fixture/push-arguments"
grep -Fxq -- "--force-with-lease=$first_ref:$expected_first" "$fixture/push-arguments"
test "$(grep -c '^--force-with-lease=' "$fixture/push-arguments")" = 8
test "$(origin_git rev-parse unrelated)" = "$old_main"
new_main=$(git --git-dir="$fixture/upstream.git" rev-parse main)
test "$(origin_git rev-parse main)" = "$new_main"
test "$(origin_git rev-parse conocidex)" != "$old_integration"
for branch in "${branches[@]}"; do
    test "$(origin_git merge-base main "$branch")" = "$new_main"
    origin_git merge-base --is-ancestor "$branch" conocidex
done
active=$(readlink -- "$fixture/install/conocidex")
test -x "$active"
test -x "$(dirname -- "$active")/codex-code-mode-host"
test "$(cat "$(dirname -- "$active")/source-revision")" = "$(origin_git rev-parse conocidex)"
grep -Fxq "Installed $fixture/install/conocidex from $(origin_git rev-parse conocidex)." "$fixture/publication.log"
notification_checkpoint complete "$(origin_git rev-parse conocidex)"
test "$(readlink -- "$fixture/install/conocidex.previous")" = "$old_bundle/conocidex"
published_refs=$(snapshot_fork)
printf 'PASS: atomic publication changed only the eight leased refs, installed the tested bundle and preserved rollback.\n'

rm -- "$fixture/build-called" "$fixture/verification-called" "$fixture/push-arguments"
printf 'new upstream conflict\n' > "$fixture/author/shared.txt"
commit "Conflicting upstream main"
author_git push --quiet "$fixture/upstream.git" main
printf -v notify_invocation '%032x' 5
if run_updater > "$fixture/conflict.log" 2>&1; then
    printf 'Unexpected success on a new upstream conflict.\n' >&2
    exit 1
fi
grep -Fq 'Rebase stopped on downstream/01-execution-outcomes' "$fixture/conflict.log"
notification_checkpoint rebase "$(origin_git rev-parse conocidex)"
test "$(readlink -- "$fixture/install/conocidex")" = "$active"
test "$(snapshot_fork)" = "$published_refs"
test ! -e "$fixture/build-called"
test ! -e "$fixture/push-arguments"
test ! -e "$fixture/unexpected-push"
printf 'PASS: a new Git conflict stopped before build, publication or installation.\n'
