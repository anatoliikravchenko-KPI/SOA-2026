import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import pika

ROLE = os.environ["WORKER_ROLE"]
if ROLE not in ("audit", "notifications"):
    raise ValueError("Invalid worker role")

QUEUE = f"{ROLE}.inspections"
DB_PATH = Path(f"/data/{ROLE}.db")
DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def connect_db():
    return sqlite3.connect(DB_PATH, timeout=10)


with connect_db() as db:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS processed_events (
            event_id TEXT PRIMARY KEY,
            processed_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS records (
            event_id TEXT PRIMARY KEY,
            inspection_id TEXT NOT NULL,
            part_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            result TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
    """)


def handle(channel, method, properties, body):
    try:
        event = json.loads(body)
        if not isinstance(event, dict):
            raise ValueError("Event must be an object")
        if (
            event.get("event_type") != "inspection.recorded"
            or event.get("schema_version") != 1
            or not isinstance(event.get("event_id"), str)
            or not event["event_id"].strip()
        ):
            raise ValueError("Invalid event envelope")

        payload = event.get("payload")
        if not isinstance(payload, dict):
            raise ValueError("Invalid payload")
        for field in ("inspection_id", "part_id", "order_id", "result"):
            if not isinstance(payload.get(field), str) or not payload[field]:
                raise ValueError(f"Invalid field: {field}")
        if payload["result"] not in ("passed", "failed"):
            raise ValueError("Invalid inspection result")
    except (ValueError, TypeError, UnicodeDecodeError) as error:
        print(f"Rejected malformed event: {error}", flush=True)
        channel.basic_nack(method.delivery_tag, requeue=False)
        return

    now = datetime.now(timezone.utc).isoformat()

    # Database exceptions escape the callback: connection closes,
    # leaving the message unacknowledged for redelivery.
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        cursor = db.execute(
            "INSERT OR IGNORE INTO processed_events VALUES (?, ?)",
            (event["event_id"], now),
        )

        if cursor.rowcount:
            if ROLE == "audit" or payload["result"] == "failed":
                message = (
                    "Inspection event recorded."
                    if ROLE == "audit"
                    else "Demo alert: failed inspection requires quality review."
                )
                db.execute("""
                    INSERT INTO records (
                        event_id, inspection_id, part_id, order_id,
                        result, message, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (
                    event["event_id"],
                    payload["inspection_id"],
                    payload["part_id"],
                    payload["order_id"],
                    payload["result"],
                    message,
                    now,
                ))
            outcome = "processed"
        else:
            outcome = "duplicate ignored"

    channel.basic_ack(method.delivery_tag)
    print(f"{ROLE}: {event['event_id']} {outcome}", flush=True)


def run():
    while True:
        broker = None
        try:
            broker = pika.BlockingConnection(
                pika.ConnectionParameters(
                    host=os.getenv("RABBITMQ_HOST", "rabbitmq"),
                    credentials=pika.PlainCredentials(
                        os.environ["RABBITMQ_USER"],
                        os.environ["RABBITMQ_PASSWORD"],
                    ),
                    heartbeat=60,
                    blocked_connection_timeout=15,
                    socket_timeout=10,
                )
            )
            channel = broker.channel()
            channel.exchange_declare(
                exchange="manufacturing.events",
                exchange_type="topic",
                durable=True,
            )
            channel.queue_declare(queue=QUEUE, durable=True)
            channel.queue_bind(
                exchange="manufacturing.events",
                queue=QUEUE,
                routing_key="inspection.recorded",
            )
            channel.basic_qos(prefetch_count=1)
            channel.basic_consume(
                queue=QUEUE,
                on_message_callback=handle,
                auto_ack=False,
            )
            print(f"{ROLE}: consuming {QUEUE}", flush=True)
            channel.start_consuming()
        except (pika.exceptions.AMQPError, sqlite3.Error, OSError) as error:
            print(f"{ROLE}: retry after error: {error}", flush=True)
        finally:
            if broker is not None and broker.is_open:
                try:
                    broker.close()
                except pika.exceptions.AMQPError:
                    pass
        time.sleep(3)


if __name__ == "__main__":
    run()
