"""Unit tests for static asset resolution across packaging layouts."""

import importlib.resources
import sys
from pathlib import Path

import pytest

from thesisforge.resources import resolve_static_dir


def test_absolute_path_is_returned_when_directory_exists(tmp_path: Path) -> None:
    """Verify absolute configured paths bypass the search roots."""
    custom_dir = tmp_path / "custom-gui"
    custom_dir.mkdir()

    assert resolve_static_dir(str(custom_dir)) == custom_dir
    assert resolve_static_dir(str(tmp_path / "missing")) is None


def test_relative_directory_falls_back_to_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify a directory that only exists in the CWD is still found."""
    static_dir = tmp_path / "tenant-static"
    static_dir.mkdir()
    monkeypatch.chdir(tmp_path)

    assert resolve_static_dir("tenant-static") == static_dir


def test_missing_directory_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify unknown directories do not resolve to a false positive."""
    monkeypatch.chdir(tmp_path)

    assert resolve_static_dir("definitely-not-a-static-dir") is None


def test_frozen_bundle_wins_over_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify PyInstaller extraction directories take precedence when frozen."""
    bundle_gui = tmp_path / "bundle" / "gui"
    bundle_gui.mkdir(parents=True)
    (tmp_path / "gui").mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "bundle"), raising=False)
    monkeypatch.chdir(tmp_path)

    assert resolve_static_dir("gui") == bundle_gui


def test_installed_package_wins_over_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify wheel-bundled assets resolve before the working directory."""
    package_gui = tmp_path / "site-packages" / "thesisforge" / "gui"
    package_gui.mkdir(parents=True)
    (tmp_path / "gui").mkdir()
    monkeypatch.setattr(importlib.resources, "files", lambda _package: package_gui.parent)
    monkeypatch.chdir(tmp_path)

    assert resolve_static_dir("gui") == package_gui
