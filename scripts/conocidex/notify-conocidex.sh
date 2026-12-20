#!/usr/bin/env bash
# Deliver a completed systemd invocation's notification without changing its result.
set -uo pipefail
umask 077

state=${CONOCIDEX_STATE_DIR:-"$HOME/.local/state/conocidex"}
[[ "$state" = /* ]] || state="$HOME/.local/state/conocidex"
notices="$state/notifications"

valid_invocation() {
    [[ "$1" =~ ^[0-9a-f]{32}$ ]]
}

desktop_available() {
    [[ "$(busctl --user --timeout=2 call org.freedesktop.DBus /org/freedesktop/DBus \
        org.freedesktop.DBus NameHasOwner s org.freedesktop.Notifications 2>/dev/null)" = 'b true' ]]
}

read_notice() {
    local id=$1 key value build_stage=''
    stage=preflight detail='' revision='' revision_kind='' log=''
    if [[ -r "$notices/$id" ]]; then
        while IFS='=' read -r key value; do
            case "$key" in
                stage) stage=$value ;;
                detail) detail=$value ;;
                revision) revision=$value ;;
                revision_kind) revision_kind=$value ;;
                log) log=$value ;;
            esac
        done < "$notices/$id"
    fi
    if [[ "$stage" = build-preflight && -r "$notices/$id.stage" ]]; then
        IFS= read -r build_stage < "$notices/$id.stage" || true
        case "$build_stage" in
            build-preflight|build-lock|compile|schema|regression|bundle) stage=$build_stage ;;
        esac
    fi
}

save_journal_log() {
    local id=$1 result=$2 path="$state/logs/notification-$1.log"
    if ! mkdir -p -- "$state/logs" || ! touch -- "$path"; then
        path=$(mktemp --suffix=.log -- /tmp/conocidex-notification.XXXXXXXX) || return 1
    fi
    if [[ ! -s "$path" ]]; then
        {
            printf 'Conocidex service invocation %s ended with result %s.\n' "$id" "$result"
            timeout 8s journalctl --user --no-pager "_SYSTEMD_INVOCATION_ID=$id" + "USER_INVOCATION_ID=$id" ||
                printf 'The user journal was unavailable when this log was saved.\n'
        } > "$path" || return 1
    fi
    printf '%s\n' "$path"
}

describe_failure() {
    case "$stage" in
        fetch)
            where='fetching Git refs'
            next='Check network access and gh auth status, then retry.' ;;
        git-validation)
            where='validating Git refs and PRs'
            next='Compare the logged fork and PR tips with GitHub. Correct the mismatch and run --prepare-only.' ;;
        rebase|integration)
            if [[ "$stage" = rebase ]]; then
                where='running the Git rebase for a PR branch'
            else
                where='integrating Conocidex'
            fi
            next='Reproduce the logged Git conflict, record a reviewed rerere resolution, then run --prepare-only.' ;;
        build-preflight|build-lock)
            where='setting up the build'
            next='Check the build checkout, cache permissions, and whether another build holds the lock.' ;;
        compile)
            where='downloading dependencies or compiling'
            next='Read the first download or compiler error. Check the Rust pin and cache disk space, then retry.' ;;
        schema)
            where='checking the configuration schema or packaging'
            next='Inspect the schema diff or packaging error. Regenerate the schema if the source change was intentional.' ;;
        regression)
            where='running executable regressions'
            next='Find the first failing test in the log, fix it, then rerun --prepare-only.' ;;
        bundle)
            where='staging the verified bundle'
            next='Check the staging path, available disk space, and permissions, then rerun --prepare-only.' ;;
        install-preflight)
            where='preparing the local installation'
            next='Check disk space, directory permissions, and the managed executable links before retrying.' ;;
        publish)
            where='pushing refs to GitHub'
            next='Compare the remote tips with the logged revisions before retrying. The push may have reached GitHub.' ;;
        install)
            where='installing after GitHub accepted the push'
            next='Compare the active source-revision and rollback link with GitHub. Fix disk space or permissions, then retry.' ;;
        complete)
            where='finishing the service'
            next='Check the installed source-revision and the last service journal entries before retrying.' ;;
        *)
            where='starting the updater'
            next='Check the user service journal and whether another update holds the lock, then retry.' ;;
    esac
}

deliver() {
    local id=$1 result=$2 exit_code=$3 exit_status=$4 summary urgency revision_text message uri body where next
    local revision revision_kind detail log stage
    read_notice "$id"
    if [[ "$log" != "$state/logs/"* || ! -f "$log" || ! -r "$log" ]]; then
        log=$(save_journal_log "$id" "$result") || log=''
    fi

    revision_text='Revision unknown. No candidate revision was recorded.'
    if [[ "$revision" =~ ^[0-9a-f]{40}$ ]]; then
        case "$revision_kind:$stage" in
            published:complete) revision_text="Revision $revision" ;;
            published:install) revision_text="Published revision $revision" ;;
            published:*) revision_text="Published revision at start $revision" ;;
            *) revision_text="Revision $revision" ;;
        esac
    fi

    if [[ "$result" = success ]]; then
        summary='Conocidex update succeeded'
        urgency=normal
        message=$(printf '%s\nBuild, regression tests, and installation completed.' "$revision_text")
    else
        summary='Conocidex update failed'
        urgency=critical
        describe_failure
        [[ -z "$detail" ]] || where="$where ($detail)"
        message=$(printf '%s\nStopped while %s (%s, %s %s).\nNext step %s' \
            "$revision_text" "$where" "$result" "$exit_code" "$exit_status" "$next")
    fi

    uri=''
    if [[ -n "$log" ]]; then
        uri=$(python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve().as_uri())' "$log") || uri=''
    fi
    if [[ -z "$uri" ]]; then
        message=$(printf '%s\nLog available via journalctl --user -u conocidex-update.service.' "$message")
    fi
    body=$(printf '%s' "$message" | python3 -c 'from html import escape; import sys; print(escape(sys.stdin.read()))') ||
        return 1
    local -a options=(--app-name=Conocidex "--urgency=$urgency")
    if [[ -n "$uri" ]]; then
        body="$body"$'\n'"<a href=\"$uri\">Open build log</a>"
        options+=("--hint=variant:x-kde-urls:['$uri']")
    fi
    timeout 8s notify-send "${options[@]}" -- "$summary" "$body"
}

save_pending() {
    local record=$1 temporary
    shift
    temporary=$(mktemp -- "$record.XXXXXXXX") || return 1
    if printf '%s\n' "$@" > "$temporary" && mv -T -- "$temporary" "$record"; then
        return 0
    fi
    rm -f -- "$temporary"
    return 1
}

deliver_pending() {
    local record=$1 id
    id=${record##*/}
    id=${id%.pending}
    local -a outcome
    valid_invocation "$id" && [[ -r "$record" ]] || return 0
    mapfile -t outcome < "$record" || return 0
    [[ ${#outcome[@]} = 3 ]] || return 0
    if deliver "$id" "${outcome[@]}"; then
        rm -f -- "$record"
    else
        printf 'Conocidex desktop delivery failed for %s. It will retry at graphical login.\n' "$id" >&2
    fi
}

flush_pending() {
    local mode=$1 record
    shift
    if ! desktop_available; then
        if [[ "$mode" = login ]]; then
            gdbus wait --session --timeout=10 org.freedesktop.Notifications >/dev/null 2>&1 || return 0
        else
            printf 'Conocidex desktop unavailable. The notification will retry at graphical login.\n' >&2
            return 0
        fi
    fi
    exec 8>"$notices/delivery.lock" || return 0
    flock -w 5 8 || return 0
    if [[ "$mode" = login ]]; then
        find "$notices" -regextype posix-extended -maxdepth 1 -type f \
            -regex '.*/[0-9a-f]{32}\.pending' -mtime +45 -delete || true
        shopt -s nullglob
        set -- "$notices/"*.pending
    fi
    for record in "$@"; do
        deliver_pending "$record"
    done
}

if [[ ${1:-} = --pending ]]; then
    mkdir -p -- "$notices" && flush_pending login
    exit 0
fi

invocation=${INVOCATION_ID:-}
valid_invocation "$invocation" || exit 0
pending="$notices/$invocation.pending"
outcome=("${SERVICE_RESULT:-unknown}" "${EXIT_CODE:-unknown}" "${EXIT_STATUS:-unknown}")
if mkdir -p -- "$notices" && save_pending "$pending" "${outcome[@]}"; then
    flush_pending current "$pending"
else
    printf 'Conocidex could not queue this desktop notification.\n' >&2
    if desktop_available; then
        deliver "$invocation" "${outcome[@]}" || printf 'Conocidex desktop delivery failed.\n' >&2
    fi
fi
exit 0
