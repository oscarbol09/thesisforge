"""Static asset resolution that does not depend on the current working directory.

Wheels ship ``gui/`` and ``assets/`` inside the ``thesisforge`` package, PyInstaller
bundles copy them next to ``sys._MEIPASS``, and source checkouts keep them at the
repository root. A single lookup order covers all three layouts.
"""

from __future__ import annotations

import importlib.resources
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

PACKAGE_NAME = "thesisforge"


def _frozen_root() -> Path | None:
    """Return the PyInstaller extraction directory when the process is frozen."""
    if not getattr(sys, "frozen", False):
        return None
    bundle = getattr(sys, "_MEIPASS", None)
    return Path(bundle) if bundle else None


def _bundled_root() -> Path | None:
    """Return the installed package directory when it maps to a real directory."""
    try:
        package = importlib.resources.files(PACKAGE_NAME)
    except (ImportError, TypeError):
        return None
    if isinstance(package, Path):
        return package
    return None


def _source_root() -> Path:
    """Return the repository root when this module runs from a source checkout."""
    return Path(__file__).resolve().parents[2]


def _search_roots() -> Iterator[Path]:
    roots = (_frozen_root(), _bundled_root(), _source_root(), Path.cwd())
    for root in roots:
        if root is not None:
            yield root


def resolve_static_dir(name: str) -> Path | None:
    """Locate a static directory in frozen, installed, source or CWD layouts.

    Resolution order:

    1. ``sys._MEIPASS`` when a PyInstaller binary is frozen.
    2. The installed package, where hatchling ``force-include`` places ``gui/``
       and ``assets/`` inside the wheel.
    3. The repository checkout that contains this module (development mode).
    4. The current working directory, kept for Docker images and custom layouts.

    Absolute paths are returned as-is when they exist. Relative values such as
    ``settings.gui_dir`` ("gui" by default) are searched against every root.
    """
    configured = Path(name)
    if configured.is_absolute():
        return configured if configured.is_dir() else None
    for root in _search_roots():
        candidate = root / configured
        if candidate.is_dir():
            return candidate
    return None
