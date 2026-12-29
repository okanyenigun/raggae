"""Fixtures shared by the normalization tests."""

import subprocess
from pathlib import Path

import pytest

from raggae.documents.normalization.format_conversion import pandoc


@pytest.fixture
def fake_native_tools(monkeypatch):
    """Exercise converter call boundaries without launching external programs."""
    calls = []
    monkeypatch.setattr(pandoc.shutil, "which", lambda name: f"/fake/bin/{name}")

    def run(arguments, **settings):
        calls.append((arguments, settings))
        if "--to=html5" in arguments:
            destination = Path(next(value.removeprefix("--output=") for value in arguments if value.startswith("--output=")))
            destination.write_bytes(b"<!DOCTYPE html><html><body>converted</body></html>")
        else:
            assert "--convert-to" in arguments
            directory = Path(arguments[arguments.index("--outdir") + 1])
            (directory / "source.pdf").write_bytes(b"%PDF-1.7\nmock native output\n%%EOF\n")
        return subprocess.CompletedProcess(arguments, 0)

    # Both converter modules use the same standard-library subprocess/shutil modules.
    monkeypatch.setattr(pandoc.subprocess, "run", run)
    return calls
