"""Resolve the Codex release linked to a Conocidex build and stamp its compile tree."""

import re
from pathlib import Path
import subprocess
import sys
import tomllib

UPSTREAM = "https://github.com/openai/codex.git"
TAG_REFS = "refs/conocidex/upstream-tags/"
MANIFEST = "codex-rs/Cargo.toml"
RELEASE_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?")


def git(checkout, *args, input_text=None):
    return subprocess.check_output(
        ["git", "-C", checkout, *args], input=input_text, text=True,
    ).strip()


def resolve(checkout, revision):
    git(checkout, "fetch", "--no-tags", "--prune", UPSTREAM,
        f"+refs/tags/rust-v*:{TAG_REFS}rust-v*")
    ancestry = {
        commit: distance for distance, commit in
        enumerate(git(checkout, "rev-list", "--first-parent", revision).splitlines())
    }
    refs = git(
        checkout, "for-each-ref", "--sort=-creatordate",
        "--format=%(refname) %(objectname) %(*objectname)", f"{TAG_REFS}rust-v*",
    )
    versions = {}
    for line in refs.splitlines():
        ref, object_sha, *peeled = line.split()
        version = ref.removeprefix(f"{TAG_REFS}rust-v")
        if RELEASE_VERSION.fullmatch(version):
            versions.setdefault(peeled[0] if peeled else object_sha, version)
    if not versions:
        raise ValueError("no official Codex release tags found")

    entries = git(checkout, "log", "--no-walk=unsorted", "--format=%H %P", "--stdin",
                  input_text="\n".join(versions) + "\n")
    candidates = []
    for line in entries.splitlines():
        commit, *parents = line.split()
        if commit in ancestry:
            candidates.append((ancestry[commit], commit, commit))
        elif len(parents) == 1 and parents[0] in ancestry:
            candidates.append((ancestry[parents[0]], commit, parents[0]))

    for _, commit, anchor in sorted(candidates, key=lambda candidate: candidate[0]):
        version = versions[commit]
        tagged = git(checkout, "show", f"{commit}:{MANIFEST}")
        if tomllib.loads(tagged)["workspace"]["package"]["version"] != version:
            continue
        if commit != anchor:
            # Upstream publishes alpha tags on a separate, version-only commit.
            if git(checkout, "diff", "--name-only", anchor, commit) != MANIFEST:
                continue
            source = git(checkout, "show", f"{anchor}:{MANIFEST}")
            if stamped_manifest(source, version) != tagged:
                continue
        print(f"Matched upstream rust-v{version} to source commit {anchor}.", file=sys.stderr)
        return version

    raise ValueError(
        "no official Codex release is anchored in this checkout's first-parent history; "
        "fetch more history if it is shallow"
    )


def stamped_manifest(text, version):
    updated, count = re.subn(
        r'(\[workspace\.package\][^\[]*?\nversion[ \t]*=[ \t]*")[^"\n]+"',
        lambda match: f'{match[1]}{version}"', text, count=1,
    )
    if count != 1 or tomllib.loads(updated)["workspace"]["package"]["version"] != version:
        raise ValueError("could not update Cargo's workspace package version")
    return updated


def main():
    action, path, value = sys.argv[1:]
    if action == "resolve":
        print(resolve(path, value))
    elif action == "stamp" and RELEASE_VERSION.fullmatch(value):
        manifest = Path(path) / MANIFEST
        manifest.write_text(stamped_manifest(manifest.read_text(encoding="utf-8"), value), encoding="utf-8")
    else:
        raise ValueError("expected resolve <checkout> <revision> or stamp <source> <version>")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"Conocidex version: {error}")
