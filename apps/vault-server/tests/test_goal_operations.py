"""Tests for VaultService goal operations."""
import pytest
from unittest.mock import patch
from datetime import datetime


def test_create_goal_with_defaults(vault_service, vault_path):
    with patch("src.services.vault_service.datetime") as mock_dt:
        mock_dt.now.return_value = datetime(2026, 2, 28, 12, 0, 0)
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        result = vault_service.create_goal("Run a marathon")

    assert result["path"] == "30-goals/2026/run-a-marathon.md"
    assert result["metadata"]["name"] == "Run a marathon"
    assert result["metadata"]["status"] == "not-started"
    assert result["metadata"]["priority"] == "medium"
    assert result["metadata"]["progress"] == 0
    assert (vault_path / "30-goals" / "2026" / "run-a-marathon.md").exists()


def test_create_goal_with_custom_params(vault_service):
    result = vault_service.create_goal(
        "Save money",
        priority="high",
        target_date="2026-12-31",
        category="finance",
    )

    assert result["metadata"]["priority"] == "high"
    assert result["metadata"]["target_date"] == "2026-12-31"
    assert result["metadata"]["category"] == "finance"


def test_list_active_goals_filters_completed(vault_service):
    goals = vault_service.list_active_goals()
    names = {g["metadata"]["name"] for g in goals}

    assert "Get fit" in names          # in-progress
    assert "Learn Python" in names     # not-started
    assert "Done goal" not in names    # completed


def test_list_active_goals_sorted_by_priority_then_progress(vault_service):
    goals = vault_service.list_active_goals()
    names = [g["metadata"]["name"] for g in goals]

    # high priority first, then medium
    assert names[0] == "Get fit"       # high priority, 30% progress
    assert names[1] == "Learn Python"  # medium priority, 0% progress


def test_goals_from_every_year_are_listed(vault_service, vault_path):
    """A goal made in 2026 is still there on 1 January 2027; an archived one is not."""
    (vault_path / "30-goals" / "2027").mkdir()
    goal = (vault_path / "30-goals" / "2026" / "get-fit.md").read_text()
    (vault_path / "30-goals" / "2027" / "sing.md").write_text(goal.replace("Get fit", "Sing"))
    (vault_path / "30-goals" / "archive").mkdir(exist_ok=True)
    (vault_path / "30-goals" / "archive" / "old.md").write_text(goal.replace("Get fit", "Old goal"))

    names = {g["metadata"]["name"] for g in vault_service.list_active_goals()}
    assert names == {"Get fit", "Learn Python", "Sing"}


def test_no_goals_folder_means_no_goals(vault_service, vault_path):
    import shutil
    shutil.rmtree(vault_path / "30-goals")
    assert vault_service.list_active_goals() == []


def test_create_goal_with_start_date(vault_service):
    result = vault_service.create_goal(
        name="Learn AI",
        priority="high",
        target_date="2026-12-31",
        start_date="2026-01-01",
    )
    meta = result["metadata"]
    assert meta["start_date"] == "2026-01-01"
    assert meta["target_date"] == "2026-12-31"
    assert "created" in meta
    assert "updated" in meta
    assert meta["completed"] is None
