# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from shutil import copytree
from typing import Any
from zipfile import ZipFile

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from rtd_sensor import (
    _conformance_artifacts,
    _conformance_fixtures,
    _conformance_release,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CONFORMANCE_DIR = _REPO_ROOT / "conformance" / "v1"
_SCHEMA_DIR = _CONFORMANCE_DIR / "schemas"
_EXAMPLE_DIR = _CONFORMANCE_DIR / "examples"
_STATIC_PATHS = frozenset(
    path.relative_to(_CONFORMANCE_DIR).as_posix()
    for directory in (_SCHEMA_DIR, _EXAMPLE_DIR)
    for path in directory.glob("*.json")
)


def _load_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        document = json.load(handle)
    assert isinstance(document, dict)
    return document


def test_release_manifest_is_valid_and_records_stable_contract_status() -> None:
    schema = _load_json(_SCHEMA_DIR / "conformance-manifest.schema.json")
    manifest = _load_json(_CONFORMANCE_DIR / "manifest.json")

    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(manifest)
    assert manifest["contract_status"] == "stable"
    assert manifest["contract_version"] == 1
    assert manifest["rtd_sensor_version"] == _conformance_artifacts._project_version()


def test_release_manifest_covers_static_and_generated_machine_readable_files() -> None:
    manifest = _load_json(_CONFORMANCE_DIR / "manifest.json")
    entries = manifest["files"]
    assert isinstance(entries, list)
    manifest_paths = {entry["path"] for entry in entries}

    actual_paths = {
        path.relative_to(_CONFORMANCE_DIR).as_posix()
        for path in _CONFORMANCE_DIR.rglob("*.json")
        if path.name != "manifest.json"
    }
    assert (
        manifest_paths == actual_paths == _conformance_artifacts.release_payload_paths()
    )
    generated = _conformance_artifacts._generated_payload_filenames()
    assert len(_STATIC_PATHS) == 8
    assert len(generated) == 16
    assert generated.isdisjoint(_STATIC_PATHS)
    assert generated | _STATIC_PATHS == actual_paths
    assert _conformance_release.release_tree_errors(_CONFORMANCE_DIR) == ()


def test_release_tree_verification_detects_modified_file(tmp_path: Path) -> None:
    _conformance_artifacts.write_generated_artifacts(tmp_path)
    static_artifacts = _conformance_artifacts._static_release_json_artifacts()
    for relative_path, content in static_artifacts.items():
        path = tmp_path / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")

    assert _conformance_release.release_tree_errors(tmp_path) == ()
    model_path = tmp_path / "models.json"
    model_path.write_text("{}\n", encoding="utf-8")

    assert _conformance_release.release_tree_errors(tmp_path) == (
        "manifest size mismatch: models.json",
        "manifest sha256 mismatch: models.json",
    )


def test_release_tree_rejects_unsafe_manifest_path(tmp_path: Path) -> None:
    manifest = _load_json(_CONFORMANCE_DIR / "manifest.json")
    entries = manifest["files"]
    assert isinstance(entries, list)
    first_entry = entries[0]
    assert isinstance(first_entry, dict)
    first_entry["path"] = "../outside.json"
    (tmp_path / "manifest.json").write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )

    errors = _conformance_release.release_tree_errors(tmp_path)
    assert "manifest contains unsafe path: ../outside.json" in errors


def test_release_bundle_is_deterministic_and_matches_manifest(tmp_path: Path) -> None:
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    first_bundle, first_checksum = _conformance_release.build_release_bundle(
        _CONFORMANCE_DIR,
        first_dir,
    )
    second_bundle, second_checksum = _conformance_release.build_release_bundle(
        _CONFORMANCE_DIR,
        second_dir,
    )

    assert first_bundle.read_bytes() == second_bundle.read_bytes()
    assert first_checksum.read_text(encoding="utf-8") == second_checksum.read_text(
        encoding="utf-8"
    )

    digest = hashlib.sha256(first_bundle.read_bytes()).hexdigest()
    assert first_checksum.read_text(encoding="utf-8") == (
        f"{digest}  {first_bundle.name}\n"
    )

    manifest = _load_json(_CONFORMANCE_DIR / "manifest.json")
    entries = manifest["files"]
    assert isinstance(entries, list)
    expected_suffixes = {"manifest.json"}
    expected_suffixes.update(entry["path"] for entry in entries)
    bundle_root = first_bundle.name.removesuffix(".zip")

    with ZipFile(first_bundle) as archive:
        archived_suffixes = {
            name.removeprefix(f"{bundle_root}/") for name in archive.namelist()
        }
        assert archived_suffixes == expected_suffixes
        assert all(
            info.date_time == (1980, 1, 1, 0, 0, 0) for info in archive.infolist()
        )


def test_example_conformance_claim_validates() -> None:
    schema = _load_json(_SCHEMA_DIR / "conformance-claim.schema.json")
    example = _load_json(_EXAMPLE_DIR / "example-conformance-claim.json")

    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(example)


def test_characterized_r0_fixture_claim_can_use_binary32_profile() -> None:
    schema = _load_json(_SCHEMA_DIR / "conformance-claim.schema.json")
    claim = {
        "artifact_type": "conformance_claim",
        "format_version": 1,
        "contract_version": 1,
        "claims": [
            {
                "capability_id": "conversion.resistance_to_temperature",
                "fixture_ids": list(
                    _conformance_fixtures.CHARACTERIZED_R0_BINARY32_FIXTURE_IDS
                ),
                "acceptance_profile": "binary32_compatible",
            }
        ],
    }

    Draft202012Validator(schema).validate(claim)


@pytest.mark.parametrize(
    "fixture_id", ["custom_cvd_two_sided", "tabulated_uneven", "tabulated_two_points"]
)
def test_noncharacterized_fixture_claim_cannot_use_binary32_profile(
    fixture_id: str,
) -> None:
    schema = _load_json(_SCHEMA_DIR / "conformance-claim.schema.json")
    claim = {
        "artifact_type": "conformance_claim",
        "format_version": 1,
        "contract_version": 1,
        "claims": [
            {
                "capability_id": "conversion.temperature_to_resistance",
                "fixture_ids": [fixture_id],
                "acceptance_profile": "binary32_compatible",
            }
        ],
    }

    with pytest.raises(ValidationError):
        Draft202012Validator(schema).validate(claim)


def test_binary32_fixture_claim_schema_matches_characterized_fixture_ids() -> None:
    schema = _load_json(_SCHEMA_DIR / "conformance-claim.schema.json")
    fixture_branch = schema["$defs"]["claim"]["oneOf"][1]
    assert isinstance(fixture_branch, dict)
    then = fixture_branch["then"]
    assert isinstance(then, dict)
    properties = then["properties"]
    assert isinstance(properties, dict)
    fixture_ids = properties["fixture_ids"]
    assert isinstance(fixture_ids, dict)
    items = fixture_ids["items"]
    assert isinstance(items, dict)
    allowed = items["enum"]
    assert isinstance(allowed, list)

    assert tuple(allowed) == (
        _conformance_fixtures.CHARACTERIZED_R0_BINARY32_FIXTURE_IDS
    )


def _write_valid_release_tree(directory: Path) -> None:
    copytree(_CONFORMANCE_DIR, directory, dirs_exist_ok=True)


def _rewrite_manifest(directory: Path, manifest: dict[str, Any]) -> None:
    (directory / "manifest.json").write_text(
        _conformance_artifacts.render_json(manifest), encoding="utf-8", newline="\n"
    )


def _manifest_entry(path: str, content: bytes) -> dict[str, object]:
    return {
        "path": path,
        "sha256": hashlib.sha256(content).hexdigest(),
        "size_bytes": len(content),
    }


def _assert_bundle_refused(tree: Path, output: Path) -> None:
    with pytest.raises(ValueError):
        _conformance_release.build_release_bundle(tree, output)
    assert not output.exists() or not any(output.iterdir())


def test_release_tree_rejects_symlinked_payload_outside_tree(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    _write_valid_release_tree(tree)
    sentinel = b"private dummy bytes"
    outside = tmp_path / "outside.json"
    outside.write_bytes(sentinel)
    # Replace a legitimate payload with a symlink to external bytes and list
    # the external digest so hashing alone cannot detect the substitution.
    (tree / "models.json").unlink()
    (tree / "models.json").symlink_to(outside)
    manifest = _load_json(tree / "manifest.json")
    for entry in manifest["files"]:
        if entry["path"] == "models.json":
            entry.update(_manifest_entry("models.json", sentinel))
    _rewrite_manifest(tree, manifest)

    errors = _conformance_release.release_tree_errors(tree)
    assert any("symlink" in error for error in errors)
    _assert_bundle_refused(tree, tmp_path / "out")


def test_release_tree_rejects_symlinked_directory(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    _write_valid_release_tree(tree)
    outside_dir = tmp_path / "outside-schemas"
    (tree / "schemas").rename(outside_dir)
    (tree / "schemas").symlink_to(outside_dir, target_is_directory=True)

    errors = _conformance_release.release_tree_errors(tree)
    assert any("symlink" in error for error in errors)
    _assert_bundle_refused(tree, tmp_path / "out")


def test_release_tree_rejects_symlinked_manifest(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    _write_valid_release_tree(tree)
    outside = tmp_path / "manifest.json"
    (tree / "manifest.json").rename(outside)
    (tree / "manifest.json").symlink_to(outside)

    errors = _conformance_release.release_tree_errors(tree)
    assert len(errors) == 1
    assert "symlink" in errors[0]


def test_valid_release_tree_needs_no_reference_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = tmp_path / "tree"
    _write_valid_release_tree(tree)
    monkeypatch.setattr(
        _conformance_artifacts,
        "_repository_conformance_dir",
        lambda: tmp_path / "absent",
    )
    assert _conformance_release.release_tree_errors(tree) == ()
    bundle, _ = _conformance_release.build_release_bundle(tree, tmp_path / "out")
    with ZipFile(bundle) as archive:
        assert len(archive.namelist()) == 25


def _drop_entry(manifest: dict[str, Any], path: str) -> None:
    manifest["files"] = [entry for entry in manifest["files"] if entry["path"] != path]


@pytest.mark.parametrize("relative_path", sorted(_STATIC_PATHS))
def test_missing_static_file_and_matching_manifest_cannot_redefine_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    relative_path: str,
) -> None:
    tree = tmp_path / "tree"
    _write_valid_release_tree(tree)
    # The source checkout itself is incomplete. Simulate the exact manifest
    # that the old generator produced after the omission.
    monkeypatch.setattr(
        _conformance_artifacts, "_repository_conformance_dir", lambda: tree
    )
    (tree / relative_path).unlink()
    manifest = _load_json(tree / "manifest.json")
    _drop_entry(manifest, relative_path)
    _rewrite_manifest(tree, manifest)
    assert relative_path in _conformance_artifacts.release_payload_paths()
    errors = _conformance_release.release_tree_errors(tree)
    assert f"manifest does not list required file: {relative_path}" in errors
    assert f"release tree is missing required file: {relative_path}" in errors
    assert _conformance_release.main(["--check", "--conformance-dir", str(tree)]) == 1
    assert relative_path in capsys.readouterr().out
    _assert_bundle_refused(tree, tmp_path / "out")
    assert _conformance_artifacts.main(["--check", "--output-dir", str(tree)]) == 1
    assert relative_path in capsys.readouterr().out
    # Refuse regeneration before rewriting any existing generated content.
    (tree / "models.json").write_bytes(b"stale")
    assert _conformance_artifacts.main(["--output-dir", str(tree)]) == 1
    assert relative_path in capsys.readouterr().out
    assert (tree / "models.json").read_bytes() == b"stale"


def test_extra_json_cannot_be_adopted_as_static_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tree = tmp_path / "tree"
    _write_valid_release_tree(tree)
    monkeypatch.setattr(
        _conformance_artifacts, "_repository_conformance_dir", lambda: tree
    )
    extra = "vectors/obsolete.json"
    (tree / extra).write_bytes(b"{}\n")
    manifest = _load_json(tree / "manifest.json")
    manifest["files"].append(_manifest_entry(extra, b"{}\n"))
    _rewrite_manifest(tree, manifest)
    assert extra not in _conformance_artifacts.release_payload_paths()
    assert (
        f"manifest lists unexpected file: {extra}"
        in _conformance_release.release_tree_errors(tree)
    )
    _assert_bundle_refused(tree, tmp_path / "out")
    assert _conformance_artifacts.main(["--output-dir", str(tree)]) == 1
    assert extra in capsys.readouterr().out


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        ("empty_files", "files must not be empty"),
        ("drop_entry_keep_file", "manifest does not list required file: models.json"),
        ("drop_entry_and_file", "manifest does not list required file: models.json"),
        ("missing_format_version", "missing required fields: format_version"),
        ("wrong_format_version", "format_version does not match"),
        ("wrong_artifact_type", "artifact_type must be conformance_manifest"),
        ("unexpected_top_level", "unexpected fields: extra"),
        ("unexpected_entry", "manifest lists unexpected file: extra.json"),
        ("self_reference", "manifest must not list itself"),
        ("unlisted_tree_file", "release tree contains unlisted file: extra.json"),
        ("bad_sha256", "invalid sha256: models.json"),
        ("bool_size", "invalid size_bytes: models.json"),
        ("extra_entry_field", "invalid fields: models.json"),
    ],
)
def test_release_tree_rejects_incomplete_or_malformed_manifest(
    tmp_path: Path,
    mutation: str,
    expected_error: str,
) -> None:
    tree = tmp_path / "tree"
    _write_valid_release_tree(tree)
    manifest = _load_json(tree / "manifest.json")
    models_entry = next(e for e in manifest["files"] if e["path"] == "models.json")

    if mutation == "empty_files":
        manifest["files"] = []
    elif mutation == "drop_entry_keep_file":
        _drop_entry(manifest, "models.json")
    elif mutation == "drop_entry_and_file":
        _drop_entry(manifest, "models.json")
        (tree / "models.json").unlink()
    elif mutation == "missing_format_version":
        del manifest["format_version"]
    elif mutation == "wrong_format_version":
        manifest["format_version"] = 2
    elif mutation == "wrong_artifact_type":
        manifest["artifact_type"] = "something_else"
    elif mutation == "unexpected_top_level":
        manifest["extra"] = True
    elif mutation == "unexpected_entry":
        content = b"{}\n"
        (tree / "extra.json").write_bytes(content)
        manifest["files"].append(_manifest_entry("extra.json", content))
    elif mutation == "self_reference":
        manifest["files"].append(_manifest_entry("manifest.json", b"{}"))
    elif mutation == "unlisted_tree_file":
        (tree / "extra.json").write_bytes(b"{}\n")
    elif mutation == "bad_sha256":
        models_entry["sha256"] = "NOT-A-DIGEST"
    elif mutation == "bool_size":
        models_entry["size_bytes"] = True
    elif mutation == "extra_entry_field":
        models_entry["note"] = "x"
    else:  # pragma: no cover - guard against typos in the parameter list
        raise AssertionError(mutation)
    _rewrite_manifest(tree, manifest)

    errors = _conformance_release.release_tree_errors(tree)
    assert any(expected_error in error for error in errors), errors
    _assert_bundle_refused(tree, tmp_path / "out")
    assert _conformance_release.main(["--check", "--conformance-dir", str(tree)]) == 1


def test_release_tree_reports_malformed_manifest_json(tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text("{not json", encoding="utf-8")
    errors = _conformance_release.release_tree_errors(tmp_path)
    assert len(errors) == 1
    assert "not valid JSON" in errors[0]
