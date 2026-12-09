import os
import json
import sqlite3
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timezone
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

router = APIRouter(prefix="/inspections", tags=["Quality"])

PRODUCTION_URL = os.getenv(
    "PRODUCTION_SERVICE_URL",
    "http://production-service:8000",
)

DB_PATH = Path("/data/quality.db")
DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def connect():
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


with connect() as connection:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS inspections (
            id TEXT PRIMARY KEY,
            part_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            model_revision TEXT NOT NULL,
            result TEXT NOT NULL CHECK (result IN ('passed', 'failed')),
            inspector TEXT NOT NULL,
            method TEXT NOT NULL,
            notes TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)


with connect() as connection:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS outbox (
            event_id TEXT PRIMARY KEY,
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            published_at TEXT
        )
    """)


class InspectionCreate(BaseModel):
    part_id: str = Field(min_length=1, max_length=100)
    result: Literal["passed", "failed"]
    inspector: str = Field(min_length=1, max_length=200)
    method: str = Field(min_length=1, max_length=200)
    notes: str = Field(min_length=1, max_length=2000)

    @field_validator("part_id", "inspector", "method", "notes")
    @classmethod
    def reject_blank(cls, value: str):
        value = value.strip()
        if not value:
            raise ValueError("Value must not be blank")
        return value


class InspectionResponse(InspectionCreate):
    id: str
    run_id: str
    order_id: str
    model_revision: str
    created_at: str


def fetch_part(part_id: str):
    try:
        response = httpx.get(
            f"{PRODUCTION_URL}/parts/{part_id}",
            timeout=5,
        )
    except httpx.RequestError:
        raise HTTPException(503, "Production service is unavailable")

    if response.status_code == 404:
        raise HTTPException(404, "Part not found")

    if response.status_code != 200:
        raise HTTPException(502, "Unexpected production service response")

    try:
        part = response.json()
        required = ("id", "run_id", "order_id", "model_revision", "status")
        if not isinstance(part, dict):
            raise ValueError()
        if not all(isinstance(part.get(key), str) for key in required):
            raise ValueError()
        if part["id"] != part_id:
            raise ValueError()
    except ValueError:
        raise HTTPException(502, "Invalid production service response")

    return part


@router.post("", response_model=InspectionResponse, status_code=201)
def create_inspection(payload: InspectionCreate):
    part = fetch_part(payload.part_id)

    if part["status"] != "postprocessed":
        raise HTTPException(
            409,
            "Part must be postprocessed before quality inspection",
        )

    inspection = {
        "id": str(uuid4()),
        **payload.model_dump(),
        "run_id": part["run_id"],
        "order_id": part["order_id"],
        "model_revision": part["model_revision"],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    with connect() as connection:
        connection.execute("""
            INSERT INTO inspections (
                id, part_id, run_id, order_id, model_revision,
                result, inspector, method, notes, created_at
            ) VALUES (
                :id, :part_id, :run_id, :order_id, :model_revision,
                :result, :inspector, :method, :notes, :created_at
            )
        """, inspection)

        event = {
            "event_id": str(uuid4()),
            "event_type": "inspection.recorded",
            "schema_version": 1,
            "created_at": inspection["created_at"],
            "correlation_id": inspection["order_id"],
            "payload": {
                "inspection_id": inspection["id"],
                "part_id": inspection["part_id"],
                "run_id": inspection["run_id"],
                "order_id": inspection["order_id"],
                "model_revision": inspection["model_revision"],
                "result": inspection["result"],
            },
        }

        connection.execute("""
            INSERT INTO outbox (
                event_id, event_type, payload_json, created_at
            ) VALUES (?, ?, ?, ?)
        """, (
            event["event_id"],
            event["event_type"],
            json.dumps(event),
            event["created_at"],
        ))

    return inspection


@router.get("", response_model=list[InspectionResponse])
def list_inspections(part_id: str | None = None):
    with connect() as connection:
        if part_id is None:
            rows = connection.execute(
                "SELECT * FROM inspections ORDER BY created_at"
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM inspections WHERE part_id = ? ORDER BY created_at",
                (part_id,),
            ).fetchall()

    return [dict(row) for row in rows]


@router.get("/{inspection_id}", response_model=InspectionResponse)
def get_inspection(inspection_id: str):
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM inspections WHERE id = ?",
            (inspection_id,),
        ).fetchone()

    if row is None:
        raise HTTPException(404, "Inspection not found")

    return dict(row)
