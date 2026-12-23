"""Refresh missing weekly material forecasts."""

import logging

from config import clock

from autonomy import kill_switch

from autonomy.forecast_repository import (
    load_weekly_forecasts,
)

from autonomy.forecast_service import (
    refresh_forecasts,
)

from autonomy.monitor import validate_forecast


logger = logging.getLogger(__name__)


def run_due_forecasts(
    company: str,
    item_codes: list[str],
) -> dict[str, str]:
    """Refresh forecasts missing from the current business week."""

    results = {}

    current = clock.now()

    today = clock.local(current).date()

    for item_code in sorted(set(item_codes)):

        if kill_switch.is_stopped():
            break

        needs_refresh = False

        try:

            forecasts = load_weekly_forecasts(
                company=company,
                item_codes=[item_code],
                as_of=today,
            )

            forecast = forecasts.get(item_code)

            if forecast is None:

                needs_refresh = True

            else:

                validate_forecast(
                    forecast=forecast,
                    stock_uom=forecast.get("stock_uom"),
                    checked_at=current,
                )

        except (LookupError, ValueError):

            needs_refresh = True

        except Exception as exc:

            logger.exception(
                "Forecast lookup failed for %s.",
                item_code,
            )

            results[item_code] = (
                f"error: {type(exc).__name__}: {exc}"
            )

            continue

        if not needs_refresh:

            results[item_code] = "current"

            continue

        if kill_switch.is_stopped():
            break

        try:

            result = refresh_forecasts(
                company=company,
                item_codes=[item_code],
                data_source="Simulation",
                persist=True,
                should_stop=kill_switch.is_stopped,
            )

            if item_code in result.errors:
                error = result.errors[item_code]

                logger.error(
                    "Forecast refresh failed for %s: %s",
                    item_code,
                    error,
                )

                results[item_code] = f"error: {error}"

            elif item_code in result.saved_items:
                logger.info(
                    "Weekly forecast refreshed for %s.",
                    item_code,
                )

                results[item_code] = "refreshed"

            else:
                logger.error(
                    "Forecast was not persisted for %s.",
                    item_code,
                )

                results[item_code] = (
                    "error: Forecast was not persisted."
                )

        except Exception as exc:

            logger.exception(
                "Forecast refresh failed for %s.",
                item_code,
            )

            results[item_code] = (
                f"error: {type(exc).__name__}: {exc}"
            )

    return results