"""PLUGINS_ENABLED / PLUGINS_DISABLED decide which plugins load."""

import plugins


def test_everything_loads_by_default(monkeypatch):
    monkeypatch.delenv("PLUGINS_ENABLED", raising=False)
    monkeypatch.delenv("PLUGINS_DISABLED", raising=False)
    assert plugins.is_plugin_enabled("soc2")
    assert plugins.is_plugin_enabled("argocd")


def test_disabled_list_skips_named_plugins(monkeypatch):
    monkeypatch.delenv("PLUGINS_ENABLED", raising=False)
    monkeypatch.setenv("PLUGINS_DISABLED", "soc2, argocd")
    assert not plugins.is_plugin_enabled("soc2")
    assert not plugins.is_plugin_enabled("argocd")
    assert plugins.is_plugin_enabled("fluxcd")


def test_enabled_list_is_an_allowlist(monkeypatch):
    monkeypatch.setenv("PLUGINS_ENABLED", "soc2")
    monkeypatch.delenv("PLUGINS_DISABLED", raising=False)
    assert plugins.is_plugin_enabled("soc2")
    assert not plugins.is_plugin_enabled("argocd")


def test_disabled_wins_over_enabled(monkeypatch):
    monkeypatch.setenv("PLUGINS_ENABLED", "soc2,argocd")
    monkeypatch.setenv("PLUGINS_DISABLED", "soc2")
    assert not plugins.is_plugin_enabled("soc2")
    assert plugins.is_plugin_enabled("argocd")


def test_discovery_skips_disabled_without_importing(monkeypatch, tmp_path):
    # A plugin whose module would fail to import: skipping it must not try.
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "plugin.py").write_text("raise ImportError('should not be imported')\n")
    monkeypatch.setenv("PLUGINS_DISABLED", "broken")
    monkeypatch.delenv("PLUGINS_ENABLED", raising=False)

    plugins.discover_plugins(plugins_dir=str(tmp_path), strict=False)

    assert plugins.disabled_plugins == ["broken"]
    assert "broken" not in plugins.discovery_failures
