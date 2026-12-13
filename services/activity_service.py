"""
Short-lived progress status per process (the status line in the chat page)
and what the agent is waiting for (quick-reply buttons).

Kept in memory: enough for one uvicorn worker. After a restart the
waiting info is read once from the checkpointer (api/chat_routes.py).

GET /processes/{id}/activity returns:
    {"running": bool, "text": str, "waiting": None | {
        "stage", "event", "document",
        "actions": [{"label", "message", "kind"}]   # buttons
    }}
"waiting" is new; pages that do not know it ignore it.
"""

import threading

_lock = threading.Lock()
_activity: dict[str, dict] = {}


def _empty() -> dict:
    return {"running": False, "text": "", "waiting": None}


class ActivityService:

    @staticmethod
    def start(process_id: str, text: str = "Starte …") -> None:
        # A new message answers whatever was waiting: hide the buttons.
        with _lock:
            _activity[process_id] = {"running": True, "text": text, "waiting": None}

    @staticmethod
    def try_start(process_id: str, text: str = "Starte …") -> bool:
        """
        Starts a run only if none is running (atomic). Chat message and
        invoice e-mail can arrive at the same moment: only one of them may
        continue the process, the other gets False.
        """
        with _lock:
            if _activity.get(process_id, {}).get("running"):
                return False
            _activity[process_id] = {"running": True, "text": text, "waiting": None}
            return True

    @staticmethod
    def update(process_id: str, text: str) -> None:
        with _lock:
            _activity[process_id] = {"running": True, "text": text, "waiting": None}

    @staticmethod
    def finish(process_id: str, waiting: dict | None = None) -> None:
        with _lock:
            _activity[process_id] = {"running": False, "text": "", "waiting": waiting}

    @staticmethod
    def is_running(process_id: str) -> bool:
        with _lock:
            return _activity.get(process_id, {}).get("running", False)

    @staticmethod
    def is_known(process_id: str) -> bool:
        with _lock:
            return process_id in _activity

    @staticmethod
    def forget(process_id: str) -> None:
        with _lock:
            _activity.pop(process_id, None)

    @staticmethod
    def all() -> dict[str, dict]:
        with _lock:
            return {pid: dict(a) for pid, a in _activity.items()}

    @staticmethod
    def get(process_id: str) -> dict:
        with _lock:
            return dict(_activity.get(process_id) or _empty())
