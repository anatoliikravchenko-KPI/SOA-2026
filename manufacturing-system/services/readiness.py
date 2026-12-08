import os
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, HTTPException

from services.orders import get_order

router = APIRouter(prefix="/orders", tags=["Order readiness"])

PRODUCTION_URL = os.getenv(
    "PRODUCTION_SERVICE_URL", "http://production-service:8000"
)
QUALITY_URL = os.getenv(
    "QUALITY_SERVICE_URL", "http://quality-service:8000"
)


def fetch_list(client, url, fields, params=None):
    try:
        response = client.get(url, params=params)
    except httpx.RequestError:
        raise HTTPException(503, "Required service is unavailable")

    if response.status_code != 200:
        raise HTTPException(502, "Unexpected service response")

    try:
        data = response.json()
    except ValueError:
        raise HTTPException(502, "Invalid JSON response")

    if not isinstance(data, list):
        raise HTTPException(502, "Expected a list")

    for record in data:
        if not isinstance(record, dict) or not all(
            isinstance(record.get(field), str) for field in fields
        ):
            raise HTTPException(502, "Invalid record in service response")

    return data


@router.get("/{order_id}/readiness")
def check_readiness(order_id: str):
    order = get_order(order_id)
    details = []

    with httpx.Client(timeout=5) as client:
        all_parts = fetch_list(
            client,
            f"{PRODUCTION_URL}/parts",
            ("id", "order_id", "run_id", "model_revision", "status"),
        )
        parts = [
            part for part in all_parts
            if part["order_id"] == order_id
        ]

        if len({part["id"] for part in parts}) != len(parts):
            raise HTTPException(502, "Duplicate part identifiers")

        for part in parts:
            reasons = []

            if part["model_revision"] != order["model_revision"]:
                reasons.append("model_revision_mismatch")

            if part["status"] != "postprocessed":
                reasons.append("postprocessing_required")

            inspections = fetch_list(
                client,
                f"{QUALITY_URL}/inspections",
                (
                    "id", "part_id", "run_id", "order_id",
                    "model_revision", "result",
                ),
                params={"part_id": part["id"]},
            )

            releases = fetch_list(
                client,
                f"{QUALITY_URL}/releases",
                (
                    "id", "part_id", "inspection_id", "order_id",
                    "model_revision", "status",
                ),
                params={"part_id": part["id"]},
            )

            # The current API returns inspections in creation order.
            latest = inspections[-1] if inspections else None

            if latest is None:
                reasons.append("inspection_required")
            else:
                if any(
                    latest[key] != part[key]
                    for key in ("run_id", "order_id", "model_revision")
                ) or latest["part_id"] != part["id"]:
                    reasons.append("inspection_links_mismatch")

                if latest["result"] != "passed":
                    reasons.append("latest_inspection_not_passed")

                matching_release = any(
                    release["part_id"] == part["id"]
                    and release["inspection_id"] == latest["id"]
                    and release["order_id"] == order_id
                    and release["model_revision"] == part["model_revision"]
                    and release["status"] == "released"
                    for release in releases
                )

                if not matching_release:
                    reasons.append("release_for_latest_inspection_required")

            details.append({
                "part_id": part["id"],
                "ready": not reasons,
                "blocking_reasons": reasons,
            })

    ready_count = sum(item["ready"] for item in details)
    quantity_matches = len(parts) == order["quantity"]

    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "order_id": order_id,
        "order_status": order["status"],
        "required_quantity": order["quantity"],
        "registered_parts": len(parts),
        "ready_parts": ready_count,
        "quantity_matches": quantity_matches,
        "ready_to_complete": quantity_matches and all(
            item["ready"] for item in details
        ),
        "parts": details,
    }



@router.post(
    "/{order_id}/complete",
    responses={
        409: {"description": "Order is not ready or its state changed"},
        503: {"description": "Required service is unavailable"},
    },
)
def complete_order(order_id: str):
    from services.orders import connect

    order = get_order(order_id)

    # Repeating completion does not repeat its effects.
    if order["status"] == "completed":
        return order

    if order["status"] != "registered":
        raise HTTPException(409, "Unexpected order status")

    readiness = check_readiness(order_id)

    if not readiness["ready_to_complete"]:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Order is not ready to complete",
                "readiness": readiness,
            },
        )

    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")

        current = connection.execute(
            "SELECT * FROM orders WHERE id = ?",
            (order_id,),
        ).fetchone()

        if current is None:
            raise HTTPException(404, "Order not found")

        if current["status"] == "completed":
            return dict(current)

        if (
            current["status"] != "registered"
            or current["quantity"] != order["quantity"]
            or current["model_revision"] != order["model_revision"]
        ):
            raise HTTPException(409, "Order changed during readiness check")

        connection.execute(
            "UPDATE orders SET status = 'completed' WHERE id = ?",
            (order_id,),
        )

        updated = connection.execute(
            "SELECT * FROM orders WHERE id = ?",
            (order_id,),
        ).fetchone()

    return dict(updated)
