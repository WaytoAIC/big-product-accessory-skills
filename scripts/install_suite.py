#!/usr/bin/env python3
"""Install the skill suite from a manifest with staging, rollback, and no self-delete."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPO_ROOT / "suite-manifest.json"
INSTALLED_MANIFEST_NAME = ".big-product-accessory-suite-manifest.json"


class InstallError(RuntimeError):
    pass


class DuplicateKeyError(ValueError):
    pass


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateKeyError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_manifest(path: Path) -> dict[str, Any]:
    try:
        manifest = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=_reject_duplicate_keys
        )
    except (OSError, UnicodeError, json.JSONDecodeError, DuplicateKeyError) as exc:
        raise InstallError(f"cannot load suite manifest {path}: {exc}") from exc
    if not isinstance(manifest, dict):
        raise InstallError("suite manifest must be a JSON object")
    packages = manifest.get("packages")
    if not isinstance(packages, list) or not packages:
        raise InstallError("suite manifest packages must be a non-empty array")
    return manifest


def _safe_relative(value: Any, label: str) -> PurePosixPath:
    if not isinstance(value, str) or not value:
        raise InstallError(f"{label} must be a non-empty relative path")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or value == ".":
        raise InstallError(f"{label} is unsafe: {value!r}")
    return path


def _packages_by_name(manifest: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    result: dict[str, Mapping[str, Any]] = {}
    for index, item in enumerate(manifest["packages"]):
        if not isinstance(item, dict):
            raise InstallError(f"packages[{index}] must be an object")
        name = item.get("name")
        if not isinstance(name, str) or not name:
            raise InstallError(f"packages[{index}].name must be a non-empty string")
        if name in result:
            raise InstallError(f"duplicate package name in manifest: {name}")
        result[name] = item
    for name, item in result.items():
        dependencies = item.get("depends_on", [])
        if (
            not isinstance(dependencies, list)
            or any(not isinstance(value, str) or not value for value in dependencies)
            or len(dependencies) != len(set(dependencies))
        ):
            raise InstallError(f"{name}.depends_on must be a unique string array")
        unknown = sorted(set(dependencies) - set(result))
        if unknown:
            raise InstallError(f"{name}.depends_on references unknown packages: {', '.join(unknown)}")
        if name in dependencies:
            raise InstallError(f"{name}.depends_on cannot reference itself")

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(name: str, trail: list[str]) -> None:
        if name in visiting:
            cycle_start = trail.index(name) if name in trail else 0
            raise InstallError("package dependency cycle: " + " -> ".join(trail[cycle_start:] + [name]))
        if name in visited:
            return
        visiting.add(name)
        for dependency in result[name].get("depends_on", []):
            visit(dependency, trail + [name])
        visiting.remove(name)
        visited.add(name)

    for name in result:
        visit(name, [])
    return result


def _has_symlink_component(root: Path, relative: Path) -> bool:
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _expand_files(source: Path, package: Mapping[str, Any]) -> list[Path]:
    include = package.get("include")
    required = package.get("required_files")
    if not isinstance(include, list) or not isinstance(required, list):
        raise InstallError(f"{package.get('name')}: include and required_files must be arrays")
    files: set[Path] = set()
    for raw_pattern in include:
        pattern = _safe_relative(raw_pattern, f"{package.get('name')}.include")
        for match in source.glob(pattern.as_posix()):
            relative = match.relative_to(source)
            if _has_symlink_component(source, relative):
                raise InstallError(f"{package.get('name')}: symlink is not installable: {relative}")
            if match.is_file():
                files.add(relative)
    for raw_required in required:
        relative = Path(_safe_relative(raw_required, f"{package.get('name')}.required_files"))
        path = source / relative
        if _has_symlink_component(source, relative) or not path.is_file():
            raise InstallError(f"{package.get('name')}: missing required regular file: {relative}")
        if relative not in files:
            raise InstallError(f"{package.get('name')}: required file is outside install whitelist: {relative}")
    if not files:
        raise InstallError(f"{package.get('name')}: install whitelist matched no files")
    return sorted(files, key=lambda item: item.as_posix())


def _validator_command(
    package: Mapping[str, Any],
    package_root: Path,
    manifest_path: Path,
    packages: Mapping[str, Mapping[str, Any]],
    repo_root: Path,
) -> list[str]:
    validation = package.get("validation")
    if not isinstance(validation, dict):
        raise InstallError(f"{package.get('name')}: validation contract is missing")
    protocol = validation.get("protocol")
    script_value = validation.get("script")
    script_relative = Path(_safe_relative(script_value, f"{package.get('name')}.validation.script"))

    if protocol in {"strict-v2", "strict-v3"}:
        script = package_root / script_relative
        return [
            sys.executable,
            str(script),
            "--root",
            str(package_root),
            "--manifest",
            str(manifest_path),
            "--strict",
            "--format",
            "json",
        ]
    if protocol in {"compatibility-v2", "compatibility-v3"}:
        validator_name = validation.get("validator_package")
        validator_package = packages.get(str(validator_name))
        if validator_package is None:
            raise InstallError(
                f"{package.get('name')}: validator package {validator_name!r} is not in manifest"
            )
        validator_source = repo_root / Path(
            _safe_relative(validator_package.get("source"), f"{validator_name}.source")
        )
        script = validator_source / script_relative
        return [
            sys.executable,
            str(script),
            "--root",
            str(package_root),
            "--manifest",
            str(manifest_path),
            "--strict",
            "--format",
            "json",
        ]
    if protocol == "legacy":
        return [sys.executable, str(package_root / script_relative)]
    raise InstallError(f"{package.get('name')}: unsupported validation protocol: {protocol!r}")


def _run_validator(command: list[str], package_name: str, cwd: Path) -> None:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        detail = completed.stdout.strip() or completed.stderr.strip() or "validator returned no output"
        raise InstallError(f"{package_name}: source validation failed: {detail}")


def _target_path(codex_home: Path, package: Mapping[str, Any]) -> Path:
    relative = Path(_safe_relative(package.get("target"), f"{package.get('name')}.target"))
    expected = Path("skills") / str(package.get("name"))
    if relative != expected:
        raise InstallError(f"{package.get('name')}: target must equal {expected}")
    home = codex_home.expanduser().resolve()
    if _has_symlink_component(home, relative):
        raise InstallError(f"{package.get('name')}: target contains a symlink component")
    target = home / relative
    return target


@dataclass
class PreparedPackage:
    package: Mapping[str, Any]
    source: Path
    target: Path
    files: list[Path]
    no_op: bool
    stage_parent: Path | None = None
    stage: Path | None = None
    backup: Path | None = None
    target_was_present: bool = False
    switched: bool = False


@dataclass
class ManifestTransaction:
    path: Path
    temp: Path
    backup: Path | None = None
    switched: bool = False


def _prepare_packages(
    manifest: Mapping[str, Any],
    manifest_path: Path,
    codex_home: Path,
    selected_names: list[str] | None,
) -> tuple[list[PreparedPackage], dict[str, Mapping[str, Any]]]:
    packages = _packages_by_name(manifest)
    if selected_names:
        unknown = sorted(set(selected_names) - set(packages))
        if unknown:
            raise InstallError("unknown package selection: " + ", ".join(unknown))
        selected_set: set[str] = set()

        def add_with_dependencies(name: str) -> None:
            if name in selected_set:
                return
            for dependency in packages[name].get("depends_on", []):
                add_with_dependencies(dependency)
            selected_set.add(name)

        for name in selected_names:
            add_with_dependencies(name)
        selected = [
            item for item in manifest["packages"] if item.get("name") in selected_set
        ]
    else:
        selected = list(packages.values())

    repo_root = manifest_path.parent.resolve()
    prepared: list[PreparedPackage] = []
    for package in selected:
        source_relative = Path(_safe_relative(package.get("source"), f"{package.get('name')}.source"))
        if _has_symlink_component(repo_root, source_relative):
            raise InstallError(f"{package.get('name')}: source contains a symlink component")
        source = (repo_root / source_relative).resolve()
        try:
            source.relative_to(repo_root)
        except ValueError as exc:
            raise InstallError(f"{package.get('name')}: source resolves outside manifest root") from exc
        if not source.is_dir():
            raise InstallError(f"{package.get('name')}: source directory not found: {source}")
        files = _expand_files(source, package)
        target = _target_path(codex_home, package)
        no_op = source == target
        validation_command = _validator_command(package, source, manifest_path, packages, repo_root)
        _run_validator(validation_command, str(package.get("name")), repo_root)
        prepared.append(PreparedPackage(package, source, target, files, no_op))
    return prepared, packages


def _copy_to_stage(item: PreparedPackage, stage_parent: Path) -> None:
    item.stage_parent = stage_parent
    item.stage = item.stage_parent / str(item.package["source"])
    item.stage.mkdir(parents=True)
    for relative in item.files:
        source_file = item.source / relative
        target_file = item.stage / relative
        target_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_file, target_file)


def _validate_stage(
    item: PreparedPackage,
    manifest_path: Path,
    packages: Mapping[str, Mapping[str, Any]],
    stage_parent: Path,
) -> None:
    assert item.stage is not None
    command = _validator_command(item.package, item.stage, manifest_path, packages, stage_parent)
    _run_validator(command, str(item.package.get("name")), stage_parent)


def _remove_tree(path: Path) -> None:
    if path.is_symlink():
        raise InstallError(f"refusing to remove symlink during transaction: {path}")
    if path.exists():
        shutil.rmtree(path)


def _rollback(items: Iterable[PreparedPackage]) -> list[str]:
    errors: list[str] = []
    for item in reversed(list(items)):
        try:
            if item.switched and item.target.exists():
                _remove_tree(item.target)
            if item.backup is not None and item.backup.exists():
                os.replace(item.backup, item.target)
        except OSError as exc:
            errors.append(f"rollback failed for {item.package.get('name')}: {exc}")
    return errors


def _switch_installed_manifest(
    manifest: Mapping[str, Any], target_parent: Path
) -> ManifestTransaction:
    path = target_parent / INSTALLED_MANIFEST_NAME
    token = uuid.uuid4().hex
    transaction = ManifestTransaction(path=path, temp=target_parent / f".{path.name}.tmp-{token}")
    if path.is_symlink():
        raise InstallError(f"refusing to replace symlink install metadata: {path}")
    if path.exists() and not path.is_file():
        raise InstallError(f"install metadata path is not a regular file: {path}")
    with transaction.temp.open("x", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    if path.exists():
        transaction.backup = target_parent / f".{path.name}.backup-{token}"
        os.replace(path, transaction.backup)
    try:
        os.replace(transaction.temp, path)
        transaction.switched = True
    except OSError:
        if transaction.backup is not None and transaction.backup.exists():
            os.replace(transaction.backup, path)
        raise
    return transaction


def _rollback_installed_manifest(transaction: ManifestTransaction | None) -> list[str]:
    if transaction is None:
        return []
    errors: list[str] = []
    try:
        if transaction.switched and transaction.path.exists():
            transaction.path.unlink()
        if transaction.backup is not None and transaction.backup.exists():
            os.replace(transaction.backup, transaction.path)
    except OSError as exc:
        errors.append(f"rollback failed for install metadata: {exc}")
    return errors


def install(
    manifest_path: Path,
    codex_home: Path,
    dry_run: bool = False,
    selected_names: list[str] | None = None,
) -> dict[str, Any]:
    manifest_path = manifest_path.expanduser().resolve()
    manifest = load_manifest(manifest_path)
    prepared, packages = _prepare_packages(manifest, manifest_path, codex_home, selected_names)
    repo_root = manifest_path.parent.resolve()

    results = [
        {
            "name": item.package["name"],
            "version": item.package.get("version"),
            "source": str(item.source),
            "target": str(item.target),
            "file_count": len(item.files),
            "status": "NO_OP" if item.no_op else ("DRY_RUN" if dry_run else "PENDING"),
        }
        for item in prepared
    ]
    if dry_run:
        return {"ok": True, "dry_run": True, "packages": results, "warnings": []}

    active = [item for item in prepared if not item.no_op]
    stage_parent: Path | None = None
    manifest_transaction: ManifestTransaction | None = None
    try:
        if prepared:
            target_parents = {item.target.parent for item in prepared}
            if len(target_parents) != 1:
                raise InstallError("all suite package targets must share one parent directory")
            target_parent = next(iter(target_parents))
            target_parent.mkdir(parents=True, exist_ok=True)
            stage_parent = target_parent / f".install-stage-{uuid.uuid4().hex}"
            stage_parent.mkdir()
        for item in prepared:
            assert stage_parent is not None
            _copy_to_stage(item, stage_parent)
        for item in prepared:
            assert stage_parent is not None
            _validate_stage(item, manifest_path, packages, stage_parent)

        switched: list[PreparedPackage] = []
        for item in active:
            assert item.stage is not None
            if item.target.is_symlink():
                raise InstallError(f"refusing to replace symlink target: {item.target}")
            if item.target.exists() and not item.target.is_dir():
                raise InstallError(f"target exists and is not a directory: {item.target}")
            item.target_was_present = item.target.exists()
            item.backup = item.target.parent / f".{item.target.name}.backup-{uuid.uuid4().hex}"
            switched.append(item)
            if item.target_was_present:
                os.replace(item.target, item.backup)
            os.replace(item.stage, item.target)
            item.switched = True

        assert stage_parent is not None
        manifest_transaction = _switch_installed_manifest(manifest, stage_parent.parent)

        warnings: list[str] = []
        for item in switched:
            if item.backup is not None and item.backup.exists():
                try:
                    _remove_tree(item.backup)
                except (OSError, InstallError) as exc:
                    warnings.append(f"backup retained for {item.package.get('name')}: {exc}")
        if manifest_transaction.backup is not None and manifest_transaction.backup.exists():
            try:
                manifest_transaction.backup.unlink()
            except OSError as exc:
                warnings.append(f"install metadata backup retained: {exc}")
        for item in prepared:
            for result in results:
                if result["name"] == item.package["name"]:
                    if item.no_op:
                        result["status"] = "NO_OP"
                    elif item.target_was_present:
                        result["status"] = "UPGRADED"
                    else:
                        result["status"] = "INSTALLED"
        return {"ok": True, "dry_run": False, "packages": results, "warnings": warnings}
    except Exception as exc:
        rollback_errors = _rollback_installed_manifest(manifest_transaction) + _rollback(active)
        message = str(exc)
        if rollback_errors:
            message += "; " + "; ".join(rollback_errors)
        raise InstallError(message) from exc
    finally:
        if manifest_transaction is not None and manifest_transaction.temp.exists():
            try:
                manifest_transaction.temp.unlink()
            except OSError:
                pass
        if stage_parent is not None and stage_parent.exists():
            try:
                _remove_tree(stage_parent)
            except (OSError, InstallError):
                pass


def _human(report: Mapping[str, Any]) -> str:
    lines = ["INSTALL_OK" if report.get("ok") else "INSTALL_FAILED"]
    for item in report.get("packages", []):
        lines.append(
            f"- {item['name']} {item.get('version')}: {item['status']} -> {item['target']} "
            f"({item['file_count']} files)"
        )
    for warning in report.get("warnings", []):
        lines.append(f"Warning: {warning}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument(
        "--codex-home",
        type=Path,
        default=Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")),
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--package", action="append", dest="packages", help="Install only this package")
    parser.add_argument("--format", choices=("human", "json"), default="human")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = install(args.manifest, args.codex_home, args.dry_run, args.packages)
        return_code = 0
    except InstallError as exc:
        report = {"ok": False, "packages": [], "warnings": [], "error": str(exc)}
        return_code = 1
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(_human(report))
        if not report.get("ok"):
            print(f"Error: {report.get('error')}", file=sys.stderr)
    return return_code


if __name__ == "__main__":
    raise SystemExit(main())
