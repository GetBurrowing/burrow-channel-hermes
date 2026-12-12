"""The plugin must not import any path Hermes lists as removed.

From 2026-09-14 Hermes's loader refuses a plugin whose source imports a name
from a pre-decomposition module path (hermes_cli/plugins_loader.py
``_load_plugin_scoped`` -> hermes_cli/plugin_compat.py ``disable_reason``).
The refusal is the whole plugin, not one call site: v0.5.0 imported
``gateway.status.is_gateway_running`` lazily, inside one migration helper, and
the gateway still came up with "No messaging platforms enabled".

tests/test_plugin_load.py did not catch that because it calls
``_load_directory_module`` directly, which skips the compat gate. These tests
run Hermes's OWN scanner and gate, from the checkout CI pins, over this
repository exactly as the loader does (tests/ excluded by the scanner itself),
with a positive control so an empty manifest or a scanner that no longer
matches cannot pass them silently.

hermes-agent 1.0 removed the compat layer: ``plugin_compat`` is three inert
stubs and the old paths are simply gone, so a removed import is an ImportError
when the line runs (a lazy one only when it is called). There the same
property is checked with Hermes's own import parser,
``plugin_validate_private_imports.hermes_import_sites`` (what ``hermes plugins
validate`` uses; it finds lazy imports too): every Hermes import the plugin
makes must resolve in the pinned checkout. The positive control is the same
copy of v0.5.0's lazy import, which must be flagged.
"""

import datetime
import importlib
from pathlib import Path

import pytest

try:
    from hermes_cli import plugin_compat
    from hermes_cli.plugins_manifest import parse_manifest_file
except ImportError as exc:  # pragma: no cover - a message, not a skip
    raise ImportError("set HERMES_AGENT_SRC to a hermes-agent checkout") from exc

# The API present decides the branch; never a version string.
HAS_COMPAT_GATE = hasattr(plugin_compat, "COMPAT_REMOVAL_DATE")
if HAS_COMPAT_GATE:
    hermes_import_sites = None
else:
    from hermes_cli.plugin_validate_private_imports import hermes_import_sites

compat_gate = pytest.mark.skipif(
    not HAS_COMPAT_GATE, reason="hermes-agent 1.0 removed the plugin compat gate"
)
no_compat_gate = pytest.mark.skipif(
    HAS_COMPAT_GATE, reason="hermes-agent < 1.0: the compat gate tests cover this"
)

ROOT = Path(__file__).resolve().parent.parent
# A day the removal is in effect, so disable_reason() answers as it does now.
AFTER_REMOVAL = (
    plugin_compat.COMPAT_REMOVAL_DATE + datetime.timedelta(days=1) if HAS_COMPAT_GATE else None
)


@pytest.fixture
def manifest():
    entries = plugin_compat.load_manifest()
    # The checkout must still carry the compat manifest, or every scan below
    # is vacuously empty. When Hermes reverts the layer this fails on purpose:
    # pin a checkout that still has compat_manifest.json, or replace these
    # tests with a scan against the revert's own list.
    assert "is_gateway_running" in entries.get("gateway.status", {})
    return entries


@compat_gate
def test_the_plugin_imports_no_path_hermes_removed(manifest):
    hits = plugin_compat.scan_plugin(ROOT, manifest)
    assert hits == [], "\n".join(f"{h.file}:{h.line} {h.old} -> {h.new}" for h in hits)


@compat_gate
def test_hermes_would_load_the_plugin_after_the_removal_date(manifest, monkeypatch, tmp_path):
    # An empty HERMES_HOME: no config.yaml, so allow_deprecated_imports is off.
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    assert plugin_compat.allow_deprecated_imports() is False
    plugin = parse_manifest_file(ROOT / "plugin.yaml", ROOT, "user", "")
    assert plugin_compat.disable_reason(plugin, today=AFTER_REMOVAL) is None


@compat_gate
def test_the_scan_fires_on_the_import_v050_shipped(manifest, monkeypatch, tmp_path):
    """Positive control: a copy of v0.5.0's lazy import, inside a function,
    in a subpackage, is flagged by the same scanner and disables the plugin
    through the same gate."""
    (tmp_path / "plugin.yaml").write_text((ROOT / "plugin.yaml").read_text())
    pkg = tmp_path / "hermes_burrow_channel"
    pkg.mkdir()
    (pkg / "platform_rename.py").write_text(
        "def gateway_running(home):\n"
        "    from gateway.status import is_gateway_running\n"
        "    return is_gateway_running(home / 'gateway.pid', cleanup_stale=False)\n"
    )
    hits = plugin_compat.scan_plugin(tmp_path, manifest)
    assert [(h.file, h.line, h.old) for h in hits] == [
        ("hermes_burrow_channel/platform_rename.py", 2, "gateway.status.is_gateway_running")
    ]
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    plugin = parse_manifest_file(tmp_path / "plugin.yaml", tmp_path, "user", "")
    reason = plugin_compat.disable_reason(plugin, today=AFTER_REMOVAL)
    assert reason is not None and "1 import path(s) removed" in reason


# ── hermes-agent 1.0: no compat gate; every Hermes import must resolve ──────


def _resolves(site) -> bool:
    try:
        module = importlib.import_module(site.module)
    except ImportError:
        return False
    if not site.name or hasattr(module, site.name):
        return True
    try:
        importlib.import_module(f"{site.module}.{site.name}")
    except ImportError:
        return False
    return True


def _runs(branch) -> bool:
    """A try-block branch runs when each of its imports resolves and each try
    nested in it has some branch that runs."""
    return all(_resolves(s) for s in branch.sites) and all(
        any(_runs(b) for b in choice.branches) for choice in branch.choices
    )


def _unresolved(plugin_dir: Path) -> list[str]:
    found = hermes_import_sites(plugin_dir)
    bad = [s for s in found.plain if not _resolves(s)]
    for choice in found.choices:
        if not any(_runs(b) for b in choice.branches):
            bad += [s for b in choice.branches for s in b.sites if not _resolves(s)]
    return [f"{s.rel}:{s.line} {s.module}.{s.name}" if s.name else s.module for s in bad]


@no_compat_gate
def test_the_compat_layer_is_gone_so_nothing_gates_the_load():
    """Why this branch exists: 1.0 reports nothing and gates nothing."""
    assert plugin_compat.compat_report() == {}
    assert plugin_compat.removal_in_effect() is True


@no_compat_gate
def test_every_hermes_import_the_plugin_makes_resolves():
    sites = hermes_import_sites(ROOT)
    # Positive control on the parser: it sees the adapter's core imports.
    assert any(s.module == "gateway.platforms.base" for s in sites.plain)
    assert _unresolved(ROOT) == []


@no_compat_gate
def test_the_import_v050_shipped_does_not_resolve(tmp_path):
    """Positive control: a copy of v0.5.0's lazy import, inside a function, in
    a subpackage, is found by Hermes's parser and does not resolve."""
    (tmp_path / "plugin.yaml").write_text((ROOT / "plugin.yaml").read_text())
    pkg = tmp_path / "hermes_burrow_channel"
    pkg.mkdir()
    (pkg / "platform_rename.py").write_text(
        "def gateway_running(home):\n"
        "    from gateway.status import is_gateway_running\n"
        "    return is_gateway_running(home / 'gateway.pid', cleanup_stale=False)\n"
    )
    assert _unresolved(tmp_path) == [
        "hermes_burrow_channel/platform_rename.py:2 gateway.status.is_gateway_running"
    ]
