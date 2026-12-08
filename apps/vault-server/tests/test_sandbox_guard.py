import os
from types import SimpleNamespace

import pytest

from src import sandbox_guard
from src.sandbox_guard import PATH_SETTINGS, enforce, problems


def make_settings(base, **over):
    s = {name: base / "sbx" / name for name in PATH_SETTINGS}
    s["enable_calendar_sync"] = False
    s.update(over)
    return SimpleNamespace(**s)


@pytest.fixture
def live(tmp_path):
    root = tmp_path / "live"
    (root / "data").mkdir(parents=True)
    (root / "memory").mkdir(parents=True)
    return root


@pytest.fixture(autouse=True)
def audit_ok(monkeypatch, tmp_path):
    monkeypatch.setenv("MAZKIR_AUDIT_LOG_PATH", str(tmp_path / "sbx" / "audit.jsonl"))


def test_clean_settings_have_no_problems(tmp_path, live):
    assert problems(make_settings(tmp_path), live) == []


def test_live_settings_pass_outside_sandbox(tmp_path, live, monkeypatch):
    monkeypatch.delenv("MAZKIR_SANDBOX", raising=False)
    monkeypatch.setenv("MAZKIR_LIVE_ROOT", str(live))
    enforce(make_settings(tmp_path, enable_calendar_sync=True, vault_path=live / "memory"))


def test_enforce_raises_in_sandbox(tmp_path, live, monkeypatch):
    monkeypatch.setenv("MAZKIR_SANDBOX", "1")
    monkeypatch.setenv("MAZKIR_LIVE_ROOT", str(live))
    with pytest.raises(RuntimeError, match="ENABLE_CALENDAR_SYNC"):
        enforce(make_settings(tmp_path, enable_calendar_sync=True))


def test_enforce_passes_clean_sandbox(tmp_path, live, monkeypatch):
    monkeypatch.setenv("MAZKIR_SANDBOX", "1")
    monkeypatch.setenv("MAZKIR_LIVE_ROOT", str(live))
    enforce(make_settings(tmp_path))


def test_calendar_on_is_refused(tmp_path, live):
    out = problems(make_settings(tmp_path, enable_calendar_sync=True), live)
    assert len(out) == 1 and "ENABLE_CALENDAR_SYNC" in out[0]


@pytest.mark.parametrize("name", list(PATH_SETTINGS) + ["MAZKIR_AUDIT_LOG_PATH"])
@pytest.mark.parametrize("sub", ["data", "memory"])
def test_each_path_inside_live_root_is_refused(name, sub, tmp_path, live, monkeypatch):
    target = live / sub / "x" / "thing"
    if name == "MAZKIR_AUDIT_LOG_PATH":
        monkeypatch.setenv(name, str(target))
        s = make_settings(tmp_path)
    else:
        s = make_settings(tmp_path, **{name: target})
    out = problems(s, live)
    assert len(out) == 1 and name.lower() in out[0].lower()


def test_symlinked_path_into_live_is_refused(tmp_path, live):
    (tmp_path / "sbx").mkdir()
    link = tmp_path / "sbx" / "link"
    link.symlink_to(live / "data")
    out = problems(make_settings(tmp_path, events_data_path=link / "events"), live)
    assert len(out) == 1 and "events_data_path" in out[0]


def test_missing_audit_path_is_refused(tmp_path, live, monkeypatch):
    monkeypatch.delenv("MAZKIR_AUDIT_LOG_PATH")
    out = problems(make_settings(tmp_path), live)
    assert len(out) == 1 and "MAZKIR_AUDIT_LOG_PATH" in out[0]


def test_problem_text_never_contains_the_path(tmp_path, live, monkeypatch):
    secret = live / "data" / "secret-dir-name"
    monkeypatch.setenv("MAZKIR_AUDIT_LOG_PATH", str(secret / "a.jsonl"))
    s = make_settings(tmp_path, vault_path=live / "memory" / "secret-dir-name")
    text = " ".join(problems(s, live))
    assert "secret-dir-name" not in text and str(live) not in text


def test_every_guarded_name_is_a_real_setting():
    """A renamed setting would make getattr return None and pass the guard silently."""
    from src.config import Settings

    fields = set(Settings.model_fields)
    for name in (*PATH_SETTINGS, "enable_calendar_sync"):
        assert name in fields, name


def test_the_vault_repo_is_guarded(tmp_path, live):
    """A coding session would make worktrees from it: the live vault repo is live data."""
    assert "mazkir_vault_repo_path" in PATH_SETTINGS
    out = problems(make_settings(tmp_path, mazkir_vault_repo_path=live / "memory"), live)
    assert len(out) == 1 and "mazkir_vault_repo_path" in out[0]


def test_active_only_with_the_flag(monkeypatch):
    monkeypatch.delenv("MAZKIR_SANDBOX", raising=False)
    assert sandbox_guard.active() is False
    monkeypatch.setenv("MAZKIR_SANDBOX", "1")
    assert sandbox_guard.active() is True
