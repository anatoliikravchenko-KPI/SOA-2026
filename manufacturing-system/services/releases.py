from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from services.quality import connect, fetch_part

router = APIRouter(prefix="/releases", tags=["Release decisions"])

with connect() as connection:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS releases (
            id TEXT PRIMARY KEY,
            part_id TEXT NOT NULL,
            inspection_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            model_revision TEXT NOT NULL,
            authorized_by TEXT NOT NULL,
            notes TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (part_id, inspection_id)
        )
    """)


class ReleaseCreate(BaseModel):
    part_id: str = Field(min_length=1, max_length=100)
    authorized_by: str = Field(min_length=1, max_length=200)
    notes: str = Field(min_length=1, max_length=2000)

    @field_validator("part_id", "authorized_by", "notes")
    @classmethod
    def reject_blank(cls, value: str):
        value = value.strip()
        if not value:
            raise ValueError("Value must not be blank")
        return value


class ReleaseResponse(ReleaseCreate):
    id: str
    inspection_id: str
    order_id: str
    model_revision: str
    status: str
    created_at: str


@router.post("", response_model=ReleaseResponse)
def create_release(payload: ReleaseCreate):
    part = fetch_part(payload.part_id)

    if part["status"] != "postprocessed":
        raise HTTPException(409, "Part must be postprocessed")

    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")

        inspection = connection.execute("""
            SELECT * FROM inspections
            WHERE part_id = ?
            ORDER BY rowid DESC LIMIT 1
        """, (payload.part_id,)).fetchone()

        if inspection is None:
            raise HTTPException(409, "Quality inspection is required")

        if inspection["result"] != "passed":
            raise HTTPException(409, "Latest inspection must be passed")

        if any(
            inspection[key] != part[key]
            for key in ("run_id", "order_id", "model_revision")
        ):
            raise HTTPException(409, "Inspection does not match current part")

        existing = connection.execute("""
            SELECT * FROM releases
            WHERE part_id = ? AND inspection_id = ?
        """, (payload.part_id, inspection["id"])).fetchone()

        if existing is not None:
            if (
                existing["authorized_by"] != payload.authorized_by
                or existing["notes"] != payload.notes
            ):
                raise HTTPException(
                    409, "Release decision already exists with other details"
                )
            return dict(existing)

        release = {
            "id": str(uuid4()),
            **payload.model_dump(),
            "inspection_id": inspection["id"],
            "order_id": part["order_id"],
            "model_revision": part["model_revision"],
            "status": "released",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

        connection.execute("""
            INSERT INTO releases (
                id, part_id, inspection_id, order_id, model_revision,
                authorized_by, notes, status, created_at
            ) VALUES (
                :id, :part_id, :inspection_id, :order_id, :model_revision,
                :authorized_by, :notes, :status, :created_at
            )
        """, release)

    return release


@router.get("", response_model=list[ReleaseResponse])
def list_releases(part_id: str | None = None):
    with connect() as connection:
        if part_id is None:
            rows = connection.execute(
                "SELECT * FROM releases ORDER BY rowid"
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM releases WHERE part_id = ? ORDER BY rowid",
                (part_id,),
            ).fetchall()

    return [dict(row) for row in rows]
