#!/usr/bin/env bash
# Exercise the verifier command without a Codex build, real plugins or a network connection.
set -euo pipefail
umask 077

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
fixture=$(mktemp -d)
trap 'rm -rf -- "$fixture"' EXIT
checkout="$fixture/staged checkout"
runtime_tests="$checkout/docs/downstream-hook-tests"
candidate="$fixture/candidate executable"
stock="$fixture/stock executable"
market=agent-plugin-marketplace
real_python=$(command -v python3)

prepare_fixtures() {
    mkdir -p -- "$runtime_tests" "$fixture/acceptance" "$fixture/bin"
    cat > "$candidate" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
case "$1" in
    --version) printf '%s fixture version\n' "${0##*/}" ;;
    --help) printf '  exec   Run a command\n  app-server   Start the server\n' ;;
    *) exit 2 ;;
esac
STUB
    cp -- "$candidate" "$stock"
    chmod +x -- "$candidate" "$stock"

    cat > "$fixture/bin/python3" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
case "$1" in
    */test_bash_outcomes.py)
        printf 'outcomes\t%s\t%s\n' "$2" "$4" >> "$TEST_FIXTURE/ordinary"
        ;;
    */ordinary_runtime_test.py|*/code_mode_host_test.py)
        printf '%s\t%s\t%s\n' "${1##*/}" "$CODEX_TEST_BINARY" "$PYTHONPATH" >> "$TEST_FIXTURE/ordinary"
        ;;
    -m)
        [[ "$2" = unittest ]]
        printf 'unittest\t%s\t%s\n' "$CODEX_TEST_BINARY" "$PWD" >> "$TEST_FIXTURE/ordinary"
        ;;
    */candidate_*_test.py)
        printf '%s\t%s\n' "${1##*/}" "$CODEX_TEST_BIN" >> "$TEST_FIXTURE/ordinary"
        ;;
    *)
        exec "$TEST_REAL_PYTHON" "$@"
        ;;
esac
STUB
    chmod +x -- "$fixture/bin/python3"

    cat > "$runtime_tests/runtime_fixture.py" <<'PYTHON'
class HooksStaged(Exception):
    pass


class App:
    def __init__(self, *args):
        raise HooksStaged


call = start_thread = stream = text_input = None
PYTHON

    cat > "$fixture/acceptance/installed_hooks_smoke.py" <<'PYTHON'
import os
from pathlib import Path
import runpy
import shutil
import sys
from unittest.mock import MagicMock, patch

from runtime_fixture import HooksStaged


copytree = shutil.copytree


def record_package(source, destination, *args, **kwargs):
    if (Path(source) / "plugin.json").is_file():
        with (Path(os.environ["TEST_FIXTURE"]) / "smoke").open("a") as trace:
            trace.write(f"{sys.argv[1]}\t{Path(source).resolve()}\n")
    return copytree(source, destination, *args, **kwargs)


# Let the real smoke fixture select and stage its packages. Stop before it starts Codex.
with patch("http.server.ThreadingHTTPServer", return_value=MagicMock()), patch(
    "shutil.copytree", side_effect=record_package
):
    try:
        runpy.run_path(os.environ["TEST_REAL_SMOKE"], run_name="__main__")
    except HooksStaged:
        pass
    else:
        raise AssertionError("The installed smoke never reached its runtime")
PYTHON

    cat > "$fixture/runner.py" <<'PYTHON'
import os
from pathlib import Path
import sys

assert sys.orig_argv[1:] == ["-B", *sys.argv], sys.orig_argv
with (Path(os.environ["TEST_FIXTURE"]) / "eval").open("a") as trace:
    trace.write("\t".join(sys.argv) + "\n")
if os.environ.get("TEST_EVAL_FAIL"):
    sys.exit("Fixture suite failure")
PYTHON
}

make_cached_package() {
    local cache=$1 name=$2 version=$3
    local package="$cache/$market/$name/$version"
    mkdir -p -- "$package/hooks"
    printf '{"name":"%s","version":"%s","extensions":{"com.openai":{"hooks":"hooks/hooks.json"}}}\n' \
        "$name" "$version" > "$package/plugin.json"
    printf '{"hooks":{"SessionStart":[{"hooks":[{"command":"echo fixture"}]}]}}\n' > "$package/hooks/hooks.json"
}

make_runner() {
    mkdir -p -- "$1/evals/conocidex"
    cp -- "$fixture/runner.py" "$1/evals/conocidex/run.py"
}

run_verifier() (
    cd -- "$fixture"
    : > ordinary
    : > smoke
    : > eval
    env -u CONOCIDEX_PLUGIN_CACHE -u CONOCIDEX_INDEPENDENT_IMPLEMENTATION_PACKAGE -u TEST_EVAL_FAIL \
        PATH="$fixture/bin:$PATH" TEST_FIXTURE="$fixture" TEST_REAL_PYTHON="$real_python" \
        TEST_REAL_SMOKE="$script_dir/acceptance/installed_hooks_smoke.py" \
        CONOCIDEX_ACCEPTANCE_DIR="$fixture/acceptance" "$@" \
        "$script_dir/verify-conocidex.sh" "${checkout##*/}" "${candidate##*/}" "${stock##*/}" > gate.log 2>&1
)

expect_success() {
    run_verifier "$@" && grep -Fq "Executable regression gate passed for $candidate" "$fixture/gate.log"
}

expect_failure() {
    if run_verifier "$@"; then
        printf 'Verifier returned success despite an eval error.\n' >&2
        return 1
    fi
    ! grep -Fq 'Executable regression gate passed' "$fixture/gate.log"
}

expect_skipped_suite() {
    grep -Eiq 'skip.*(independent implementation|plugin.*eval|eval.*suite)' "$fixture/gate.log"
}

expect_runner() {
    diff -u -- <(printf '%s\t%s\t%s\n' "$1/evals/conocidex/run.py" "$candidate" "$runtime_tests") "$fixture/eval"
}

expect_smoke_packages() {
    local cache=$1 independent_version=$2
    local writing="$cache/$market/engineering-writing/0.5.16"
    local independent="$cache/$market/independent-implementation/$independent_version"
    diff -u -- <(
        printf '%s\t%s\n' "$stock" "$writing" "$stock" "$independent" \
            "$candidate" "$writing" "$candidate" "$independent" | sort
    ) <(sort -- "$fixture/smoke")
}

ordinary_without_plugin_configuration() {
    expect_success || return 1
    [[ ! -s "$fixture/eval" && ! -s "$fixture/smoke" ]] || return 1
    diff -u -- <(
        printf 'outcomes\t%s\tstock\n' "$stock"
        printf 'ordinary_runtime_test.py\t%s\t%s\n' "$stock" "$runtime_tests"
        printf 'outcomes\t%s\tcandidate\n' "$candidate"
        printf 'ordinary_runtime_test.py\t%s\t%s\n' "$candidate" "$runtime_tests"
        printf 'code_mode_host_test.py\t%s\t%s\n' "$candidate" "$runtime_tests"
        printf 'unittest\t%s\t%s\n' "$candidate" "$runtime_tests"
        printf '%s\t%s\n' "candidate_outcome_test.py" "$candidate" "candidate_dispatch_test.py" "$candidate" \
            "candidate_skill_test.py" "$candidate" "candidate_guide_test.py" "$candidate"
    ) "$fixture/ordinary" || return 1
    expect_skipped_suite
}

legacy_cache_smokes_both_binaries() {
    expect_success "CONOCIDEX_PLUGIN_CACHE=$legacy_cache" || return 1
    expect_smoke_packages "$legacy_cache" 0.2.44 || return 1
    [[ ! -s "$fixture/eval" ]] && expect_skipped_suite
}

explicit_package_runs_without_a_cache() {
    expect_success "CONOCIDEX_INDEPENDENT_IMPLEMENTATION_PACKAGE=$explicit_package" || return 1
    [[ ! -s "$fixture/smoke" ]] && expect_runner "$explicit_package"
}

current_cache_runs_latest_suite_and_smoke_without_archived_pin() {
    expect_success "CONOCIDEX_PLUGIN_CACHE=$current_cache" || return 1
    expect_runner "$current_plugin/0.3.10" && expect_smoke_packages "$current_cache" 0.3.10
}

explicit_package_overrides_the_cached_suite() {
    expect_success "CONOCIDEX_PLUGIN_CACHE=$current_cache" \
        "CONOCIDEX_INDEPENDENT_IMPLEMENTATION_PACKAGE=$explicit_package" || return 1
    expect_runner "$explicit_package" && expect_smoke_packages "$current_cache" 0.3.10
}

missing_explicit_runner_blocks_fallback() {
    expect_failure "CONOCIDEX_PLUGIN_CACHE=$current_cache" \
        "CONOCIDEX_INDEPENDENT_IMPLEMENTATION_PACKAGE=$fixture/missing entrypoint" || return 1
    [[ ! -s "$fixture/eval" ]] && grep -Fq 'evals/conocidex/run.py' "$fixture/gate.log"
}

relative_explicit_package_is_rejected() {
    expect_failure "CONOCIDEX_INDEPENDENT_IMPLEMENTATION_PACKAGE=${explicit_package##*/}" || return 1
    [[ ! -s "$fixture/eval" ]]
}

suite_failure_blocks_verification() {
    expect_failure "CONOCIDEX_INDEPENDENT_IMPLEMENTATION_PACKAGE=$explicit_package" TEST_EVAL_FAIL=1 || return 1
    expect_runner "$explicit_package" && grep -Fq 'Fixture suite failure' "$fixture/gate.log"
}

cached_suite_failure_blocks_verification() {
    expect_failure "CONOCIDEX_PLUGIN_CACHE=$current_cache" TEST_EVAL_FAIL=1 || return 1
    expect_runner "$current_plugin/0.3.10" && grep -Fq 'Fixture suite failure' "$fixture/gate.log"
}

run_case() {
    local test=$1
    if "$test"; then
        printf 'PASS %s\n' "$test"
    else
        printf 'FAIL %s\n' "$test" >&2
        cat -- "$fixture/gate.log" >&2
        failed=1
    fi
}

prepare_fixtures
legacy_cache="$fixture/legacy cache"
make_cached_package "$legacy_cache" engineering-writing 0.5.16
make_cached_package "$legacy_cache" independent-implementation 0.2.44

current_cache="$fixture/current cache"
current_plugin="$current_cache/$market/independent-implementation"
make_cached_package "$current_cache" engineering-writing 0.5.16
make_cached_package "$current_cache" independent-implementation 0.3.9
make_cached_package "$current_cache" independent-implementation 0.3.10
make_cached_package "$current_cache" independent-implementation 0.3.11
make_runner "$current_plugin/0.3.9"
make_runner "$current_plugin/0.3.10"

explicit_package="$fixture/staged package"
make_runner "$explicit_package"
mkdir -p -- "$fixture/missing entrypoint"

failed=0
run_case ordinary_without_plugin_configuration
run_case legacy_cache_smokes_both_binaries
run_case explicit_package_runs_without_a_cache
run_case current_cache_runs_latest_suite_and_smoke_without_archived_pin
run_case explicit_package_overrides_the_cached_suite
run_case missing_explicit_runner_blocks_fallback
run_case relative_explicit_package_is_rejected
run_case suite_failure_blocks_verification
run_case cached_suite_failure_blocks_verification
exit "$failed"
