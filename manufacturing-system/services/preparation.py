import os
import sqlite3
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(prefix="/packages", tags=["Packages"])

ORDER_URL = os.getenv(
    "ORDER_SERVICE_URL",
    "http://order-service:8000",
)

DB_PATH = Path("/data/preparation.db")
DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def connect():
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


with connect() as connection:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS packages (
            id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL,
            model_revision TEXT NOT NULL,
            material TEXT NOT NULL,
            file_reference TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)


class PackageCreate(BaseModel):
    order_id: str = Field(min_length=1)
    material: str = Field(min_length=1, max_length=100)
    file_reference: str = Field(min_length=1, max_length=500)


class PackageResponse(PackageCreate):
    id: str
    model_revision: str
    status: str
    created_at: str


def fetch_order(order_id: str):
    try:
        response = httpx.get(
            f"{ORDER_URL}/orders/{order_id}",
            timeout=5,
        )
    except httpx.RequestError:
        raise HTTPException(
            status_code=503,
            detail="Order service is unavailable",
        )

    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="Order not found")

    if response.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail="Unexpected order service response",
        )

    try:
        order = response.json()
        if not isinstance(order, dict):
            raise ValueError()
        if not isinstance(order.get("model_revision"), str):
            raise ValueError()
    except ValueError:
        raise HTTPException(
            status_code=502,
            detail="Invalid order service response",
        )

    return order


@router.post("", response_model=PackageResponse, status_code=201)
def create_package(payload: PackageCreate):
    order = fetch_order(payload.order_id)

    package = {
        "id": str(uuid4()),
        **payload.model_dump(),
        "model_revision": order["model_revision"],
        "status": "draft",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    with connect() as connection:
        connection.execute("""
            INSERT INTO packages
            (id, order_id, model_revision, material,
             file_reference, status, created_at)
            VALUES
            (:id, :order_id, :model_revision, :material,
             :file_reference, :status, :created_at)
        """, package)

    return package


@router.get("", response_model=list[PackageResponse])
def list_packages():
    with connect() as connection:
        rows = connection.execute(
            "SELECT * FROM packages ORDER BY created_at DESC"
        ).fetchall()

    return [dict(row) for row in rows]


@router.get("/{package_id}", response_model=PackageResponse)
def get_package(package_id: str):
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM packages WHERE id = ?",
            (package_id,),
        ).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail="Package not found")

    return dict(row)


@router.post(
    "/{package_id}/approve",
    response_model=PackageResponse,
)
def approve_package(package_id: str):
    with connect() as connection:
        cursor = connection.execute(
            "UPDATE packages SET status = 'approved' WHERE id = ?",
            (package_id,),
        )

        if cursor.rowcount == 0:
            raise HTTPException(
                status_code=404,
                detail="Package not found",
            )

    return get_package(package_id)
