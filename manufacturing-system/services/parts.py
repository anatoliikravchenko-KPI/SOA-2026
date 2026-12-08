from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from services.production import connect

router = APIRouter(tags=["Parts"])

with connect() as connection:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS parts (
            id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES runs(id),
            order_id TEXT NOT NULL,
            sequence_number INTEGER NOT NULL,
            model_revision TEXT NOT NULL,
            material TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            postprocessing_method TEXT,
            postprocessing_completed_at TEXT,
            UNIQUE (run_id, sequence_number)
        )
    """)


class PartResponse(BaseModel):
    id: str
    run_id: str
    order_id: str
    sequence_number: int
    model_revision: str
    material: str
    status: str
    created_at: str
    postprocessing_method: str | None
    postprocessing_completed_at: str | None


class PostprocessingRequest(BaseModel):
    method: str = Field(min_length=1, max_length=200)


@router.post(
    "/runs/{run_id}/register-parts",
    response_model=list[PartResponse],
)
def register_parts(run_id: str):
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")

        run = connection.execute(
            "SELECT * FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()

        if run is None:
            raise HTTPException(404, "Run not found")

        if run["status"] != "completed":
            raise HTTPException(
                409,
                "Run must be completed before registering parts",
            )

        existing = connection.execute(
            "SELECT * FROM parts WHERE run_id = ? ORDER BY sequence_number",
            (run_id,),
        ).fetchall()

        if existing:
            if len(existing) != run["quantity"]:
                raise HTTPException(409, "Part count does not match run quantity")
            return [dict(row) for row in existing]

        created_at = datetime.now(timezone.utc).isoformat()

        for number in range(1, run["quantity"] + 1):
            connection.execute("""
                INSERT INTO parts (
                    id, run_id, order_id, sequence_number,
                    model_revision, material, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                str(uuid4()),
                run_id,
                run["order_id"],
                number,
                run["model_revision"],
                run["material"],
                "printed",
                created_at,
            ))

        rows = connection.execute(
            "SELECT * FROM parts WHERE run_id = ? ORDER BY sequence_number",
            (run_id,),
        ).fetchall()

    return [dict(row) for row in rows]


@router.get("/parts", response_model=list[PartResponse])
def list_parts(run_id: str | None = None):
    with connect() as connection:
        if run_id is None:
            rows = connection.execute(
                "SELECT * FROM parts ORDER BY created_at, sequence_number"
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM parts WHERE run_id = ? ORDER BY sequence_number",
                (run_id,),
            ).fetchall()

    return [dict(row) for row in rows]


@router.get("/parts/{part_id}", response_model=PartResponse)
def get_part(part_id: str):
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM parts WHERE id = ?",
            (part_id,),
        ).fetchone()

    if row is None:
        raise HTTPException(404, "Part not found")

    return dict(row)


@router.post(
    "/parts/{part_id}/postprocess",
    response_model=PartResponse,
)
def postprocess_part(part_id: str, payload: PostprocessingRequest):
    method = payload.method.strip()
    if not method:
        raise HTTPException(422, "Method must not be blank")

    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")

        part = connection.execute(
            "SELECT * FROM parts WHERE id = ?",
            (part_id,),
        ).fetchone()

        if part is None:
            raise HTTPException(404, "Part not found")

        if part["status"] == "postprocessed":
            if part["postprocessing_method"] != method:
                raise HTTPException(
                    409,
                    "Postprocessing was already recorded with another method",
                )
            return dict(part)

        if part["status"] != "printed":
            raise HTTPException(409, "Part must have status printed")

        connection.execute("""
            UPDATE parts
            SET status = 'postprocessed',
                postprocessing_method = ?,
                postprocessing_completed_at = ?
            WHERE id = ?
        """, (
            method,
            datetime.now(timezone.utc).isoformat(),
            part_id,
        ))

        updated = connection.execute(
            "SELECT * FROM parts WHERE id = ?",
            (part_id,),
        ).fetchone()

    return dict(updated)
