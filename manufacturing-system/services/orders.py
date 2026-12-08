import sqlite3
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(prefix="/orders", tags=["Orders"])

DB_PATH = Path("/data/orders.db")
DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def connect():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


with connect() as connection:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY,
            customer TEXT NOT NULL,
            part_name TEXT NOT NULL,
            model_revision TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)


class OrderCreate(BaseModel):
    customer: str = Field(min_length=1, max_length=200)
    part_name: str = Field(min_length=1, max_length=200)
    model_revision: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, strict=True)


class OrderResponse(OrderCreate):
    id: str
    status: str
    created_at: str


@router.post("", response_model=OrderResponse, status_code=201)
def create_order(payload: OrderCreate):
    order = {
        "id": str(uuid4()),
        **payload.model_dump(),
        "status": "registered",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    with connect() as connection:
        connection.execute("""
            INSERT INTO orders
            (id, customer, part_name, model_revision,
             quantity, status, created_at)
            VALUES
            (:id, :customer, :part_name, :model_revision,
             :quantity, :status, :created_at)
        """, order)

    return order


@router.get("", response_model=list[OrderResponse])
def list_orders():
    with connect() as connection:
        rows = connection.execute(
            "SELECT * FROM orders ORDER BY created_at DESC"
        ).fetchall()

    return [dict(row) for row in rows]


@router.get("/{order_id}", response_model=OrderResponse)
def get_order(order_id: str):
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM orders WHERE id = ?",
            (order_id,),
        ).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail="Order not found")

    return dict(row)
