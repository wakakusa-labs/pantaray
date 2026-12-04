import pytest

from pantaray_agents.dependencies import (
    _get_current_settings,
)
from pantaray_agents.settings_loader import (
    LOCAL_RUNTIME_SETTINGS_MODULE,
    clear_active_settings_module,
    register_active_settings_module,
)


def test_get_current_settings_loads_local_runtime_config_without_alias_import_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    clear_active_settings_module()
    register_active_settings_module(LOCAL_RUNTIME_SETTINGS_MODULE)

    settings = _get_current_settings()

    assert settings["mode"] == "local_runtime"
    assert "supabase_auth_key" not in settings
