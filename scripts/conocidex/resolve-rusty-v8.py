#!/usr/bin/env python3
"""Resolve the pinned Codex Rusty V8 release pair for a Cargo build."""

import argparse
import fcntl
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def sha256(path):
    if path.is_symlink():
        raise ValueError(f"unexpected symlink: {path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_checksums(path):
    entries = {}
    for line in path.read_text(encoding="ascii").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([a-zA-Z0-9_.-]+)", line)
        if not match or match[2] in entries:
            raise ValueError(f"invalid checksum entry in {path}")
        entries[match[2]] = match[1]
    return entries


def artifact_checksums(directory, manifest, manifest_pin, artifacts):
    manifest_path = directory / manifest
    if sha256(manifest_path) != manifest_pin:
        raise ValueError(f"the download does not match the repository's pin for {manifest}")
    checksums = read_checksums(manifest_path)
    if checksums.keys() != set(artifacts):
        raise ValueError(f"{manifest} must contain exactly the expected archive and binding")
    return checksums


def verify_pair(directory, checksums):
    for name, expected in checksums.items():
        if sha256(directory / name) != expected:
            raise ValueError(f"checksum mismatch for {name}")


def download(base_url, name, directory):
    subprocess.run(
        [
            "curl", "-qfsSL", "--proto", "=https", "--proto-redir", "=https",
            "--retry", "2", "--retry-max-time", "60", "--connect-timeout", "15",
            "--max-time", "180", "--output", directory / name,
            f"{base_url}/{name}?cache_bust={time.time_ns()}",
        ],
        check=True,
    )


def resolve_pair(checkout, target, cache):
    if not re.fullmatch(r"[a-zA-Z0-9_]+(?:-[a-zA-Z0-9_]+)+", target):
        raise ValueError(f"invalid Rust target: {target}")
    version = subprocess.check_output(
        [
            sys.executable, "-B", checkout / ".github/scripts/rusty_v8_bazel.py",
            "resolved-v8-crate-version",
        ],
        text=True,
    ).strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError(f"invalid resolved V8 version: {version}")

    profile = f"ptrcomp_sandbox_release_{target}"
    if target.endswith("-pc-windows-msvc"):
        archive = f"rusty_v8_{profile}.lib.gz"
    else:
        archive = f"librusty_v8_{profile}.a.gz"
    binding = f"src_binding_{profile}.rs"
    artifacts = (archive, binding)
    manifest = f"rusty_v8_{profile}.sha256"
    manifest_name = f"rusty_v8_{version.replace('.', '_')}_release_manifests.sha256"
    pinned = checkout / "third_party/v8" / manifest_name
    manifest_pin = read_checksums(pinned).get(manifest)
    if not manifest_pin:
        raise ValueError(f"the checkout does not pin a Codex V8 release for {target}")
    base_url = f"https://github.com/openai/codex/releases/download/rusty-v8-v{version}"
    target_cache = cache / version / target
    target_cache.mkdir(parents=True, exist_ok=True)
    directory = target_cache / manifest_pin
    with (target_cache / "download.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if directory.is_symlink():
            raise ValueError(f"unexpected symlink: {directory}")
        try:
            checksums = artifact_checksums(directory, manifest, manifest_pin, artifacts)
            verify_pair(directory, checksums)
        except (FileNotFoundError, ValueError):
            print(f"Fetching pinned Codex V8 {version} artifacts for {target}.", file=sys.stderr)
            with tempfile.TemporaryDirectory(prefix="download-", dir=target_cache) as staging:
                staged = Path(staging)
                download(base_url, manifest, staged)
                checksums = artifact_checksums(staged, manifest, manifest_pin, artifacts)
                for name in artifacts:
                    download(base_url, name, staged)
                verify_pair(staged, checksums)
                directory.mkdir(exist_ok=True)
                for name in (*artifacts, manifest):
                    os.replace(staged / name, directory / name)
    return directory / archive, directory / binding


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("target")
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    try:
        for path in resolve_pair(args.checkout.resolve(), args.target, args.cache.resolve()):
            print(path)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Could not prepare pinned Codex V8 artifacts: {error}\n")


if __name__ == "__main__":
    main()
