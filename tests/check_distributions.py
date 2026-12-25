# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Check both built distributions as installed runtime and static consumers."""

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

_TESTS = Path(__file__).resolve().parent
_MARKER = "rtd_sensor/py.typed"


def _artifacts(directory: Path) -> tuple[Path, Path]:
    wheels = list(directory.glob("*.whl"))
    sources = list(directory.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sources) != 1:
        raise SystemExit(f"Expected exactly one wheel and one sdist in {directory}")
    wheel, source = wheels[0], sources[0]
    with zipfile.ZipFile(wheel) as archive:
        if archive.namelist().count(_MARKER) != 1:
            raise SystemExit(f"Expected one {_MARKER} in {wheel}")
    source_marker = f"{source.name.removesuffix('.tar.gz')}/src/{_MARKER}"
    with tarfile.open(source) as sdist:
        markers = [entry for entry in sdist if entry.name == source_marker]
        if len(markers) != 1 or not markers[0].isfile():
            raise SystemExit(f"Expected one regular {source_marker} in {source}")
    return wheel, source


def _check_installation(artifact: Path, version: str, work: Path, tag: str) -> None:
    print(f"Checking {artifact.name} on Python {version}", flush=True)
    venv = work / "venv"
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run(["uv", "venv", "--python", version, venv], cwd=work, check=True)
    subprocess.run(
        ["uv", "pip", "install", "--python", python, artifact], cwd=work, check=True
    )
    subprocess.run(
        [python, "-I", _TESTS / "test_release_smoke.py"],
        cwd=work,
        env={**os.environ, "RELEASE_TAG": tag, "SMOKE_PYTHON_VERSION": version},
        check=True,
    )

    # Keep the checker in the locked dev environment. Resolve imports using
    # only the consumer's interpreter, away from the checkout and its config.
    consumer = shutil.copy(_TESTS / "typing_consumer.py", work)
    config = work / "mypy.ini"
    config.write_text("[mypy]\n", encoding="utf-8")
    env = os.environ.copy()
    env.pop("MYPYPATH", None)
    env.pop("PYTHONPATH", None)
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "mypy",
            "--config-file",
            config,
            "--python-executable",
            python,
            "--python-version",
            version,
            "--strict",
            "--disallow-any-expr",
            "--no-incremental",
            consumer,
        ],
        cwd=work,
        env=env,
        check=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("versions", nargs="+", metavar="X.Y")
    args = parser.parse_args()
    with (_TESTS.parent / "pyproject.toml").open("rb") as project:
        version = tomllib.load(project)["project"]["version"]
    tag = os.environ.get("RELEASE_TAG", f"v{version}")
    for artifact in _artifacts(args.directory.resolve()):
        for target in args.versions:
            with tempfile.TemporaryDirectory() as directory:
                _check_installation(artifact, target, Path(directory), tag)


if __name__ == "__main__":
    main()
