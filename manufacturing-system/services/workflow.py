import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

router = APIRouter(prefix="/workflows", tags=["Orchestration"])
DB_PATH = Path("/data/workflows.db")
DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def connect():
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


with connect() as db:
    db.execute("""
        CREATE TABLE IF NOT EXISTS workflows (
            id TEXT PRIMARY KEY,
            request_key TEXT NOT NULL UNIQUE,
            request_json TEXT NOT NULL,
            status TEXT NOT NULL,
            current_step TEXT NOT NULL,
            context_json TEXT NOT NULL,
            error_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)


class WorkflowCreate(BaseModel):
    request_key: str = Field(min_length=1, max_length=100)
    customer: str = Field(min_length=1, max_length=200)
    part_name: str = Field(min_length=1, max_length=200)
    model_revision: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, strict=True)
    material: str = Field(min_length=1, max_length=100)
    file_reference: str = Field(min_length=1, max_length=500)
    machine_id: str = Field(min_length=1, max_length=100)
    demo_mode: Literal[True]

    @field_validator(
        "request_key", "customer", "part_name", "model_revision",
        "material", "file_reference", "machine_id",
    )
    @classmethod
    def reject_blank(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Value must not be blank")
        return value


def decode(row):
    result = dict(row)
    result["request"] = json.loads(result.pop("request_json"))
    result["context"] = json.loads(result.pop("context_json"))
    error = result.pop("error_json")
    result["error"] = json.loads(error) if error else None
    return result


@router.post("")
def create_workflow(payload: WorkflowCreate):
    request_json = json.dumps(
        payload.model_dump(), sort_keys=True, ensure_ascii=False
    )
    now = datetime.now(timezone.utc).isoformat()

    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT * FROM workflows WHERE request_key = ?",
            (payload.request_key,),
        ).fetchone()

        if existing:
            if existing["request_json"] != request_json:
                raise HTTPException(
                    409, "Request key already used with different input"
                )
            return decode(existing)

        workflow_id = str(uuid4())
        db.execute("""
            INSERT INTO workflows (
                id, request_key, request_json, status, current_step,
                context_json, error_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            workflow_id, payload.request_key, request_json,
            "pending", "not_started", "{}", None, now, now,
        ))
        row = db.execute(
            "SELECT * FROM workflows WHERE id = ?", (workflow_id,)
        ).fetchone()

    return decode(row)


@router.get("")
def list_workflows():
    with connect() as db:
        rows = db.execute(
            "SELECT * FROM workflows ORDER BY created_at DESC"
        ).fetchall()
    return [decode(row) for row in rows]


@router.get("/{workflow_id}")
def get_workflow(workflow_id: str):
    with connect() as db:
        row = db.execute(
            "SELECT * FROM workflows WHERE id = ?", (workflow_id,)
        ).fetchone()
    if row is None:
        raise HTTPException(404, "Workflow not found")
    return decode(row)

# Workflow execution is synchronous and explicitly demo-only.
import os
import httpx

ORDER_URL = os.getenv("ORDER_SERVICE_URL", "http://order-service:8000")
PREPARATION_URL = os.getenv(
    "PREPARATION_SERVICE_URL", "http://preparation-service:8000"
)
PRODUCTION_URL = os.getenv(
    "PRODUCTION_SERVICE_URL", "http://production-service:8000"
)


class StepFailure(Exception):
    def __init__(self, state, detail):
        self.state = state
        self.detail = detail


def save_execution(workflow_id, status, step, context, error=None):
    with connect() as db:
        db.execute("""
            UPDATE workflows
            SET status = ?, current_step = ?, context_json = ?,
                error_json = ?, updated_at = ?
            WHERE id = ?
        """, (
            status,
            step,
            json.dumps(context),
            json.dumps(error) if error else None,
            datetime.now(timezone.utc).isoformat(),
            workflow_id,
        ))


@router.post("/{workflow_id}/execute")
def execute_workflow(workflow_id: str):
    # Claim once. No database lock is held during remote HTTP calls.
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT * FROM workflows WHERE id = ?", (workflow_id,)
        ).fetchone()

        if row is None:
            raise HTTPException(404, "Workflow not found")

        if row["status"] == "completed":
            return decode(row)

        if row["status"] != "pending":
            raise HTTPException(
                409,
                "Workflow already attempted; inspect its state before recovery",
            )

        db.execute("""
            UPDATE workflows
            SET status = 'running', updated_at = ?
            WHERE id = ?
        """, (
            datetime.now(timezone.utc).isoformat(),
            workflow_id,
        ))

    request = json.loads(row["request_json"])
    context = {}
    step = "not_started"

    def post(client, name, url, payload=None, expected=200):
        nonlocal step
        step = name
        # Persist the attempt before sending a side-effecting command.
        save_execution(workflow_id, "running", step, context)

        try:
            response = client.post(url, json=payload)
        except httpx.RequestError as error:
            raise StepFailure("needs_review", {
                "kind": "transport_error",
                "message": str(error),
                "outcome": "unknown; command is not retried automatically",
            })

        if response.status_code != expected:
            state = (
                "failed" if 400 <= response.status_code < 500
                else "needs_review"
            )
            raise StepFailure(state, {
                "kind": "upstream_response",
                "http_status": response.status_code,
                "body": response.text[:2000],
            })

        try:
            return response.json()
        except ValueError:
            raise StepFailure("needs_review", {
                "kind": "invalid_json",
                "outcome": "command may already have succeeded",
            })

    def check_record(record, expected_status=None):
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("id"), str)
            or not record["id"]
            or (
                expected_status is not None
                and record.get("status") != expected_status
            )
        ):
            raise StepFailure("needs_review", {
                "kind": "invalid_record",
                "outcome": "command may already have succeeded",
            })

    try:
        with httpx.Client(timeout=10) as client:
            order = post(client, "create_order", f"{ORDER_URL}/orders", {
                "customer": request["customer"],
                "part_name": request["part_name"],
                "model_revision": request["model_revision"],
                "quantity": request["quantity"],
            }, expected=201)
            check_record(order, "registered")
            context["order_id"] = order["id"]

            package = post(
                client, "create_package", f"{PREPARATION_URL}/packages", {
                    "order_id": order["id"],
                    "material": request["material"],
                    "file_reference": request["file_reference"],
                }, expected=201,
            )
            check_record(package, "draft")
            context["package_id"] = package["id"]

            approved = post(
                client, "approve_demo_package",
                f"{PREPARATION_URL}/packages/{package['id']}/approve",
            )
            check_record(approved, "approved")

            run = post(client, "plan_run", f"{PRODUCTION_URL}/runs", {
                "package_id": package["id"],
                "machine_id": request["machine_id"],
                "quantity": request["quantity"],
            }, expected=201)
            check_record(run, "planned")
            context["run_id"] = run["id"]

            started = post(
                client, "start_demo_print",
                f"{PRODUCTION_URL}/runs/{run['id']}/start",
            )
            check_record(started, "running")

            completed = post(
                client, "complete_demo_print",
                f"{PRODUCTION_URL}/runs/{run['id']}/complete",
            )
            check_record(completed, "completed")

            parts = post(
                client, "register_parts",
                f"{PRODUCTION_URL}/runs/{run['id']}/register-parts",
            )

            if not isinstance(parts, list) or len(parts) != request["quantity"]:
                raise StepFailure("needs_review", {
                    "kind": "unexpected_parts",
                })

            for part in parts:
                check_record(part, "printed")

            context["part_ids"] = [part["id"] for part in parts]

        save_execution(
            workflow_id, "completed", "parts_registered", context
        )

    except StepFailure as error:
        save_execution(
            workflow_id, error.state, step, context, error.detail
        )

    return get_workflow(workflow_id)
