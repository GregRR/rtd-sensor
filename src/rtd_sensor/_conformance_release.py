# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Build and verify deterministic conformance release bundles."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from . import _conformance_artifacts

_BUNDLE_PREFIX = "rtd-sensor-conformance"
_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)


_MANIFEST_FILENAME = _conformance_artifacts._MANIFEST_FILENAME
_MANIFEST_KEYS = frozenset(
    {
        "artifact_type",
        "format_version",
        "contract_version",
        "contract_status",
        "rtd_sensor_version",
        "files",
    }
)
_ENTRY_KEYS = frozenset({"path", "sha256", "size_bytes"})
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
_PATH_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._/-]*\.json")


@dataclass(frozen=True)
class _VerifiedReleaseTree:
    errors: tuple[str, ...]
    manifest: dict[str, Any] | None = None
    manifest_bytes: bytes = b""
    payloads: tuple[tuple[str, bytes], ...] = ()


def _read_contained(conformance_dir: Path, relative_path: str) -> bytes:
    path = _conformance_artifacts._contained_regular_file(
        conformance_dir, relative_path
    )
    return path.read_bytes()


def _is_json_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _manifest_metadata_errors(manifest: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    missing = sorted(_MANIFEST_KEYS - manifest.keys())
    if missing:
        errors.append(f"manifest is missing required fields: {', '.join(missing)}")
    unexpected = sorted(str(key) for key in manifest.keys() - _MANIFEST_KEYS)
    if unexpected:
        errors.append(f"manifest contains unexpected fields: {', '.join(unexpected)}")
    if manifest.get("artifact_type") != "conformance_manifest":
        errors.append("manifest artifact_type must be conformance_manifest")
    format_version = manifest.get("format_version")
    if (
        not _is_json_integer(format_version)
        or format_version != _conformance_artifacts._FORMAT_VERSION
    ):
        errors.append("manifest format_version does not match the implementation")
    if manifest.get("rtd_sensor_version") != _conformance_artifacts._project_version():
        errors.append("manifest rtd_sensor_version does not match the project version")
    contract_version = manifest.get("contract_version")
    if (
        not _is_json_integer(contract_version)
        or contract_version != _conformance_artifacts._CONTRACT_VERSION
    ):
        errors.append("manifest contract_version does not match the implementation")
    if manifest.get("contract_status") != _conformance_artifacts._CONTRACT_STATUS:
        errors.append("manifest contract_status does not match the implementation")
    return errors


def _verify_release_tree(conformance_dir: Path) -> _VerifiedReleaseTree:
    """Verify the release tree and return the exact bytes that were checked."""
    try:
        manifest_bytes = _read_contained(conformance_dir, _MANIFEST_FILENAME)
    except FileNotFoundError:
        return _VerifiedReleaseTree(("manifest file is missing: manifest.json",))
    except (OSError, ValueError) as exc:
        return _VerifiedReleaseTree((f"manifest cannot be read: {exc}",))
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return _VerifiedReleaseTree((f"manifest is not valid JSON: {exc}",))
    if not isinstance(manifest, dict):
        return _VerifiedReleaseTree(("Conformance manifest must be a JSON object",))

    errors = _manifest_metadata_errors(manifest)
    files = manifest.get("files")
    if not isinstance(files, list):
        errors.append("Conformance manifest files must be a JSON array")
        return _VerifiedReleaseTree(tuple(errors))
    if not files:
        errors.append("Conformance manifest files must not be empty")

    payloads: list[tuple[str, bytes]] = []
    seen_paths: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict):
            errors.append("Conformance manifest file entries must be objects")
            continue
        relative_path = entry.get("path")
        if not isinstance(relative_path, str):
            errors.append("manifest contains a file entry without a string path")
            continue
        if entry.keys() != _ENTRY_KEYS:
            errors.append(f"manifest entry has invalid fields: {relative_path}")
            continue
        normalized_path = PurePosixPath(relative_path)
        if (
            normalized_path.is_absolute()
            or ".." in normalized_path.parts
            or normalized_path.as_posix() != relative_path
            or _PATH_PATTERN.fullmatch(relative_path) is None
        ):
            errors.append(f"manifest contains unsafe path: {relative_path}")
            continue
        if relative_path == _MANIFEST_FILENAME:
            errors.append("manifest must not list itself")
            continue
        if relative_path in seen_paths:
            errors.append(f"manifest contains duplicate path: {relative_path}")
            continue
        seen_paths.add(relative_path)

        expected_sha256 = entry["sha256"]
        expected_size = entry["size_bytes"]
        if (
            not isinstance(expected_sha256, str)
            or _SHA256_PATTERN.fullmatch(expected_sha256) is None
        ):
            errors.append(f"manifest entry has invalid sha256: {relative_path}")
            continue
        if not _is_json_integer(expected_size) or expected_size < 1:
            errors.append(f"manifest entry has invalid size_bytes: {relative_path}")
            continue

        try:
            content = _read_contained(conformance_dir, relative_path)
        except FileNotFoundError:
            errors.append(f"manifest file is missing: {relative_path}")
            continue
        except (OSError, ValueError) as exc:
            errors.append(f"manifest file cannot be read safely: {exc}")
            continue

        if len(content) != expected_size:
            errors.append(f"manifest size mismatch: {relative_path}")
        if hashlib.sha256(content).hexdigest() != expected_sha256:
            errors.append(f"manifest sha256 mismatch: {relative_path}")
        payloads.append((relative_path, content))

    required_paths = _conformance_artifacts.release_payload_paths()
    unlisted_required = required_paths - seen_paths
    for relative_path in sorted(unlisted_required):
        errors.append(f"manifest does not list required file: {relative_path}")
    for relative_path in sorted(seen_paths - required_paths):
        errors.append(f"manifest lists unexpected file: {relative_path}")
    try:
        tree_paths = set(
            _conformance_artifacts._release_tree_json_paths(conformance_dir)
        )
    except (OSError, ValueError) as exc:
        errors.append(f"release tree cannot be scanned safely: {exc}")
    else:
        # Reading each listed file above already reports missing files. Check
        # the remaining required paths even if the manifest omitted them too.
        for relative_path in sorted(unlisted_required - tree_paths):
            errors.append(f"release tree is missing required file: {relative_path}")
        for relative_path in sorted(tree_paths - seen_paths):
            errors.append(f"release tree contains unlisted file: {relative_path}")

    if errors:
        return _VerifiedReleaseTree(tuple(errors))
    return _VerifiedReleaseTree(
        (),
        manifest=manifest,
        manifest_bytes=manifest_bytes,
        payloads=tuple(payloads),
    )


def release_tree_errors(conformance_dir: Path) -> tuple[str, ...]:
    """Return integrity errors for the committed machine-readable release tree."""
    return _verify_release_tree(conformance_dir).errors


def _bundle_filename(manifest: dict[str, Any]) -> str:
    contract_version = manifest["contract_version"]
    package_version = manifest["rtd_sensor_version"]
    return f"{_BUNDLE_PREFIX}-v{contract_version}-{package_version}.zip"


def _zip_info(archive_path: str) -> ZipInfo:
    info = ZipInfo(archive_path, date_time=_ZIP_TIMESTAMP)
    info.compress_type = ZIP_STORED
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    return info


def build_release_bundle(conformance_dir: Path, output_dir: Path) -> tuple[Path, Path]:
    """Build a deterministic ZIP and SHA-256 sidecar for conformance v1."""
    verified = _verify_release_tree(conformance_dir)
    if verified.errors:
        raise ValueError("; ".join(verified.errors))
    assert verified.manifest is not None

    bundle_name = _bundle_filename(verified.manifest)
    bundle_root = bundle_name.removesuffix(".zip")

    output_dir.mkdir(parents=True, exist_ok=True)
    bundle_path = output_dir / bundle_name
    with ZipFile(bundle_path, mode="w", compression=ZIP_STORED) as archive:
        archive.writestr(
            _zip_info(f"{bundle_root}/{_MANIFEST_FILENAME}"),
            verified.manifest_bytes,
        )
        for relative_path, content in verified.payloads:
            archive.writestr(_zip_info(f"{bundle_root}/{relative_path}"), content)

    digest = hashlib.sha256(bundle_path.read_bytes()).hexdigest()
    checksum_path = output_dir / f"{bundle_name}.sha256"
    checksum_path.write_text(
        f"{digest}  {bundle_name}\n",
        encoding="utf-8",
        newline="\n",
    )
    return bundle_path, checksum_path


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify or build the rtd-sensor conformance release bundle."
    )
    parser.add_argument(
        "--conformance-dir",
        type=Path,
        default=Path("conformance/v1"),
        help="Directory containing the committed conformance-v1 tree.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("dist"),
        help="Directory for the release ZIP and SHA-256 sidecar.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify manifest integrity without building release assets.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run release-tree verification or deterministic bundle creation."""
    arguments = _parser().parse_args(argv)
    errors = release_tree_errors(arguments.conformance_dir)
    if errors:
        for error in errors:
            print(error)
        return 1
    if arguments.check:
        return 0

    bundle_path, checksum_path = build_release_bundle(
        arguments.conformance_dir,
        arguments.output_dir,
    )
    print(bundle_path)
    print(checksum_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
