"""Exercise the resolver without opening a network connection."""

from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


RESOLVER = Path(__file__).resolve().with_name("resolve-rusty-v8.py")
VERSION = "152.2.0"
TARGET = "x86_64-unknown-linux-gnu"
PROFILE = f"ptrcomp_sandbox_release_{TARGET}"
ARCHIVE = f"librusty_v8_{PROFILE}.a.gz"
BINDING = f"src_binding_{PROFILE}.rs"
MANIFEST = f"rusty_v8_{PROFILE}.sha256"
PIN_FILE = f"rusty_v8_{VERSION.replace('.', '_')}_release_manifests.sha256"
RELEASE_URL = f"https://github.com/openai/codex/releases/download/rusty-v8-v{VERSION}/"
FAKE_CURL = """\
#!/usr/bin/env python3
import os
from pathlib import Path
import shutil
import sys
from urllib.parse import urlsplit

args = sys.argv[1:]
url = args[-1]
prefix = os.environ['FIXTURE_RELEASE_URL']
if not url.startswith(prefix):
    raise SystemExit(f'Unexpected asset URL {url}')
name = Path(urlsplit(url).path).name
destination = Path(args[args.index('--output') + 1])
source = Path(os.environ['FIXTURE_ASSETS']) / name
if not source.is_file():
    raise SystemExit(f'Fixture request failed for {name}')
shutil.copyfile(source, destination)
"""


def record(path):
    return f"{sha256(path.read_bytes()).hexdigest()}  {path.name}\n"


@dataclass
class ResolverFixture:
    root: Path

    @property
    def checkout(self):
        return self.root / "checkout"

    @property
    def assets(self):
        return self.root / "assets"

    def setup(self):
        scripts = self.checkout / ".github" / "scripts"
        scripts.mkdir(parents=True)
        factory = scripts / "rusty_v8_bazel.py"
        factory.write_text(
            f"import sys\nassert sys.argv[1:] == ['resolved-v8-crate-version']\nprint({VERSION!r})\n",
            encoding="utf-8",
        )
        self.assets.mkdir()
        (self.assets / ARCHIVE).write_bytes(b"stand-in published archive")
        (self.assets / BINDING).write_bytes(b"stand-in published binding")
        manifest = self.assets / MANIFEST
        manifest.write_text(record(self.assets / ARCHIVE) + record(self.assets / BINDING), encoding="utf-8")
        pins = self.checkout / "third_party" / "v8"
        pins.mkdir(parents=True)
        (pins / PIN_FILE).write_text(record(manifest), encoding="utf-8")
        tools = self.root / "tools"
        tools.mkdir()
        curl = tools / "curl"
        curl.write_text(FAKE_CURL, encoding="utf-8")
        curl.chmod(0o755)

    def run(self, checkout=None):
        env = os.environ.copy()
        env["PATH"] = f"{self.root / 'tools'}{os.pathsep}{env['PATH']}"
        env["FIXTURE_ASSETS"] = str(self.assets)
        env["FIXTURE_RELEASE_URL"] = RELEASE_URL
        return subprocess.run(
            [sys.executable, str(RESOLVER), str(checkout or self.checkout), TARGET, str(self.root / "cache")],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )


class ResolveRustyV8(unittest.TestCase):
    def assert_verified_pair(self, result, assets):
        self.assertEqual(result.returncode, 0, result.stderr)
        paths = [Path(line) for line in result.stdout.splitlines()]
        self.assertEqual([path.name for path in paths], [ARCHIVE, BINDING])
        for path in paths:
            self.assertTrue(path.is_absolute())
            self.assertEqual(path.read_bytes(), (assets / path.name).read_bytes())
        return paths

    def test_download_and_reuse_verified_pair(self):
        with tempfile.TemporaryDirectory(prefix="conocidex-v8-test-") as directory:
            fixture = ResolverFixture(Path(directory))
            fixture.setup()
            verified = self.assert_verified_pair(fixture.run(), fixture.assets)
            # A verified cache must work when every fixture download is unavailable.
            archive = (fixture.assets / ARCHIVE).read_bytes()
            binding = (fixture.assets / BINDING).read_bytes()
            shutil.rmtree(fixture.assets)
            offline = fixture.run()
            self.assertEqual(offline.returncode, 0, offline.stderr)
            self.assertEqual(offline.stdout.splitlines(), [str(path) for path in verified])
            self.assertEqual([path.read_bytes() for path in verified], [archive, binding])

            verified[1].write_bytes(b"corrupted cache entry")
            corrupted = fixture.run()
            self.assertNotEqual(corrupted.returncode, 0)
            self.assertEqual(corrupted.stdout, "")

    def test_rejects_each_checksum_mismatch_before_exporting_paths(self):
        for asset in (MANIFEST, ARCHIVE, BINDING):
            with self.subTest(asset=asset), tempfile.TemporaryDirectory(prefix="conocidex-v8-test-") as directory:
                fixture = ResolverFixture(Path(directory))
                fixture.setup()
                with (fixture.assets / asset).open("ab") as contents:
                    contents.write(b"changed after publication")
                corrupted = fixture.run()
                self.assertNotEqual(corrupted.returncode, 0)
                self.assertEqual(corrupted.stdout, "")
                self.assertIn(asset, corrupted.stderr)
                self.assertRegex(corrupted.stderr.lower(), r"checksum|digest|repository.*pin")

    @unittest.skipUnless(
        os.environ.get("CONOCIDEX_TEST_V8_CHECKOUT") and os.environ.get("CONOCIDEX_TEST_V8_ASSETS"),
        "Set CONOCIDEX_TEST_V8_CHECKOUT and CONOCIDEX_TEST_V8_ASSETS for the downloaded release fixture.",
    )
    def test_reads_actual_pinned_release_files(self):
        checkout = Path(os.environ["CONOCIDEX_TEST_V8_CHECKOUT"]).resolve(strict=True)
        assets = Path(os.environ["CONOCIDEX_TEST_V8_ASSETS"]).resolve(strict=True)
        with tempfile.TemporaryDirectory(prefix="conocidex-v8-test-") as directory:
            fixture = ResolverFixture(Path(directory))
            fixture.setup()
            for name in (ARCHIVE, BINDING, MANIFEST):
                shutil.copyfile(assets / name, fixture.assets / name)
            self.assert_verified_pair(fixture.run(checkout), assets)


if __name__ == "__main__":
    unittest.main()
