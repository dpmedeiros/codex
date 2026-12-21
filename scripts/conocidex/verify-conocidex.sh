#!/usr/bin/env bash
# Exercise a staged Linux executable using disposable profiles and synthetic localhost responses.
set -euo pipefail
umask 077

usage() {
    printf 'Usage: %s CHECKOUT CANDIDATE_BINARY [STOCK_BINARY]\n' "${0##*/}" >&2
}

require_executable() {
    if [[ ! -x "$1" || ! -f "$1" ]]; then
        printf 'Missing executable: %s\n' "$1" >&2
        exit 1
    fi
}

cli_smoke() {
    local binary="$1"
    timeout 20s env -i HOME="$smoke_home" CODEX_HOME="$smoke_home/profile" PATH="$PATH" \
        LANG=C.UTF-8 "$binary" --version
    timeout 20s env -i HOME="$smoke_home" CODEX_HOME="$smoke_home/profile" PATH="$PATH" \
        LANG=C.UTF-8 "$binary" --help > "$smoke_home/help"
    grep -Eq '^[[:blank:]]+exec[[:blank:]]' "$smoke_home/help"
    grep -Eq '^[[:blank:]]+app-server[[:blank:]]' "$smoke_home/help"
}

runtime_parity() {
    PYTHONPATH="$runtime_tests" CODEX_TEST_BINARY="$1" \
        python3 "$acceptance/ordinary_runtime_test.py" -v
}

installed_hooks() {
    PYTHONPATH="$runtime_tests" python3 "$acceptance/installed_hooks_smoke.py" "$1" "$plugin_cache"
}

if (( $# < 2 || $# > 3 )); then
    usage
    exit 2
fi

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
checkout=$(realpath -e -- "$1")
candidate=$(realpath -e -- "$2")
require_executable "$candidate"
stock=
if [[ -n "${3:-}" ]]; then
    stock=$(realpath -e -- "$3")
    require_executable "$stock"
fi

runtime_tests="$checkout/docs/downstream-hook-tests"
outcomes="$checkout/codex-rs/core/tests/downstream/test_bash_outcomes.py"
acceptance="${CONOCIDEX_ACCEPTANCE_DIR:-$script_dir/acceptance}"
plugin_cache="${CONOCIDEX_PLUGIN_CACHE:-}"
unset PYTHONOPTIMIZE PYTHONPATH CODEX_DISPATCH_CONTROL
export PYTHONDONTWRITEBYTECODE=1

smoke_home=$(mktemp -d)
trap 'rm -rf -- "$smoke_home"' EXIT
mkdir -p -- "$smoke_home/profile"

if [[ -n "$stock" ]]; then
    printf '\nStock CLI, legacy Bash hooks and ordinary runtime\n'
    cli_smoke "$stock"
    python3 "$outcomes" "$stock" --expect stock
    runtime_parity "$stock"
    if [[ -n "$plugin_cache" ]]; then
        installed_hooks "$stock"
    fi
fi

printf '\nCandidate CLI, Bash execution outcomes and ordinary runtime\n'
cli_smoke "$candidate"
python3 "$outcomes" "$candidate" --expect candidate
runtime_parity "$candidate"
PYTHONPATH="$runtime_tests" CODEX_TEST_BINARY="$candidate" \
    python3 "$acceptance/code_mode_host_test.py" -v

printf '\nCandidate approval, dispatch, skill lifecycle and guide delivery\n'
(
    cd -- "$runtime_tests"
    CODEX_TEST_BINARY="$candidate" python3 -m unittest -v \
        test_native_approval_candidate.NativeApprovalCandidate.test_declined_second_bash_command_leaves_only_first_write \
        test_native_approval_protection \
        test_agent_dispatch_candidate \
        test_pre_skill_use test_post_skill_use \
        test_guide_evidence test_guide_evidence_trust test_prompt_effort
)

printf '\nIndependent candidate acceptance checks\n'
for test in candidate_outcome_test candidate_dispatch_test candidate_skill_test candidate_guide_test; do
    CODEX_TEST_BIN="$candidate" python3 "$acceptance/$test.py" -v
done

if [[ -n "$plugin_cache" ]]; then
    printf '\nInstalled Java guard and Engineering Writing reminder\n'
    installed_hooks "$candidate"
else
    printf '\nSkipped installed-plugin smoke. Set CONOCIDEX_PLUGIN_CACHE to check the installed plugin packages.\n'
fi
printf '\nExecutable regression gate passed for %s\n' "$candidate"
