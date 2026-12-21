#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

mode=publish
case "${1:-}" in
    "") ;;
    --prepare-only) mode=prepare ;;
    *) echo "Usage: $0 [--prepare-only]" >&2; exit 2 ;;
esac
(( $# <= 1 )) || exit 2

state=${CONOCIDEX_STATE_DIR:-"$HOME/.local/state/conocidex"}
repo=${CONOCIDEX_REPOSITORY:-"$state/repo"}
install_dir=${CONOCIDEX_BIN_DIR:-"$HOME/.local/bin"}
tooling=$(dirname "$(readlink -f -- "$0")")
releases="$state/releases"
origin_url=https://github.com/dpmedeiros/codex.git
upstream_url=https://github.com/openai/codex.git
branches=(
    [1]=downstream/01-execution-outcomes
    [2]=downstream/02-human-approval
    [3]=downstream/03-agent-dispatch
    [4]=downstream/04-skill-lifecycle
    [5]=downstream/05-guide-delivery
    [9]=downstream/06-plugin-agent-roles
)
active="$install_dir/conocidex"
previous="$install_dir/conocidex.previous"
notice=''
notice_revision=''
notice_revision_kind=''
log=''

die() { printf 'Conocidex updater: %s\n' "$*" >&2; exit 1; }
repo_git() { git -C "$repo" "$@"; }
checkout_git() {
    git -C "$checkout" -c user.name=dpmedeiros \
        -c user.email=1259130+dpmedeiros@users.noreply.github.com \
        -c rerere.enabled=true -c rerere.autoupdate=true "$@"
}

record_stage() {
    [[ -n "$notice" ]] || return 0
    local temporary=''
    if temporary=$(mktemp -- "$notice.XXXXXXXX") &&
       printf 'stage=%s\ndetail=%s\nrevision=%s\nrevision_kind=%s\nlog=%s\n' \
           "$1" "${2:-}" "$notice_revision" "$notice_revision_kind" "$log" > "$temporary" &&
       mv -T -- "$temporary" "$notice"; then
        return 0
    fi
    [[ -z "$temporary" ]] || rm -f -- "$temporary" || true
    printf 'Conocidex could not save the notification stage.\n' >&2
}

[[ "$state" = /* && "$repo" = /* && "$install_dir" = /* ]] \
    || die "State, repository and installation paths must be absolute."
mkdir -p -- "$state/tmp" "$state/logs"
if [[ "$mode" = publish && ${CONOCIDEX_NOTIFY:-} = 1 && ${INVOCATION_ID:-} =~ ^[0-9a-f]{32}$ ]] &&
   mkdir -p -- "$state/notifications"; then
    notice="$state/notifications/$INVOCATION_ID"
fi
record_stage preflight
exec 9>"$state/update.lock"
flock -n 9 || die "Another Conocidex update is running."
# Keep recent run logs and leave other state files alone.
find "$state/logs" -regextype posix-extended -maxdepth 1 -type f \
    -regex '.*/([0-9]{8}T[0-9]{6}Z-[0-9]+|notification-[0-9a-f]{32})\.log' -mtime +45 -delete
if [[ -n "$notice" ]]; then
    find "$state/notifications" -regextype posix-extended -maxdepth 1 -type f \
        -regex '.*/[0-9a-f]{32}(\.(stage|pending))?(\.[a-zA-Z0-9]{8})?' -mtime +45 -delete || true
fi
run=$(date -u +%Y%m%dT%H%M%SZ)-$$
log="$state/logs/$run.log"
exec > >(tee -a "$log") 2>&1
printf 'Mode %s. Log %s\n' "$mode" "$log"
record_stage preflight
scratch=$(mktemp -d -- "$state/tmp/run.XXXXXXXX")
checkout="$state/build-checkout"
checkout_created=0
published=0
bundle=''
bundle_installed=0
install_scratch=''

cleanup() {
    local result=$?
    trap - EXIT
    set +e
    if (( result != 0 )); then
        if (( checkout_created )); then
            checkout_git status --short
            checkout_git diff --name-only --diff-filter=U
        fi
        if (( published )); then
            printf 'GitHub accepted publication. Check the installed release before retrying.\n' >&2
        else
            printf 'Update stopped before an acknowledged GitHub publication. Check the remote if the push connection failed.\n' >&2
        fi
    fi
    if (( checkout_created )); then
        repo_git worktree remove --force "$checkout"
    fi
    if [[ -n "$install_scratch" ]]; then
        rm -f -- "$install_scratch/conocidex" "$install_scratch/conocidex.previous"
        rmdir -- "$install_scratch"
    fi
    if [[ -n "$bundle" ]] && (( ! bundle_installed )); then
        remove_bundle "$bundle"
    fi
    rm -rf --one-file-system -- "$scratch"
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -p -- "$scratch/tmp" "$releases"
export TMPDIR="$scratch/tmp"
export GIT_EDITOR=true GIT_SEQUENCE_EDITOR=true GIT_TERMINAL_PROMPT=0 GH_PROMPT_DISABLED=1

validate_bundle() {
    local dir=$1 rev
    local release_name=${dir#"$releases/"}
    [[ "$release_name" =~ ^([0-9a-f]{40})-[0-9]{8}T[0-9]{6}Z-[0-9]+$ ]] || return 1
    rev=${BASH_REMATCH[1]}
    [[ "$dir" = "$releases/$release_name" && -d "$dir" && ! -L "$dir" ]] || return 1
    [[ -f "$dir/source-revision" && ! -L "$dir/source-revision" ]] || return 1
    [[ $(<"$dir/source-revision") = "$rev" ]]
}
remove_bundle() {
    local dir=$1
    validate_bundle "$dir" || return 1
    rm -f -- "$dir/conocidex" "$dir/codex-code-mode-host" "$dir/source-revision"
    rmdir -- "$dir"
}
installed_bundle() {
    local link=$1 target
    if [[ ! -e "$link" && ! -L "$link" ]]; then
        return 0
    fi
    [[ -L "$link" ]] || die "Refusing to replace unmanaged $link."
    target=$(readlink -- "$link")
    [[ "$target" = */conocidex ]] || die "Unexpected release link at $link."
    validate_bundle "${target%/conocidex}" || die "Unrecognized release link at $link."
    [[ -x "$target" ]] || die "Release link points to a missing executable at $link."
    printf '%s\n' "${target%/conocidex}"
}

[[ $(repo_git remote get-url --all origin) = "$origin_url" ]] \
    && [[ $(repo_git remote get-url --all --push origin) = "$origin_url" ]] \
    && [[ $(repo_git remote get-url --all upstream) = "$upstream_url" ]] \
    || die "Unexpected maintenance repository or remote."
[[ $(repo_git rev-parse --is-shallow-repository) = false ]] \
    || die "The maintenance repository needs full Git history."
[[ $(gh api repos/dpmedeiros/codex --jq .default_branch) = main ]] \
    || die "The fork default branch changed."
origin_refs=(
    +refs/heads/main:refs/remotes/origin/main
    +refs/heads/conocidex:refs/remotes/origin/conocidex
)
for branch in "${branches[@]}"; do
    origin_refs+=("+refs/heads/$branch:refs/remotes/origin/$branch")
done
record_stage fetch origin
repo_git fetch --no-tags origin "${origin_refs[@]}"
old_integration=$(repo_git rev-parse refs/remotes/origin/conocidex)
notice_revision="$old_integration"
notice_revision_kind=published
record_stage fetch upstream/main
repo_git fetch --no-tags upstream '+refs/heads/main:refs/remotes/upstream/main'
record_stage git-validation
old_main=$(repo_git rev-parse refs/remotes/origin/main)
new_main=$(repo_git rev-parse refs/remotes/upstream/main)
printf 'Fork main %s. Upstream snapshot %s. Current Conocidex %s.\n' "$old_main" "$new_main" "$old_integration"
repo_git merge-base --is-ancestor "$old_main" "$new_main" \
    || die "Fork main diverged from upstream. Resolve it before a scheduled update."

declare -A old_heads new_heads merged_heads
for pr in "${!branches[@]}"; do
    branch=${branches[$pr]}
    old_heads[$branch]=$(repo_git rev-parse "refs/remotes/origin/$branch")
    record=$(gh api "repos/dpmedeiros/codex/pulls/$pr" \
        --jq '[.state, .base.ref, .base.sha, .head.repo.full_name, .head.ref, .head.sha] | @tsv')
    wanted=$(printf 'open\tmain\t%s\tdpmedeiros/codex\t%s\t%s' "$old_main" "$branch" "${old_heads[$branch]}")
    [[ "$record" = "$wanted" ]] || die "PR #$pr differs from the expected open fork branch snapshot."
done

# Read the previous first-parent integration sequence, including Conocidex-only commits.
integration_base=$(repo_git merge-base "$old_main" "$old_integration")
repo_git rev-list --first-parent "$old_integration" | awk -v base="$integration_base" '
    $0 == base {found=1}
    END {exit !found}
' || die "Could not identify the fork base on Conocidex's first parent."
history=$(repo_git rev-list --reverse --first-parent "$integration_base..$old_integration")
[[ -n "$history" ]] || die "Conocidex lacks its recorded integration merges."
mapfile -t revisions <<<"$history"
declare -A merge_branches
for revision in "${revisions[@]}"; do
    parent_line=$(repo_git show -s --format=%P "$revision")
    read -r -a parents <<<"$parent_line"
    if (( ${#parents[@]} == 1 )); then
        continue
    fi
    (( ${#parents[@]} == 2 )) || die "Unsupported parent count at $revision."
    subject=$(repo_git show -s --format=%s "$revision")
    branch=${subject#Integrate }
    branch=${branch% into Conocidex}
    [[ "$subject" = "Integrate $branch into Conocidex" ]] || die "Unrecognized integration merge $revision."
    known=0
    for expected in "${branches[@]}"; do
        if [[ "$branch" = "$expected" ]]; then known=1; fi
    done
    (( known )) || die "Unrecognized integration branch $branch."
    [[ -z ${merged_heads[$branch]+present} ]] || die "Duplicate recorded integration merge for $branch."
    merged_heads[$branch]=${parents[1]}
    merge_branches[$revision]=$branch
done
(( ${#merged_heads[@]} == ${#branches[@]} )) || die "The previous integration did not record every configured PR."

if [[ -e "$checkout" || -L "$checkout" ]]; then
    [[ -d "$checkout" && ! -L "$checkout" ]] \
        && repo_git worktree list --porcelain | awk -v wanted="worktree $checkout" '
            $0 == wanted {found=1}
            END {exit !found}
        ' || die "The maintenance checkout exists and is not managed by this repository."
    repo_git worktree remove --force "$checkout"
fi
repo_git worktree add --detach "$checkout" "$new_main"
checkout_created=1

rebase_feature() {
    local base=$1
    local last_stopped_on='' stopped_on
    local -a args=(--no-update-refs --no-rebase-merges --onto "$new_main" "$base")
    while ! checkout_git rebase "${args[@]}"; do
        local rebase_metadata
        rebase_metadata=$(checkout_git rev-parse --path-format=absolute --git-path rebase-merge)
        [[ -d "$rebase_metadata" && -z $(checkout_git ls-files -u) ]] \
            && ! checkout_git diff --cached --quiet \
            && checkout_git diff --quiet \
            && checkout_git diff --cached --check || return 1
        stopped_on=$(checkout_git rev-parse --verify REBASE_HEAD) || return 1
        [[ "$stopped_on" != "$last_stopped_on" ]] || return 1
        last_stopped_on=$stopped_on
        args=(--continue)
    done
}


replay_conocidex_commit() {
    local revision=$1 pending unmerged
    if checkout_git cherry-pick --empty=drop "$revision"; then
        return 0
    fi

    # Git can stop after rerere has staged every resolution for this replay.
    pending=$(checkout_git rev-parse --verify CHERRY_PICK_HEAD) || return 1
    unmerged=$(checkout_git ls-files --unmerged) || return 1
    [[ "$pending" = "$revision" && -z "$unmerged" ]] \
        && checkout_git diff --quiet \
        && checkout_git diff --cached --check || return 1
    if checkout_git diff --cached --quiet; then
        checkout_git cherry-pick --skip
    else
        checkout_git cherry-pick --continue
    fi
}

rebuild=0
if [[ "$integration_base" != "$new_main" ]]; then rebuild=1; fi
for branch in "${branches[@]}"; do
    record_stage rebase "$branch"
    old=${old_heads[$branch]}
    base=$(repo_git merge-base --all "$old_main" "$old")
    [[ "$base" =~ ^[0-9a-f]{40}$ ]] || die "Ambiguous fork base for $branch."
    [[ -z $(repo_git rev-list --merges "$base..$old") ]] \
        || die "$branch contains a merge commit. Resolve the branch history manually."
    checkout_git switch --detach "$old"
    if [[ "$base" != "$new_main" ]]; then
        printf 'Rebasing %s from %s (base %s) onto %s.\n' "$branch" "$old" "$base" "$new_main"
        rebase_feature "$base" || die "Rebase stopped on $branch. Review the recorded conflict before publication."
    fi
    new_heads[$branch]=$(checkout_git rev-parse HEAD)
    if [[ ${merged_heads[$branch]} != "${new_heads[$branch]}" ]]; then rebuild=1; fi
    checkout_git merge-base --is-ancestor "$new_main" HEAD || die "$branch is missing the new main."
    if checkout_git diff --quiet "$new_main" HEAD; then
        die "$branch has no remaining diff. Review upstream adoption before updating the open PR."
    fi
    checkout_git diff --check "$new_main"..HEAD
    printf '%s %s -> %s\n' "$branch" "$old" "${new_heads[$branch]}"
done

record_stage integration
if (( rebuild )); then
    checkout_git switch --detach "$new_main"
    for revision in "${revisions[@]}"; do
        if [[ -n ${merge_branches[$revision]+present} ]]; then
            branch=${merge_branches[$revision]}
            record_stage integration "$branch"
            printf 'Integrating %s at %s into %s.\n' "$branch" "${new_heads[$branch]}" "$(checkout_git rev-parse HEAD)"
            if ! checkout_git merge --no-ff --no-commit "${new_heads[$branch]}"; then
                [[ -z $(checkout_git ls-files -u) ]] || die "Integration conflict on $branch."
            fi
            checkout_git rev-parse --verify MERGE_HEAD >/dev/null \
                || die "Integration of $branch did not produce a merge."
            checkout_git diff --cached --check
            checkout_git commit -m "Integrate $branch into Conocidex"
        else
            record_stage integration "$revision"
            printf 'Replaying Conocidex commit %s onto %s.\n' "$revision" "$(checkout_git rev-parse HEAD)"
            replay_conocidex_commit "$revision" || die "Could not replay Conocidex-only commit $revision."
        fi
    done
else
    checkout_git switch --detach "$old_integration"
fi
candidate=$(checkout_git rev-parse HEAD)
notice_revision="$candidate"
notice_revision_kind=candidate
record_stage integration
checkout_git merge-base --is-ancestor "$new_main" "$candidate"
for branch in "${branches[@]}"; do
    checkout_git merge-base --is-ancestor "${new_heads[$branch]}" "$candidate" \
        || die "Candidate does not include $branch."
done
checkout_git diff --check "$new_main".."$candidate"

record_stage build-preflight
CONOCIDEX_BUILD_NOTIFICATION_STAGE_FILE="${notice:+$notice.stage}" \
    CONOCIDEX_CARGO_TARGET_DIR="${CONOCIDEX_CARGO_TARGET_DIR:-"$state/cargo-target"}" \
    CONOCIDEX_V8_CACHE_DIR="${CONOCIDEX_V8_CACHE_DIR:-"$state/rusty-v8"}" \
    CONOCIDEX_PLUGIN_CACHE="${CONOCIDEX_PLUGIN_CACHE:-"$HOME/.codex/plugins/cache"}" \
    "$tooling/build-conocidex.sh" --checkout "$checkout" "$scratch/bundle"
[[ "$(<"$scratch/bundle/source-revision")" = "$candidate" ]] || die "The build revision differs from the candidate."
if [[ "$mode" = prepare ]]; then
    printf 'Prepared %s. Build and regression checks passed.\n' "$candidate"
    exit 0
fi

record_stage install-preflight
mkdir -p -- "$install_dir"
active_bundle=$(installed_bundle "$active")
previous_bundle=$(installed_bundle "$previous")
install_scratch=$(mktemp -d -- "$install_dir/.conocidex-install.XXXXXXXX")
bundle="$releases/$candidate-$run"
mv -T -- "$scratch/bundle" "$bundle"
ln -s -- "$bundle/conocidex" "$install_scratch/conocidex"
if [[ -n "$active_bundle" ]]; then
    ln -s -- "$active_bundle/conocidex" "$install_scratch/conocidex.previous"
fi

leases=( "--force-with-lease=refs/heads/main:$old_main" "--force-with-lease=refs/heads/conocidex:$old_integration" )
refspecs=( "$new_main:refs/heads/main" "$candidate:refs/heads/conocidex" )
for branch in "${branches[@]}"; do
    leases+=("--force-with-lease=refs/heads/$branch:${old_heads[$branch]}")
    refspecs+=("${new_heads[$branch]}:refs/heads/$branch")
done
record_stage publish
repo_git -c credential.helper= -c 'credential.helper=!gh auth git-credential' \
    push --atomic --porcelain --no-follow-tags --recurse-submodules=no \
    "${leases[@]}" origin "${refspecs[@]}"
published=1
notice_revision_kind=published
record_stage install
current_active_bundle=$(installed_bundle "$active")
current_previous_bundle=$(installed_bundle "$previous")
[[ "$current_active_bundle" = "$active_bundle" && "$current_previous_bundle" = "$previous_bundle" ]] \
    || die "Installation links changed during the build."
if [[ -n "$active_bundle" ]]; then
    mv -Tf -- "$install_scratch/conocidex" "$active"
else
    ln -sT -- "$bundle/conocidex" "$active"
fi
bundle_installed=1
if [[ -n "$active_bundle" ]]; then
    if [[ -n "$previous_bundle" ]]; then
        mv -Tf -- "$install_scratch/conocidex.previous" "$previous"
    else
        ln -sT -- "$active_bundle/conocidex" "$previous"
    fi
fi
if [[ -n "$active_bundle" && -n "$previous_bundle" && "$previous_bundle" != "$active_bundle" ]]; then
    remove_bundle "$previous_bundle" || printf 'Kept older release with unexpected files at %s.\n' "$previous_bundle"
fi
printf 'Installed %s from %s.\n' "$active" "$candidate"
record_stage complete
