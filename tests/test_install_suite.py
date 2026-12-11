from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import install_suite


class InstallSuiteTests(unittest.TestCase):
    def _make_fixture(
        self,
        root: Path,
        *,
        source: str = "demo",
        payload: str = "new payload\n",
    ) -> tuple[Path, Path]:
        source_root = root / source
        source_root.mkdir(parents=True)
        (source_root / "payload.txt").write_text(payload, encoding="utf-8")

        manifest = {
            "manifest_version": "2.0.0",
            "suite": {"name": "installer-test-suite", "version": "2.0.0"},
            "packages": [
                {
                    "name": "demo",
                    "version": "2.0.0",
                    "source": source,
                    "target": "skills/demo",
                    "required_files": ["payload.txt"],
                    "include": ["payload.txt"],
                    "validation": {
                        "protocol": "legacy",
                        "script": "validate.py",
                    },
                }
            ],
        }
        manifest_path = root / "suite-manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return manifest_path, source_root

    def test_fresh_install(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest, _ = self._make_fixture(root)
            codex_home = root / "codex-home"

            with mock.patch.object(install_suite, "_run_validator"):
                report = install_suite.install(manifest, codex_home)

            target = codex_home / "skills" / "demo"
            self.assertTrue(report["ok"])
            self.assertEqual(report["packages"][0]["status"], "INSTALLED")
            self.assertEqual((target / "payload.txt").read_text(encoding="utf-8"), "new payload\n")
            self.assertFalse(any(target.parent.glob(".install-stage-*")))

    def test_upgrade_replaces_existing_package(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest, _ = self._make_fixture(root, payload="version two\n")
            codex_home = root / "codex-home"
            target = codex_home / "skills" / "demo"
            target.mkdir(parents=True)
            (target / "payload.txt").write_text("version one\n", encoding="utf-8")
            (target / "obsolete.txt").write_text("remove me\n", encoding="utf-8")

            with mock.patch.object(install_suite, "_run_validator"):
                report = install_suite.install(manifest, codex_home)

            self.assertEqual(report["packages"][0]["status"], "UPGRADED")
            self.assertEqual((target / "payload.txt").read_text(encoding="utf-8"), "version two\n")
            self.assertFalse((target / "obsolete.txt").exists())
            self.assertFalse(any(target.parent.glob(".demo.backup-*")))

    def test_same_source_and_target_is_safe_no_op(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            codex_home = Path(temp).resolve()
            manifest, source = self._make_fixture(
                codex_home,
                source="skills/demo",
                payload="must survive\n",
            )
            sentinel = source / "local-only.txt"
            sentinel.write_text("untouched\n", encoding="utf-8")

            with mock.patch.object(install_suite, "_run_validator"):
                report = install_suite.install(manifest, codex_home)

            self.assertEqual(report["packages"][0]["status"], "NO_OP")
            self.assertEqual((source / "payload.txt").read_text(encoding="utf-8"), "must survive\n")
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "untouched\n")
            self.assertFalse(any(source.parent.glob(".install-stage-*")))
            self.assertFalse(any(source.parent.glob(".demo.backup-*")))

    def test_second_replace_failure_rolls_back_existing_package(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest, _ = self._make_fixture(root, payload="version two\n")
            codex_home = root / "codex-home"
            target = codex_home / "skills" / "demo"
            target.mkdir(parents=True)
            (target / "payload.txt").write_text("version one\n", encoding="utf-8")
            (target / "old-only.txt").write_text("preserve me\n", encoding="utf-8")

            real_replace = os.replace
            calls: list[tuple[Path, Path]] = []

            def fail_second_replace(source: os.PathLike[str], destination: os.PathLike[str]) -> None:
                calls.append((Path(source), Path(destination)))
                if len(calls) == 2:
                    raise OSError("simulated switch failure")
                real_replace(source, destination)

            with (
                mock.patch.object(install_suite, "_run_validator"),
                mock.patch.object(install_suite.os, "replace", side_effect=fail_second_replace),
            ):
                with self.assertRaisesRegex(install_suite.InstallError, "simulated switch failure"):
                    install_suite.install(manifest, codex_home)

            self.assertGreaterEqual(len(calls), 3, "rollback must restore the backup with os.replace")
            self.assertEqual((target / "payload.txt").read_text(encoding="utf-8"), "version one\n")
            self.assertEqual((target / "old-only.txt").read_text(encoding="utf-8"), "preserve me\n")
            self.assertFalse(any(target.parent.glob(".demo.backup-*")))
            self.assertFalse(any(target.parent.glob(".install-stage-*")))


    def test_source_symlink_escape_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside_temp:
            root = Path(temp)
            manifest, source = self._make_fixture(root)
            shutil.rmtree(source)
            outside = Path(outside_temp)
            (outside / "payload.txt").write_text("outside\n", encoding="utf-8")
            os.symlink(outside, source)
            with self.assertRaisesRegex(install_suite.InstallError, "source contains a symlink"):
                install_suite.install(manifest, root / "codex-home", dry_run=True)

    def test_target_symlink_is_rejected_before_validation_or_write(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest, _ = self._make_fixture(root)
            codex_home = root / "codex-home"
            skills = codex_home / "skills"
            skills.mkdir(parents=True)
            outside = root / "outside-target"
            outside.mkdir()
            os.symlink(outside, skills / "demo")
            with self.assertRaisesRegex(install_suite.InstallError, "target contains a symlink"):
                install_suite.install(manifest, codex_home, dry_run=True)
            self.assertFalse((outside / "payload.txt").exists())

    def test_dependency_unknown_and_cycle_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest_path, _ = self._make_fixture(root)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["packages"][0]["depends_on"] = ["missing"]
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(install_suite.InstallError, "unknown packages"):
                install_suite.install(manifest_path, root / "codex-home", dry_run=True)

            second = dict(manifest["packages"][0])
            manifest["packages"][0]["depends_on"] = ["second"]
            second.update(
                {
                    "name": "second",
                    "source": "second",
                    "target": "skills/second",
                    "depends_on": ["demo"],
                }
            )
            manifest["packages"].append(second)
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(install_suite.InstallError, "dependency cycle"):
                install_suite.install(manifest_path, root / "codex-home", dry_run=True)


if __name__ == "__main__":
    unittest.main()
