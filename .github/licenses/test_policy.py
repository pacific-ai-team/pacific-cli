import json
import os
import subprocess
import unittest
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from unittest.mock import patch

import policy


class PolicyTests(unittest.TestCase):
    def test_expressions(self):
        for value in [
            "MIT",
            "Apache-2.0 OR GPL-3.0-only",
            "ISC AND (MIT OR LGPL-2.1-only)",
        ]:
            self.assertTrue(policy.permitted(value), value)
        for value in [
            "AGPL-3.0-or-later",
            "GPL-2.0",
            "LGPL-3.0",
            "MPL-2.0",
            "SSPL-1.0",
            "BUSL-1.1",
            "MIT AND GPL-3.0",
            "(MIT OR GPL) AND AGPL",
            None,
            "LicenseRef-private",
            "MIT AND",
            "MIT OR",
            "(MIT",
            "SEE LICENSE IN LICENSE",
        ]:
            self.assertFalse(policy.permitted(value), value)

    def test_dependencies(self):
        for filename, body in [
            (
                "Cargo.lock",
                '[[package]]\nname="demo"\nversion="1"\nsource="registry+https://github.com/rust-lang/crates.io-index"',
            ),
            (
                "uv.lock",
                '[[package]]\nname="demo"\nversion="1"\nsource={registry="https://pypi.org/simple"}',
            ),
            ("poetry.lock", '[[package]]\nname="demo"\nversion="1"'),
            ("requirements.txt", "demo==1"),
            (
                "package-lock.json",
                json.dumps(
                    {
                        "packages": {
                            "node_modules/x/node_modules/demo": {
                                "version": "1",
                                "resolved": "https://registry.npmjs.org/demo/-/demo-1.tgz",
                                "license": "MIT",
                            }
                        }
                    }
                ),
            ),
        ]:
            path = PurePosixPath(filename)
            (entry,) = policy.inventory(path, body)
            with patch.object(policy, "licenses", return_value=["MIT"]):
                self.assertIsNone(policy.check((path, entry)))
            for metadata in [[], ["GPL-2.0"], ["MIT", "AGPL-3.0"]]:
                with patch.object(policy, "licenses", return_value=metadata):
                    self.assertIsNotNone(policy.check((path, entry)))
            with patch.object(policy, "licenses", side_effect=TimeoutError):
                self.assertIsNotNone(policy.check((path, entry)))

    def test_unverified(self):
        path = PurePosixPath("requirements.txt")
        for req in ["demo>=1", "demo @ git+https://example.org/example", "demo"]:
            (entry,) = policy.inventory(path, req)
            self.assertIsNotNone(policy.check((path, entry)))

    def test_go(self):
        content = "require (\n github.com/test/mod v1.2.3 // indirect\n)\nrequire golang.org/x/text v0.20.0"
        entries = policy.inventory(PurePosixPath("go.mod"), content)
        self.assertEqual({entry[2] for entry in entries}, {"v1.2.3", "v0.20.0"})
        self.assertEqual(
            len(
                policy.inventory(
                    PurePosixPath("go.sum"), "github.com/test/mod v1.2.3 h1:abc"
                )
            ),
            1,
        )
        (entry,) = policy.inventory(PurePosixPath("go.mod"), "replace old => ../local")
        self.assertEqual(entry[0], "unknown")

    def test_pnpm(self):
        example = (
            "lockfileVersion: '9.0'\npackages:\n  '@scope/demo@2.3.1':\n"
            "    resolution: {integrity: sha512-abc}\nsnapshots:\n"
        )
        (entry,) = policy.inventory(PurePosixPath("pnpm-lock.yaml"), example)
        self.assertEqual(entry[:3], ("npm", "@scope/demo", "2.3.1"))

    def test_install(self):
        for command in [
            "RUN pip install demo",
            "RUN apt-get update && apt-get install -y demo",
            "run: npm i demo",
            "RUN uv pip install demo",
            "RUN apk add demo",
        ]:
            self.assertTrue(policy.install_commands(command))
        self.assertFalse(policy.install_commands("run: npm ci"))


class TreeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(temp.name)
        subprocess.run(["git", "init", "-q"], check=True)
        self.path = Path("nested/requirements.txt")
        self.path.parent.mkdir()
        self.path.write_text("legacy==1\n")
        self.base = self.tree()

    def tree(self):
        policy.git("add", ".")
        return policy.git("write-tree").strip()

    def test_baseline_and_upgrade(self):
        self.path.write_text("legacy==1\nnew==2\n")
        additions, errors = policy.changes(self.base, self.tree())
        self.assertFalse(errors)
        self.assertEqual([(a[1], a[2]) for _, a in additions], [("new", "2")])
        self.path.write_text("legacy==2\n")
        with patch.object(policy, "licenses", return_value=["GPL-3.0-only"]):
            with patch("builtins.print"):
                self.assertEqual(policy.run(self.base, self.tree()), 1)
        self.path.unlink()
        self.assertEqual(policy.changes(self.base, self.tree()), ([], []))

    def test_without_lock(self):
        self.path.with_name("package.json").write_text('{"dependencies":{"demo":"^1"}}')
        self.assertTrue(policy.changes(self.base, self.tree())[1])

    def test_lockfile_removed(self):
        self.path.with_name("pyproject.toml").write_text("[project]")
        lock = self.path.with_name("uv.lock")
        lock.write_text("package = []")
        base = self.tree()
        lock.unlink()
        self.assertTrue(policy.changes(base, self.tree())[1])


if __name__ == "__main__":
    unittest.main()
