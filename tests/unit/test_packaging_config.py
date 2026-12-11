"""Contract tests for distribution packaging metadata."""

import tomllib
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _wheel_force_include() -> dict[str, str]:
    with (PROJECT_ROOT / "pyproject.toml").open("rb") as handle:
        wheel = tomllib.load(handle)["tool"]["hatch"]["build"]["targets"]["wheel"]
    return dict(wheel["force-include"])


def test_wheel_force_includes_static_directories() -> None:
    """Verify gui/ and assets/ ship inside the installed thesisforge package."""
    force_include = _wheel_force_include()

    assert force_include["gui"] == "thesisforge/gui"
    assert force_include["assets"] == "thesisforge/assets"


def test_wheel_force_include_sources_exist() -> None:
    """Verify the force-include inputs exist at the repository root."""
    for directory, marker in (("gui", "index.html"), ("assets", "favicon.ico")):
        assert (PROJECT_ROOT / directory / marker).is_file()
