"""Digital Twin (frontend/digital_twin.*): read-only state vs. target state."""

from fastapi import APIRouter, HTTPException

from services import twin_service

router = APIRouter(prefix="/twin", tags=["Digital Twin"])


@router.get("")
def get_twin(refresh: bool = False):
    """Current state of stock, finance, orders and agent next to the target
    state (forecast, policy/rules.yaml). refresh=true skips the short cache."""
    try:
        if refresh:
            twin_service.snapshot.cache_clear()
        return twin_service.snapshot()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Digital Twin could not be loaded: {e}")
