def test_run_due_without_followups(monkeypatch):

    from unittest.mock import Mock
    from autonomy import agenda

    backend = Mock()
    backend.due.return_value = []

    monkeypatch.setattr(
        agenda,
        "get_backend",
        lambda: backend,
    )

    deliver = Mock()

    result = agenda.run_due(deliver=deliver)

    assert result == {}

    backend.due.assert_called_once()
    backend.claim.assert_not_called()
    deliver.assert_not_called()

def test_run_due_processes_all_followups(monkeypatch):

    from unittest.mock import Mock
    from autonomy import agenda

    backend = Mock()

    backend.due.return_value = [
        {
            "id": "followup-1",
            "process_id": "process-1",
            "reason": "Check first delivery",
            "wait_key": None,
        },
        {
            "id": "followup-2",
            "process_id": "process-2",
            "reason": "Check second delivery",
            "wait_key": None,
        },
    ]

    backend.claim.return_value = True

    monkeypatch.setattr(
        agenda,
        "get_backend",
        lambda: backend,
    )

    deliver = Mock(
        return_value="delivered"
    )

    result = agenda.run_due(deliver=deliver)

    assert result == {
        "followup-1": "delivered",
        "followup-2": "delivered",
    }

    assert deliver.call_count == 2

    backend.claim.assert_any_call(
        "followup-1",
        "running",
        "done",
        "delivered",
    )

    backend.claim.assert_any_call(
        "followup-2",
        "running",
        "done",
        "delivered",
    )

    