import os
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/traceability", tags=["Traceability"])

PRODUCTION_URL = os.getenv(
    "PRODUCTION_SERVICE_URL", "http://production-service:8000"
)
PREPARATION_URL = os.getenv(
    "PREPARATION_SERVICE_URL", "http://preparation-service:8000"
)
ORDER_URL = os.getenv(
    "ORDER_SERVICE_URL", "http://order-service:8000"
)
QUALITY_URL = os.getenv(
    "QUALITY_SERVICE_URL", "http://quality-service:8000"
)


def fetch(client, url, source, params=None):
    try:
        response = client.get(url, params=params)
    except httpx.RequestError:
        raise HTTPException(
            503, f"{source} is unavailable"
        )

    if response.status_code == 404:
        raise HTTPException(
            404, f"Record not found in {source}"
        )

    if response.status_code != 200:
        raise HTTPException(
            502, f"Unexpected response from {source}"
        )

    try:
        return response.json()
    except ValueError:
        raise HTTPException(
            502, f"Invalid JSON from {source}"
        )


def require_record(value, fields, source):
    if not isinstance(value, dict):
        raise HTTPException(502, f"Invalid record from {source}")

    if not all(isinstance(value.get(field), str) for field in fields):
        raise HTTPException(502, f"Invalid record from {source}")

    return value


@router.get("/parts/{part_id}")
def trace_part(part_id: str):
    with httpx.Client(timeout=5) as client:
        part = require_record(
            fetch(
                client,
                f"{PRODUCTION_URL}/parts/{part_id}",
                "production-service",
            ),
            ("id", "run_id", "order_id", "model_revision", "material"),
            "production-service",
        )

        run = require_record(
            fetch(
                client,
                f"{PRODUCTION_URL}/runs/{part['run_id']}",
                "production-service",
            ),
            ("id", "package_id", "order_id", "model_revision", "material"),
            "production-service",
        )

        package = require_record(
            fetch(
                client,
                f"{PREPARATION_URL}/packages/{run['package_id']}",
                "preparation-service",
            ),
            ("id", "order_id", "model_revision", "material"),
            "preparation-service",
        )

        order = require_record(
            fetch(
                client,
                f"{ORDER_URL}/orders/{part['order_id']}",
                "order-service",
            ),
            ("id", "model_revision"),
            "order-service",
        )

        inspections = fetch(
            client,
            f"{QUALITY_URL}/inspections",
            "quality-service",
            params={"part_id": part_id},
        )

        releases = fetch(
            client,
            f"{QUALITY_URL}/releases",
            "quality-service",
            params={"part_id": part_id},
        )

    if not isinstance(inspections, list):
        raise HTTPException(502, "Invalid inspection list")

    for inspection in inspections:
        require_record(
            inspection,
            ("id", "part_id", "run_id", "order_id", "model_revision", "result"),
            "quality-service",
        )
        if inspection["result"] not in ("passed", "failed"):
            raise HTTPException(502, "Invalid inspection result")

    if not isinstance(releases, list):
        raise HTTPException(502, "Invalid release list")

    inspections_by_id = {
        inspection["id"]: inspection
        for inspection in inspections
    }

    release_links_consistent = True

    for release in releases:
        require_record(
            release,
            (
                "id", "part_id", "inspection_id", "order_id",
                "model_revision", "status",
            ),
            "quality-service",
        )

        if release["status"] != "released":
            raise HTTPException(502, "Invalid release status")

        inspection = inspections_by_id.get(release["inspection_id"])

        release_links_consistent = release_links_consistent and (
            release["part_id"] == part_id
            and release["order_id"] == order["id"]
            and release["model_revision"] == part["model_revision"]
            and inspection is not None
            and inspection["result"] == "passed"
        )

    links_consistent = (
        release_links_consistent
        and part["id"] == part_id
        and run["id"] == part["run_id"]
        and package["id"] == run["package_id"]
        and order["id"] == part["order_id"]
        and run["order_id"] == order["id"]
        and package["order_id"] == order["id"]
        and all(
            record["model_revision"] == order["model_revision"]
            for record in (part, run, package)
        )
        and part["material"] == run["material"] == package["material"]
        and all(
            inspection["part_id"] == part_id
            and inspection["run_id"] == run["id"]
            and inspection["order_id"] == order["id"]
            and inspection["model_revision"] == part["model_revision"]
            for inspection in inspections
        )
    )

    return {
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "links_consistent": links_consistent,
        "part": part,
        "run": run,
        "package": package,
        "order": order,
        "inspections": inspections,
        "releases": releases,
    }
