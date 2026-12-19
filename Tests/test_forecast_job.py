from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from autonomy import forecast_job


NOW = datetime(
    2026, 12, 18, 10, 0,
    tzinfo=timezone.utc,
)


@pytest.fixture
def dependencies(monkeypatch):

    existing = {
        "RM-001": {
            "stock_uom": "Kg",
            "week_start": date(2026, 12, 14),
            "calculated_at": NOW,
        }
    }

    load = Mock(
        return_value=existing
    )

    refresh = Mock(
        return_value=SimpleNamespace(
            saved_items=("RM-001",),
            errors={},
        )
    )

    monkeypatch.setattr(
        forecast_job.clock,
        "now",
        lambda: NOW,
    )

    monkeypatch.setattr(
        forecast_job.kill_switch,
        "is_stopped",
        lambda: False,
    )

    monkeypatch.setattr(
        forecast_job,
        "load_weekly_forecasts",
        load,
    )

    monkeypatch.setattr(
        forecast_job,
        "refresh_forecasts",
        refresh,
    )

    return {
        "load": load,
        "refresh": refresh,
    }


def test_current_forecast_not_refreshed(
    dependencies,
):

    result = forecast_job.run_due_forecasts(
        "Masterprojekt",
        ["RM-001"],
    )

    assert result == {
        "RM-001": "current"
    }

    dependencies["refresh"].assert_not_called()


def test_missing_forecast_refreshed(
    dependencies,
):

    dependencies["load"].side_effect = LookupError(
        "Missing weekly forecast."
    )

    result = forecast_job.run_due_forecasts(
        "Masterprojekt",
        ["RM-001"],
    )

    assert result == {
        "RM-001": "refreshed"
    }

    arguments = (
        dependencies["refresh"]
        .call_args.kwargs
    )

    assert arguments["company"] == "Masterprojekt"
    assert arguments["item_codes"] == ["RM-001"]
    assert arguments["data_source"] == "Simulation"
    assert arguments["persist"] is True


def test_only_missing_item_refreshed(
    dependencies,
):

    current = dependencies["load"].return_value

    dependencies["load"].side_effect = [
        current,
        LookupError("Missing forecast."),
    ]

    dependencies["refresh"].return_value = (
        SimpleNamespace(
            saved_items=("RM-002",),
            errors={},
        )
    )

    result = forecast_job.run_due_forecasts(
        "Masterprojekt",
        ["RM-001", "RM-002"],
    )

    assert result == {
        "RM-001": "current",
        "RM-002": "refreshed",
    }

    dependencies["refresh"].assert_called_once()


def test_database_failure_does_not_refresh(
    dependencies,
):

    dependencies["load"].side_effect = RuntimeError(
        "Database unavailable."
    )

    result = forecast_job.run_due_forecasts(
        "Masterprojekt",
        ["RM-001"],
    )

    assert result["RM-001"].startswith("error:")

    dependencies["refresh"].assert_not_called()


def test_forecast_refresh_failure(
    dependencies,
):

    dependencies["load"].side_effect = LookupError()

    dependencies["refresh"].return_value = (
        SimpleNamespace(
            saved_items=(),
            errors={
                "RM-001": "Missing consumption history."
            },
        )
    )

    result = forecast_job.run_due_forecasts(
        "Masterprojekt",
        ["RM-001"],
    )

    assert result == {
        "RM-001": "error: Missing consumption history."
    }


def test_forecast_not_persisted(
    dependencies,
):

    dependencies["load"].side_effect = LookupError()

    dependencies["refresh"].return_value = (
        SimpleNamespace(
            saved_items=(),
            errors={},
        )
    )

    result = forecast_job.run_due_forecasts(
        "Masterprojekt",
        ["RM-001"],
    )

    assert result == {
        "RM-001": "error: Forecast was not persisted."
    }


def test_emergency_stop(
    monkeypatch,
    dependencies,
):

    monkeypatch.setattr(
        forecast_job.kill_switch,
        "is_stopped",
        lambda: True,
    )

    result = forecast_job.run_due_forecasts(
        "Masterprojekt",
        ["RM-001"],
    )

    assert result == {}

    dependencies["load"].assert_not_called()

    dependencies["refresh"].assert_not_called()


def test_outdated_forecast_refreshed(
    dependencies,
):

    dependencies["load"].return_value = {
        "RM-001": {
            "stock_uom": "Kg",
            "week_start": date(2026, 12, 7),
            "calculated_at": NOW,
        }
    }

    result = forecast_job.run_due_forecasts(
        "Masterprojekt",
        ["RM-001"],
    )

    assert result == {
        "RM-001": "refreshed"
    }

    dependencies["refresh"].assert_called_once()

from autonomy import scheduler


def test_forecast_job_disabled(monkeypatch):

    monkeypatch.setenv(
        "FORECAST_AUTO",
        "off",
    )

    refresh = Mock()

    monkeypatch.setattr(
        scheduler.forecast_job,
        "run_due_forecasts",
        refresh,
    )

    assert scheduler._run_forecast_job() == {}

    refresh.assert_not_called()


def test_new_forecast_triggers_goal_scan(monkeypatch):

    monkeypatch.setenv(
        "FORECAST_AUTO",
        "on",
    )

    monkeypatch.setattr(
        scheduler,
        "_last_forecast_check",
        None,
    )

    monkeypatch.setattr(
        scheduler,
        "_last_goal_scan",
        NOW,
    )

    monkeypatch.setattr(
        scheduler,
        "load_rules",
        lambda: {
            "supply": {
                "max_stock_coverage_days": {
                    "RM-001": 30
                }
            }
        },
    )

    refresh = Mock(
        return_value={
            "RM-001": "refreshed"
        }
    )

    monkeypatch.setattr(
        scheduler.forecast_job,
        "run_due_forecasts",
        refresh,
    )

    result = scheduler._run_forecast_job()

    assert result == {
        "forecast:RM-001": "refreshed"
    }

    assert scheduler._last_goal_scan is None


def test_repeated_forecast_check_skipped(
    monkeypatch,
):

    monkeypatch.setenv(
        "FORECAST_AUTO",
        "on",
    )

    monkeypatch.setattr(
        scheduler.clock,
        "now",
        lambda: NOW,
    )

    monkeypatch.setattr(
        scheduler,
        "monotonic",
        lambda: 1000.0,
    )

    monkeypatch.setattr(
        scheduler,
        "_last_forecast_check",
        (date(2026, 12, 14), 990.0),
    )

    refresh = Mock()

    monkeypatch.setattr(
        scheduler.forecast_job,
        "run_due_forecasts",
        refresh,
    )

    assert scheduler._run_forecast_job() == {}

    refresh.assert_not_called()

