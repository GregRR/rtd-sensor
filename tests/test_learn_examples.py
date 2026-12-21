# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Run the Python examples in each Learn page as one ordered session."""

from collections.abc import Iterator
from pathlib import Path
from textwrap import dedent

import pytest

_LEARN = Path(__file__).resolve().parents[1] / "learn"


def _python_blocks(page: Path) -> Iterator[tuple[int, str]]:
    """Read Learn's triple-backtick fences, preserving Markdown line numbers."""
    lines = page.read_text(encoding="utf-8").splitlines()
    start = 0
    for number, line in enumerate(lines, 1):
        marker = line.strip()
        if not start:
            if marker.startswith("```"):
                start = number
                language = marker[3:].strip().partition(" ")[0]
        elif marker == "```":
            if language == "python":
                code = dedent("\n".join(lines[start : number - 1]))
                if not code.strip():
                    raise ValueError(f"{page}:{start}: empty Python example")
                yield start, code
            start = 0
    if start:
        raise ValueError(f"{page}:{start}: unclosed code fence")


def _run_examples(page: Path, blocks: tuple[tuple[int, str], ...]) -> None:
    namespace: dict[str, object] = {"__name__": "__main__"}
    for line, code in blocks:
        # Compile separately so an incomplete snippet cannot absorb the next one.
        compiled = compile("\n" * line + code, str(page), "exec", dont_inherit=True)
        exec(compiled, namespace)


_PAGES = {
    page: blocks
    for page in sorted(_LEARN.rglob("*.md"))
    if (blocks := tuple(_python_blocks(page)))
}
if not _PAGES:
    raise RuntimeError(f"No Python examples found in {_LEARN}")


@pytest.mark.parametrize(
    "page", _PAGES, ids=[str(p.relative_to(_LEARN)) for p in _PAGES]
)
def test_learn_page(
    page: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    # The Playground walkthrough imports the download beside its page.
    monkeypatch.syspath_prepend(str(page.parent))
    _run_examples(page, _PAGES[page])


def test_pages_share_setup_only_within_one_page(tmp_path: Path) -> None:
    page = tmp_path / "example.md"
    page.write_text(
        "```text\nnot executable\n```\n"
        "```python\nvalue = 42\n```\n"
        "```python\nassert value == 42\n```\n",
        encoding="utf-8",
    )
    blocks = tuple(_python_blocks(page))
    assert [line for line, _ in blocks] == [4, 7]
    _run_examples(page, blocks)
    with pytest.raises(NameError, match="value"):
        _run_examples(page, blocks[1:])


@pytest.mark.parametrize("source", ["```python\npass\n", "```python\n\n```"])
def test_malformed_fences_fail(tmp_path: Path, source: str) -> None:
    page = tmp_path / "broken.md"
    page.write_text(source, encoding="utf-8")
    with pytest.raises(ValueError, match="broken.md:1:"):
        tuple(_python_blocks(page))


def test_invalid_python_reports_markdown_location(tmp_path: Path) -> None:
    page = tmp_path / "broken.md"
    page.write_text("# Heading\n\n```python\nvalue =\n```", encoding="utf-8")
    with pytest.raises(SyntaxError) as caught:
        _run_examples(page, tuple(_python_blocks(page)))
    assert caught.value.filename == str(page)
    assert caught.value.lineno == 4
