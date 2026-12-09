"""Integration test for the educational manufacturing prototype.

Requires five running services on localhost ports 8001-8005.
Each execution creates new synthetic records and does not delete them.
"""

import json
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from uuid import uuid4


class FullCycleTest(unittest.TestCase):
    def api(self, port, method, path, payload=None, expected=200):
        body = None if payload is None else json.dumps(payload).encode()
        request = Request(
            f"http://localhost:{port}{path}",
            data=body,
            headers={"Content-Type": "application/json"},
            method=method,
        )

        try:
            with urlopen(request, timeout=30) as response:
                status = response.status
                data = json.load(response)
        except HTTPError as error:
            try:
                status = error.code
                data = json.loads(error.read().decode())
            finally:
                error.close()

        self.assertEqual(
            status,
            expected,
            f"{method} {path}: expected {expected}, got {status}: {data}",
        )
        print(f"PASS HTTP {status}: {method} {path}", flush=True)
        return data

    def check(self, condition, message):
        self.assertTrue(condition, message)
        print(f"PASS: {message}", flush=True)

    def test_full_cycle(self):
        token = uuid4().hex[:12]

        # Verify that all APIs respond before creating records.
        for port in range(8001, 8006):
            health = self.api(port, "GET", "/health")
            self.check(health["status"] == "ok", f"Health check on {port}")

        order = self.api(8001, "POST", "/orders", {
            "customer": f"Test Customer {token}",
            "part_name": "Demo bracket",
            "model_revision": "test-v1",
            "quantity": 1,
        }, expected=201)
        order_id = order["id"]
        print(f"TEST ORDER ID: {order_id}", flush=True)

        self.api(
            8001, "POST", f"/orders/{order_id}/complete",
            expected=409,
        )

        package = self.api(8002, "POST", "/packages", {
            "order_id": order_id,
            "material": "TITANIUM",
            "file_reference": "demo-bracket-test-v1.stl",
        }, expected=201)

        self.check(
            package["model_revision"] == order["model_revision"],
            "Package inherits order revision",
        )

        machine = self.api(8003, "POST", "/machines", {
            "name": f"Test Machine {token}",
            "material": "TITANIUM",
        }, expected=201)

        run_payload = {
            "package_id": package["id"],
            "machine_id": machine["id"],
            "quantity": 1,
        }

        self.api(
            8003, "POST", "/runs", run_payload,
            expected=409,
        )

        approved = self.api(
            8002, "POST", f"/packages/{package['id']}/approve",
        )
        self.check(approved["status"] == "approved", "Package approved")

        run = self.api(
            8003, "POST", "/runs", run_payload,
            expected=201,
        )
        run_id = run["id"]

        # A second run cannot reserve the same busy machine.
        self.api(
            8003, "POST", "/runs", run_payload,
            expected=409,
        )

        machines = self.api(8003, "GET", "/machines")
        current_machine = next(
            item for item in machines if item["id"] == machine["id"]
        )
        self.check(
            current_machine["status"] == "reserved",
            "Machine reserved after planning",
        )

        self.api(
            8003, "POST", f"/runs/{run_id}/complete",
            expected=409,
        )
        self.api(
            8003, "POST", f"/runs/{run_id}/register-parts",
            expected=409,
        )

        started = self.api(8003, "POST", f"/runs/{run_id}/start")
        repeated_start = self.api(8003, "POST", f"/runs/{run_id}/start")
        self.check(
            started == repeated_start and started["status"] == "running",
            "Repeated start returns the same running run",
        )

        completed = self.api(8003, "POST", f"/runs/{run_id}/complete")
        repeated_complete = self.api(
            8003, "POST", f"/runs/{run_id}/complete",
        )
        self.check(
            completed == repeated_complete
            and completed["status"] == "completed",
            "Repeated print completion returns the same run",
        )

        machines = self.api(8003, "GET", "/machines")
        current_machine = next(
            item for item in machines if item["id"] == machine["id"]
        )
        self.check(
            current_machine["status"] == "available",
            "Machine available after print completion",
        )

        parts = self.api(
            8003, "POST", f"/runs/{run_id}/register-parts",
        )
        repeated_parts = self.api(
            8003, "POST", f"/runs/{run_id}/register-parts",
        )
        self.check(
            len(parts) == 1 and parts == repeated_parts,
            "Repeated registration does not duplicate parts",
        )
        part_id = parts[0]["id"]

        inspection_payload = {
            "part_id": part_id,
            "result": "passed",
            "inspector": "Test Inspector",
            "method": "Visual inspection",
            "notes": "Synthetic inspection for integration testing.",
        }

        self.api(
            8004, "POST", "/inspections", inspection_payload,
            expected=409,
        )

        postprocess_payload = {
            "method": "Support removal and surface finishing"
        }
        processed = self.api(
            8003, "POST", f"/parts/{part_id}/postprocess",
            postprocess_payload,
        )
        repeated_processed = self.api(
            8003, "POST", f"/parts/{part_id}/postprocess",
            postprocess_payload,
        )
        self.check(
            processed == repeated_processed,
            "Repeated postprocessing preserves the original record",
        )

        release_payload = {
            "part_id": part_id,
            "authorized_by": "Test Quality Manager",
            "notes": "Synthetic demo release; not for actual medical use.",
        }

        self.api(
            8004, "POST", "/releases", release_payload,
            expected=409,
        )

        failed_payload = {
            **inspection_payload,
            "result": "failed",
            "notes": "Synthetic failed inspection to test release blocking.",
        }
        self.api(
            8004, "POST", "/inspections", failed_payload,
            expected=201,
        )
        self.api(
            8004, "POST", "/releases", release_payload,
            expected=409,
        )

        # Explicit simulated reinspection, not an actual quality assessment.
        passed = self.api(
            8004, "POST", "/inspections", inspection_payload,
            expected=201,
        )

        self.api(
            8001, "POST", f"/orders/{order_id}/complete",
            expected=409,
        )

        release = self.api(8004, "POST", "/releases", release_payload)
        repeated_release = self.api(
            8004, "POST", "/releases", release_payload,
        )
        self.check(
            release == repeated_release
            and release["inspection_id"] == passed["id"],
            "Release uses the latest passed inspection without duplication",
        )

        readiness = self.api(
            8001, "GET", f"/orders/{order_id}/readiness",
        )
        self.check(
            readiness["ready_to_complete"]
            and readiness["ready_parts"] == 1,
            "All required test parts are ready",
        )

        final_order = self.api(
            8001, "POST", f"/orders/{order_id}/complete",
        )
        repeated_order = self.api(
            8001, "POST", f"/orders/{order_id}/complete",
        )
        self.check(
            final_order == repeated_order
            and final_order["status"] == "completed",
            "Order completion is repeatable without changing the record",
        )

        trace = self.api(
            8005, "GET", f"/traceability/parts/{part_id}",
        )
        self.check(
            trace["links_consistent"]
            and trace["order"]["id"] == order_id
            and trace["order"]["status"] == "completed"
            and len(trace["inspections"]) == 2
            and len(trace["releases"]) == 1,
            "Final traceability contains consistent test records",
        )

        print(f"\nFULL CYCLE PASSED. Test order: {order_id}", flush=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
