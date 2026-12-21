# Build and update Conocidex on Linux

Build a verified bundle from a fresh checkout when you want to try or reproduce a revision locally. The scheduled updater uses the same build script, then publishes the tested branch tips and installs the bundle on this workstation.

## Build from a fresh checkout

The build works on Linux x86-64 with Git, Bash, GNU utilities, `flock` from util-linux, Python 3.11 or newer, curl, and the Rustup-provided Cargo and Rust compiler. Rustup uses the toolchain pinned in [`codex-rs/rust-toolchain.toml`](../../codex-rs/rust-toolchain.toml). Install your distribution's compiler and development packages. Debian and Ubuntu builds use packages such as `build-essential`, `pkg-config`, `libcap-dev`, `libasound2-dev`, `libssl-dev`, `cmake`, and `bubblewrap`. The sandbox regression fixtures need a Linux host that can run Bubblewrap. [Upstream Linux CI dependencies](../../.github/actions/test-cargo-v8/action.yml)

```bash
git clone --branch conocidex https://github.com/dpmedeiros/codex.git
cd codex
scripts/conocidex/build-conocidex.sh ../conocidex-build
../conocidex-build/conocidex --version
cat ../conocidex-build/source-revision
```

The checkout must be clean. Choose a new output directory outside that checkout. The build fetches official Codex release tags and selects the release closest to the checkout's first-parent history. It recognizes both a tag on a source commit and a separate release commit that only sets Cargo's version. This keeps a newer release on another source revision from changing the reported version. If a shallow checkout has no matching tag in its history, fetch more history and retry.

The build sets Cargo's workspace version in a temporary source copy and verifies that `conocidex --version` reports the chosen release. `source-revision` records the exact Conocidex commit. The build downloads locked Cargo dependencies and verifies the V8 assets against checksums pinned in the source. It uses the development profile with debug information disabled and strips the binaries when `strip` is available. A successful build prints `Built and verified Conocidex <revision> at <path>.` and exits with status 0. The output contains `conocidex`, its sibling `codex-code-mode-host`, and `source-revision`. Build and verification failures exit nonzero without publishing a new bundle. This command builds locally without pushing or changing the installed executable.

The core regressions use synthetic local model responses. To include stock-runtime comparison, pass the absolute path to a stock Codex executable as the second argument. Set `CONOCIDEX_PLUGIN_CACHE` to include the installed-plugin smoke test against the pinned versions of Independent Implementation and Engineering Writing in that cache. The scheduled updater includes that smoke test using the user's Codex plugin cache by default. Consult the [fixture source](acceptance/installed_hooks_smoke.py) for its exact version expectations.

The standalone build stores its Cargo target and V8 assets under `${XDG_CACHE_HOME:-$HOME/.cache}/conocidex`. Set `CONOCIDEX_CARGO_TARGET_DIR` or `CONOCIDEX_V8_CACHE_DIR` to reuse different caches. Supply absolute paths.

## Check a scheduled run

The timer runs Tuesdays and Fridays at 8 a.m. Pacific, with catch-up enabled for runs the user manager missed. Each completed service run sends a desktop notification with its revision and an **Open build log** link. A failure includes the stage and a recovery step. If the updater stops before selecting a candidate, the notice identifies the starting published revision when available. Early failures without a dated build log link to the journal captured for that invocation.

If no desktop notification service is available, the notice stays queued until the next graphical login. To retry delivery after the desktop starts, run `systemctl --user start conocidex-notifications.service`. The updater writes dated logs under `~/.local/state/conocidex/logs/`. Check the user journal if the desktop notice is missing.

```bash
systemctl --user list-timers conocidex-update.timer --all
systemctl --user show conocidex-update.service \
  -p ActiveState -p Result -p ExecMainStatus -p ExecMainExitTimestamp
journalctl --user -u conocidex-update.service -n 100 --no-pager
```

- A successful update records `Result=success` and `ExecMainStatus=0`, followed in the log by `Installed … from <revision>.` Check the exit timestamp to make sure it is the run you meant to inspect. The service is ordinarily inactive between runs. The timer remains active.
- A failed update records a failed result and gives the command or stage in the journal. The log also indicates whether the updater received confirmation of the GitHub push. For early failures such as systemd startup errors or a busy updater lock, start with the journal.
- Check the installed release by resolving the active symlink and reading `source-revision` in the same bundle directory.

```bash
installed=$(readlink -f "$HOME/.local/bin/conocidex")
cat "$(dirname "$installed")/source-revision"
"$installed" --version
```

Run the full job now with `systemctl --user start conocidex-update.service`. To reproduce integration and verification without publishing or installing, run the deployed updater with `--prepare-only` and the service environment.

```bash
(
  set -a
  if [ -f "$HOME/.config/conocidex/maintenance.env" ]; then
    . "$HOME/.config/conocidex/maintenance.env"
  fi
  "$HOME/.local/libexec/conocidex/update-conocidex.sh" --prepare-only
)
```

A successful prepare-only run prints `Prepared <revision>. Build and regression checks passed.` and removes its scratch bundle. Use the fresh-checkout build command when you want to keep a bundle.

## Recover a failed update

| Where it stopped | What to do |
| --- | --- |
| Lock, authentication, fetch or branch validation | Check whether the service is already running. Check GitHub access with `gh auth status`. Compare the logged fork and upstream revisions with the remote tips. Check that the six feature PRs still target fork `main` from their expected branches. If fork `main` diverged, reconcile its history before retrying. |
| Rebase, integration merge or replay conflict | Use the recorded operation and commit IDs to reproduce the conflict in a separate worktree attached to the maintenance repository. Review and record the resolution there. The updater cleans its own scratch worktree on failure. |
| Dependencies, compilation or schema | Check available cache disk space, the pinned Rustup toolchain and native libraries. Retry a transient download error. Investigate a V8 pin or checksum mismatch against the checkout's published asset references. If the schema changed intentionally, regenerate and commit it with `cd codex-rs && cargo run --locked -p codex-config-schema --bin codex-write-config-schema`. |
| Executable regression | Read the first failing fixture in the log. Fix the responsible feature or integration commit, then reproduce with the same revision in a clean checkout. The regression gate runs before publishing or installing. |
| Rejected or interrupted push | A stale lease causes Git to reject the atomic update. Inspect the changed branch and rerun against the new snapshot once it matches the expected PR history. If the connection dropped during the push, inspect the remote tips before retrying. |
| Installation after a confirmed push | Compare the active bundle's `source-revision` with the published `conocidex` tip. Fix permissions, free disk space or resolve a conflicting executable path. A new run can install from the published revision. Keep an unmanaged executable under its own name. |

### Record a Git conflict resolution

Keep scheduled runs paused while training a new resolution. Use the same maintenance repository so Git can reuse the resolved conflict from its `rerere` cache. Read the logged IDs first. For a rebase, set `OLD_TIP`, `OLD_BASE` and `UPSTREAM` from the `Rebasing` line.

```bash
repo=${CONOCIDEX_REPOSITORY:-"${CONOCIDEX_STATE_DIR:-$HOME/.local/state/conocidex}/repo"}
recovery=$(mktemp -d)
git -C "$repo" worktree add --detach "$recovery" "$OLD_TIP"
git -C "$recovery" -c rerere.enabled=true rebase \
  --no-update-refs --no-rebase-merges --onto "$UPSTREAM" "$OLD_BASE"
git -C "$recovery" status --short
git -C "$recovery" diff --name-only --diff-filter=U
```

For a merge conflict, start the detached worktree at the destination commit printed on the `Integrating` line and run `git -C "$recovery" -c rerere.enabled=true merge --no-ff --no-commit "$PR_TIP"` with the recorded PR tip. For a Conocidex-only commit, start at the destination commit printed on the `Replaying` line and run `git -C "$recovery" -c rerere.enabled=true cherry-pick --empty=drop "$REVISION"`.

Review and edit the conflicted paths, stage those paths, and run `git -C "$recovery" -c rerere.enabled=true rerere` to record the resolution. Complete the operation in that worktree and remove the clean worktree with `git -C "$repo" worktree remove "$recovery"`. Run `--prepare-only` to verify that the updater can reproduce the resolution and pass the full build gate, then resume the timer. Leave GitHub publication to the updater's leased transaction.

### Use the previous verified executable

The second successful managed install creates `~/.local/bin/conocidex.previous`. Its target has the companion binary needed by that release. If an installed version causes trouble, pause the timer with `systemctl --user stop conocidex-update.timer` and wait for any running service to finish. You can run `~/.local/bin/conocidex.previous` directly. To roll back the main command, atomically point `conocidex` at that same bundle.

```bash
(
  set -e
  bin_dir=${CONOCIDEX_BIN_DIR:-"$HOME/.local/bin"}
  releases=$(realpath -e "${CONOCIDEX_STATE_DIR:-$HOME/.local/state/conocidex}/releases")
  managed_target() {
    local target directory name
    [[ -L "$1" ]] || return 1
    target=$(readlink -f "$1") || return 1
    [[ -x "$target" && "$target" = "$releases/"*/conocidex ]] || return 1
    directory=$(dirname "$target")
    name=${directory#"$releases/"}
    [[ "$name" =~ ^([0-9a-f]{40})-[0-9]{8}T[0-9]{6}Z-[0-9]+$ ]] || return 1
    [[ -f "$directory/source-revision" ]] || return 1
    [[ "$(<"$directory/source-revision")" = "${BASH_REMATCH[1]}" ]] || return 1
    printf '%s\n' "$target"
  }
  if ! managed_target "$bin_dir/conocidex" >/dev/null ||
     ! previous=$(managed_target "$bin_dir/conocidex.previous"); then
    printf 'Both links must point to managed Conocidex bundles.\n' >&2
    exit 1
  fi
  rollback=$(mktemp -d "$bin_dir/.conocidex-rollback.XXXXXXXX")
  trap 'rm -f -- "$rollback/conocidex"; rmdir -- "$rollback"' EXIT
  ln -sT -- "$previous" "$rollback/conocidex"
  mv -Tf -- "$rollback/conocidex" "$bin_dir/conocidex"
)
```

Confirm the active `source-revision` before using the executable again. Leave the timer paused until the fix is ready. Resume it with `systemctl --user start conocidex-update.timer`.

## Set up scheduled updates on another workstation

The updater expects a dedicated full clone of this fork and GitHub authentication with permission to push its branch updates. Keep your ordinary development checkout separate. Use Git 2.45 or newer for the updater's cherry-pick options and a user systemd manager for scheduling. Desktop delivery uses `notify-send` from libnotify and `gdbus` for the graphical-session retry.

```bash
state="$HOME/.local/state/conocidex"
tools="$HOME/.local/libexec/conocidex"
units="$HOME/.config/systemd/user"
mkdir -p "$state" "$tools" "$units"
git clone https://github.com/dpmedeiros/codex.git "$state/repo"
git -C "$state/repo" remote add upstream https://github.com/openai/codex.git
cp -a scripts/conocidex/. "$tools/"
install -m 0644 scripts/conocidex/conocidex-update.{service,timer} "$units/"
install -m 0644 scripts/conocidex/conocidex-notifications.service "$units/"
systemctl --user daemon-reload
systemctl --user enable --now conocidex-notifications.service
```

Set any overrides in `~/.config/conocidex/maintenance.env` before running the service. Use absolute paths for `CARGO_HOME`, `RUSTUP_HOME`, `CONOCIDEX_CARGO_TARGET_DIR`, `CONOCIDEX_V8_CACHE_DIR`, `CONOCIDEX_STOCK_BINARY`, and `CONOCIDEX_PLUGIN_CACHE`. The stock binary is optional. Install the pinned smoke-test plugins in the chosen cache before enabling the service. The dedicated clone has its own `rerere` cache. Copy previously reviewed conflict resolutions from a trusted maintenance checkout if available.

Run `--prepare-only` before enabling the timer with `systemctl --user enable --now conocidex-update.timer`. Repeat the copy command after updating the checked-out maintenance tools to deploy a reviewed change.

## Run maintenance regressions

```bash
scripts/conocidex/test-build-conocidex.sh
scripts/conocidex/test-update-prepare.sh
python3 scripts/conocidex/test-notify-conocidex.py
python3 scripts/conocidex/test-rusty-v8-resolver.py
```

The build and updater tests use disposable repositories and stand-in binaries. The updater tests exercise branch rebasing, conflict reuse, verification failure, a stale lease, atomic publication into a local remote, and installation with a previous-release link. The V8 resolver tests check asset integrity and cache reuse. Run the standalone build to exercise the full executable regression suite on real artifacts.
