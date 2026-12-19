"""Who started a process: the agent itself or a human (docs/autonomy_integration.md)."""

from api.process_routes import row_to_dict
from services.process_service import started_by


def test_started_by_groups_the_origins():
    assert started_by("goal") == "agent" and started_by("followup") == "agent"
    assert started_by("human") == "human"
    assert started_by("web") == started_by("mail") == started_by("external") == "request"
    assert started_by(None) == started_by("unknown") == "unknown"


def test_process_api_returns_origin():
    row = ("id-1", "Mehl nachbestellen", None, "active", None, "L2", "goal")
    data = row_to_dict(row)
    assert data["origin"] == "goal" and data["started_by"] == "agent"
    # old row shape (6 columns) still works
    assert row_to_dict(row[:6])["started_by"] == "unknown"
