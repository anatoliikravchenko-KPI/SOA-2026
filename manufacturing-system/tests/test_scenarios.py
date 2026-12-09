"""API E2E and negative scenarios using synthetic records.

Requires running services on localhost ports 8001-8005.
Created test records remain in the service databases.
"""

import unittest
from uuid import uuid4

import test_full_cycle as helpers


class ScenarioTests(unittest.TestCase):
    api = helpers.FullCycleTest.api

    def create_order(self, quantity=1):
        return self.api(8001, "POST", "/orders", {
            "customer": f"Scenario Customer {uuid4().hex[:12]}",
            "part_name": "Synthetic bracket",
            "model_revision": "scenario-v1",
            "quantity": quantity,
        }, expected=201)

    def create_package(self, order):
        package = self.api(8002, "POST", "/packages", {
            "order_id": order["id"],
            "material": "TITANIUM",
            "file_reference": "synthetic-bracket.stl",
        }, expected=201)
        self.api(
            8002, "POST", f"/packages/{package['id']}/approve"
        )
        return package

    def create_machine(self, material="TITANIUM"):
        return self.api(8003, "POST", "/machines", {
            "name": f"Scenario Machine {uuid4().hex[:12]}",
            "material": material,
        }, expected=201)

    def machine_status(self, machine_id):
        machines = self.api(8003, "GET", "/machines")
        return next(
            item["status"]
            for item in machines
            if item["id"] == machine_id
        )

    def printed_parts(self, quantity=1):
        order = self.create_order(quantity)
        package = self.create_package(order)
        machine = self.create_machine()

        run = self.api(8003, "POST", "/runs", {
            "package_id": package["id"],
            "machine_id": machine["id"],
            "quantity": quantity,
        }, expected=201)

        self.api(8003, "POST", f"/runs/{run['id']}/start")
        self.api(8003, "POST", f"/runs/{run['id']}/complete")
        parts = self.api(
            8003, "POST", f"/runs/{run['id']}/register-parts"
        )

        self.assertEqual(len(parts), quantity)
        return order, parts

    def inspect(self, part_id, result="passed"):
        return self.api(8004, "POST", "/inspections", {
            "part_id": part_id,
            "result": result,
            "inspector": "Scenario Inspector",
            "method": "Visual inspection",
            "notes": f"Synthetic {result} inspection for API testing.",
        }, expected=201)

    def release_payload(self, part_id):
        return {
            "part_id": part_id,
            "authorized_by": "Scenario Quality Manager",
            "notes": "Synthetic release; not for actual medical use.",
        }

    def prepare_and_release(self, part_id):
        self.api(
            8003, "POST", f"/parts/{part_id}/postprocess",
            {"method": "Support removal and polishing"},
        )
        inspection = self.inspect(part_id)
        release = self.api(
            8004, "POST", "/releases",
            self.release_payload(part_id),
        )
        self.assertEqual(release["inspection_id"], inspection["id"])
        return release

    def test_validation_errors_422(self):
        base = {
            "customer": "Validation Customer",
            "part_name": "Synthetic bracket",
            "model_revision": "v1",
            "quantity": 1,
        }

        for quantity in (0, -1, True, "2", 1.5):
            with self.subTest(quantity=quantity):
                self.api(
                    8001, "POST", "/orders",
                    {**base, "quantity": quantity},
                    expected=422,
                )

        self.api(
            8001, "POST", "/orders",
            {**base, "customer": ""},
            expected=422,
        )
        self.api(
            8002, "POST", "/packages", {},
            expected=422,
        )
        self.api(
            8004, "POST", "/inspections",
            {
                "part_id": str(uuid4()),
                "result": "unknown",
                "inspector": "Test",
                "method": "Visual inspection",
                "notes": "Synthetic validation test.",
            },
            expected=422,
        )

    def test_missing_records_404(self):
        missing = str(uuid4())

        cases = [
            (8001, "GET", f"/orders/{missing}"),
            (8001, "GET", f"/orders/{missing}/readiness"),
            (8001, "POST", f"/orders/{missing}/complete"),
            (8002, "GET", f"/packages/{missing}"),
            (8002, "POST", f"/packages/{missing}/approve"),
            (8003, "GET", f"/runs/{missing}"),
            (8003, "POST", f"/runs/{missing}/start"),
            (8003, "POST", f"/runs/{missing}/register-parts"),
            (8003, "GET", f"/parts/{missing}"),
            (8004, "GET", f"/inspections/{missing}"),
            (8005, "GET", f"/traceability/parts/{missing}"),
        ]

        for port, method, path in cases:
            with self.subTest(path=path):
                self.api(port, method, path, expected=404)

        self.api(
            8002, "POST", "/packages",
            {
                "order_id": missing,
                "material": "TITANIUM",
                "file_reference": "missing-order.stl",
            },
            expected=404,
        )

    def test_material_mismatch_preserves_machine(self):
        order = self.create_order()
        package = self.create_package(order)
        machine = self.create_machine("ALUMINIUM")

        error = self.api(8003, "POST", "/runs", {
            "package_id": package["id"],
            "machine_id": machine["id"],
            "quantity": 1,
        }, expected=409)

        self.assertEqual(
            error["detail"],
            "Machine does not support package material",
        )
        self.assertEqual(
            self.machine_status(machine["id"]), "available"
        )

        runs = self.api(8003, "GET", "/runs")
        self.assertFalse(any(
            run["machine_id"] == machine["id"]
            for run in runs
        ))

    def test_two_parts_partial_then_complete_e2e(self):
        order, parts = self.printed_parts(quantity=2)
        order_id = order["id"]

        self.prepare_and_release(parts[0]["id"])

        readiness = self.api(
            8001, "GET", f"/orders/{order_id}/readiness"
        )
        self.assertEqual(readiness["ready_parts"], 1)
        self.assertFalse(readiness["ready_to_complete"])

        self.api(
            8001, "POST", f"/orders/{order_id}/complete",
            expected=409,
        )
        unchanged = self.api(
            8001, "GET", f"/orders/{order_id}"
        )
        self.assertEqual(unchanged["status"], "registered")

        self.prepare_and_release(parts[1]["id"])

        readiness = self.api(
            8001, "GET", f"/orders/{order_id}/readiness"
        )
        self.assertEqual(readiness["ready_parts"], 2)
        self.assertTrue(readiness["ready_to_complete"])

        completed = self.api(
            8001, "POST", f"/orders/{order_id}/complete"
        )
        self.assertEqual(completed["status"], "completed")

        for part in parts:
            trace = self.api(
                8005, "GET", f"/traceability/parts/{part['id']}"
            )
            self.assertTrue(trace["links_consistent"])
            self.assertEqual(trace["order"]["status"], "completed")

    def test_failed_reinspection_blocks_old_release_e2e(self):
        order, parts = self.printed_parts()
        part_id = parts[0]["id"]
        order_id = order["id"]

        old_release = self.prepare_and_release(part_id)
        self.inspect(part_id, result="failed")

        readiness = self.api(
            8001, "GET", f"/orders/{order_id}/readiness"
        )
        self.assertFalse(readiness["ready_to_complete"])
        self.assertIn(
            "latest_inspection_not_passed",
            readiness["parts"][0]["blocking_reasons"],
        )

        self.api(
            8004, "POST", "/releases",
            self.release_payload(part_id),
            expected=409,
        )
        self.api(
            8001, "POST", f"/orders/{order_id}/complete",
            expected=409,
        )

        # A simulated passed reinspection still needs a new release.
        passed = self.inspect(part_id, result="passed")
        readiness = self.api(
            8001, "GET", f"/orders/{order_id}/readiness"
        )
        self.assertFalse(readiness["ready_to_complete"])
        self.assertIn(
            "release_for_latest_inspection_required",
            readiness["parts"][0]["blocking_reasons"],
        )

        new_release = self.api(
            8004, "POST", "/releases",
            self.release_payload(part_id),
        )
        self.assertNotEqual(new_release["id"], old_release["id"])
        self.assertEqual(
            new_release["inspection_id"], passed["id"]
        )

        completed = self.api(
            8001, "POST", f"/orders/{order_id}/complete"
        )
        self.assertEqual(completed["status"], "completed")

    def test_conflicting_repeated_requests_409(self):
        order, parts = self.printed_parts()
        part_id = parts[0]["id"]
        release = self.prepare_and_release(part_id)

        before = self.api(8003, "GET", f"/parts/{part_id}")

        self.api(
            8003, "POST", f"/parts/{part_id}/postprocess",
            {"method": "Another method"},
            expected=409,
        )

        after = self.api(8003, "GET", f"/parts/{part_id}")
        self.assertEqual(before, after)

        conflicting = {
            **self.release_payload(part_id),
            "authorized_by": "Another Quality Manager",
        }
        self.api(
            8004, "POST", "/releases", conflicting,
            expected=409,
        )

        releases = self.api(
            8004, "GET", f"/releases?part_id={part_id}"
        )
        self.assertEqual(len(releases), 1)
        self.assertEqual(releases[0]["id"], release["id"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
