import os
import sqlite3
import time
from datetime import datetime, timezone

import pika

DB_PATH = "/data/quality.db"
EXCHANGE = "manufacturing.events"


def connect_db():
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def declare_topology(channel):
    channel.exchange_declare(
        exchange=EXCHANGE,
        exchange_type="topic",
        durable=True,
    )

    # Declare subscriber queues before publishing.
    # Events can wait even when consumers have not started.
    for queue in ("audit.inspections", "notifications.inspections"):
        channel.queue_declare(queue=queue, durable=True)
        channel.queue_bind(
            exchange=EXCHANGE,
            queue=queue,
            routing_key="inspection.recorded",
        )


def run():
    while True:
        broker = None
        try:
            credentials = pika.PlainCredentials(
                os.environ["RABBITMQ_USER"],
                os.environ["RABBITMQ_PASSWORD"],
            )
            parameters = pika.ConnectionParameters(
                host=os.getenv("RABBITMQ_HOST", "rabbitmq"),
                credentials=credentials,
                heartbeat=60,
                blocked_connection_timeout=15,
                socket_timeout=10,
                connection_attempts=1,
            )

            broker = pika.BlockingConnection(parameters)
            channel = broker.channel()
            declare_topology(channel)
            channel.confirm_delivery()
            print("Publisher connected; queues declared.", flush=True)

            while True:
                with connect_db() as connection:
                    rows = connection.execute("""
                        SELECT * FROM outbox
                        WHERE published_at IS NULL
                        ORDER BY created_at, event_id
                        LIMIT 50
                    """).fetchall()

                for event in rows:
                    channel.basic_publish(
                        exchange=EXCHANGE,
                        routing_key=event["event_type"],
                        body=event["payload_json"].encode("utf-8"),
                        mandatory=True,
                        properties=pika.BasicProperties(
                            content_type="application/json",
                            delivery_mode=2,
                            message_id=event["event_id"],
                            type=event["event_type"],
                        ),
                    )

                    # Reached only after broker confirmation.
                    with connect_db() as connection:
                        connection.execute("""
                            UPDATE outbox
                            SET published_at = ?
                            WHERE event_id = ? AND published_at IS NULL
                        """, (
                            datetime.now(timezone.utc).isoformat(),
                            event["event_id"],
                        ))

                    print(
                        f"Published event {event['event_id']}",
                        flush=True,
                    )

                broker.process_data_events(time_limit=1)

        except (pika.exceptions.AMQPError, sqlite3.Error, OSError) as error:
            print(
                f"Publisher retry in 3 seconds: {type(error).__name__}: {error}",
                flush=True,
            )
            time.sleep(3)
        finally:
            if broker is not None and broker.is_open:
                try:
                    broker.close()
                except pika.exceptions.AMQPError:
                    pass


if __name__ == "__main__":
    run()
