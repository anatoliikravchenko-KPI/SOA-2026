import os
import sqlite3
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(tags=["Production"])

PREPARATION_URL = os.getenv(
    "PREPARATION_SERVICE_URL",
    "http://preparation-service:8000",
)

DB_PATH = Path("/data/production.db")
DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def connect():
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


with connect() as connection:
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS machines (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            material TEXT NOT NULL,
            status TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY,
            package_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            model_revision TEXT NOT NULL,
            material TEXT NOT NULL,
            machine_id TEXT NOT NULL REFERENCES machines(id),
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
    """)


class MachineCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    material: str = Field(min_length=1, max_length=100)


class MachineResponse(MachineCreate):
    id: str
    status: str


class RunCreate(BaseModel):
    package_id: str = Field(min_length=1)
    machine_id: str = Field(min_length=1)
    quantity: int = Field(gt=0, strict=True)


class RunResponse(RunCreate):
    id: str
    order_id: str
    model_revision: str
    material: str
    status: str
    created_at: str


def fetch_package(package_id: str):
    try:
        response = httpx.get(
            f"{PREPARATION_URL}/packages/{package_id}",
            timeout=5,
        )
    except httpx.RequestError:
        raise HTTPException(
            status_code=503,
            detail="Preparation service is unavailable",
        )

    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="Package not found")

    if response.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail="Unexpected preparation service response",
        )

    try:
        package = response.json()
        required = ("order_id", "model_revision", "material", "status")
        if not isinstance(package, dict):
            raise ValueError()
        if not all(isinstance(package.get(key), str) for key in required):
            raise ValueError()
    except ValueError:
        raise HTTPException(
            status_code=502,
            detail="Invalid preparation service response",
        )

    return package


@router.post(
    "/machines",
    response_model=MachineResponse,
    status_code=201,
)
def create_machine(payload: MachineCreate):
    machine = {
        "id": str(uuid4()),
        **payload.model_dump(),
        "status": "available",
    }

    with connect() as connection:
        connection.execute("""
            INSERT INTO machines (id, name, material, status)
            VALUES (:id, :name, :material, :status)
        """, machine)

    return machine


@router.get("/machines", response_model=list[MachineResponse])
def list_machines():
    with connect() as connection:
        rows = connection.execute(
            "SELECT * FROM machines ORDER BY name"
        ).fetchall()

    return [dict(row) for row in rows]


@router.post("/runs", response_model=RunResponse, status_code=201)
def create_run(payload: RunCreate):
    package = fetch_package(payload.package_id)

    if package["status"] != "approved":
        raise HTTPException(
            status_code=409,
            detail="Package must be approved",
        )

    run = {
        "id": str(uuid4()),
        **payload.model_dump(),
        "order_id": package["order_id"],
        "model_revision": package["model_revision"],
        "material": package["material"],
        "status": "planned",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")

        machine = connection.execute(
            "SELECT * FROM machines WHERE id = ?",
            (payload.machine_id,),
        ).fetchone()

        if machine is None:
            raise HTTPException(
                status_code=404,
                detail="Machine not found",
            )

        if machine["material"].strip().casefold() != \
                package["material"].strip().casefold():
            raise HTTPException(
                status_code=409,
                detail="Machine does not support package material",
            )

        if machine["status"] != "available":
            raise HTTPException(
                status_code=409,
                detail="Machine is already reserved",
            )

        connection.execute("""
            INSERT INTO runs
            (id, package_id, order_id, model_revision, material,
             machine_id, quantity, status, created_at)
            VALUES
            (:id, :package_id, :order_id, :model_revision, :material,
             :machine_id, :quantity, :status, :created_at)
        """, run)

        connection.execute(
            "UPDATE machines SET status = 'reserved' WHERE id = ?",
            (payload.machine_id,),
        )

    return run


@router.get("/runs", response_model=list[RunResponse])
def list_runs():
    with connect() as connection:
        rows = connection.execute(
            "SELECT * FROM runs ORDER BY created_at DESC"
        ).fetchall()

    return [dict(row) for row in rows]


@router.get("/runs/{run_id}", response_model=RunResponse)
def get_run(run_id: str):
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")

    return dict(row)



def transition_run(
    run_id: str,
    expected_status: str,
    target_status: str,
    expected_machine_status: str,
    target_machine_status: str,
):
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")

        run = connection.execute(
            "SELECT * FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()

        if run is None:
            raise HTTPException(
                status_code=404,
                detail="Run not found",
            )

        # Repeating a successful operation does not repeat its effects.
        if run["status"] == target_status:
            return dict(run)

        if run["status"] != expected_status:
            raise HTTPException(
                status_code=409,
                detail=f"Run must have status {expected_status}",
            )

        machine = connection.execute(
            "SELECT * FROM machines WHERE id = ?",
            (run["machine_id"],),
        ).fetchone()

        if machine is None or machine["status"] != expected_machine_status:
            raise HTTPException(
                status_code=409,
                detail="Unexpected machine state",
            )

        connection.execute(
            "UPDATE runs SET status = ? WHERE id = ?",
            (target_status, run_id),
        )

        connection.execute(
            "UPDATE machines SET status = ? WHERE id = ?",
            (target_machine_status, run["machine_id"]),
        )

        updated = connection.execute(
            "SELECT * FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()

    return dict(updated)


@router.post("/runs/{run_id}/start", response_model=RunResponse)
def start_run(run_id: str):
    return transition_run(
        run_id=run_id,
        expected_status="planned",
        target_status="running",
        expected_machine_status="reserved",
        target_machine_status="printing",
    )


@router.post("/runs/{run_id}/complete", response_model=RunResponse)
def complete_run(run_id: str):
    return transition_run(
        run_id=run_id,
        expected_status="running",
        target_status="completed",
        expected_machine_status="printing",
        target_machine_status="available",
    )
