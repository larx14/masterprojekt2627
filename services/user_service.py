"""
Who is writing in the chat: name and role of the ERPNext user.

The chat page sends the ID of the logged-in user with every message
(frontend/ai_process_app.js: currentUser). Name and role are read from
ERPNext, never taken from the page.

    writer_for("alex@example.com") -> {"id": "alex@example.com", "name": "Alex", "role": "admin"}

Roles:
- admin     has the ERPNext role "System Manager" (or is the Administrator)
- employee  every other user, e.g. role profile "Mitarbeiter"
- unknown   the page sent no user, the user does not exist or is disabled,
            or ERPNext cannot be reached

Only information so far: the agent knows who writes, nothing is allowed or
forbidden because of it. A rule that depends on the role belongs into the
Governance Gate and has to treat "unknown" like "employee". It also needs a
check of the ID first: the backend cannot verify what the page sends.
"""

import logging
from typing import Any

from Agent.tools import erpnext_client
from services.cache import ttl_cache


logger = logging.getLogger(__name__)

ADMIN_ROLE = "System Manager"
MAX_NAME = 80


def role_of(user: dict[str, Any]) -> str:
    """'admin' or 'employee' from the User document of ERPNext."""

    roles = {row.get("role") for row in user.get("roles") or [] if isinstance(row, dict)}
    return "admin" if ADMIN_ROLE in roles or user.get("name") == "Administrator" else "employee"


@ttl_cache(300)          # a changed role counts after five minutes; errors are not cached
def _lookup(user_id: str) -> tuple[str, str]:
    """(name, role) from ERPNext."""

    user = erpnext_client.get_doc("User", user_id)
    if not user or not user.get("enabled"):
        return "", "unknown"
    # One line: the name goes into the prompts
    name = " ".join(str(user.get("full_name") or user_id).split())[:MAX_NAME]
    return name, role_of(user)


def writer_for(user_id: str | None) -> dict[str, str]:
    """{"id", "name", "role"} of the user. Never raises: a message must not fail because of it."""

    user_id = (user_id or "").strip()
    name, role = "", "unknown"
    if user_id and user_id != "Guest":
        try:
            name, role = _lookup(user_id)
        except Exception as exc:
            logger.warning("User %s could not be read from ERPNext: %s", user_id, exc)
    return {"id": user_id, "name": name, "role": role}
