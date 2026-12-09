"""Server-side orchestration E2E tests against running services."""

import unittest
from uuid import uuid4

import test_scenarios as helpers


class OrchestrationTests(unittest.TestCase):
    api = helpers.ScenarioTests.api
    create_machine = helpers.ScenarioTests.create_machine
    machine_status = helpers.ScenarioTests.machine_status

    def payload(self, machine_id):
        return {
            "request_key": f"workflow-test-{uuid4().hex}",
            "customer": "Workflow Test Customer",
            "part_name": "Synthetic bracket",
            "model_revision": "workflow-test-v1",
            "quantity": 2,
            "material": "TITANIUM",
            "file_reference": "synthetic-workflow-bracket.stl",
            "machine_id": machine_id,
            "demo_mode": True,
        }

    def test_success_and_repeated_requests(self):
        machine = self.create_machine()
        payload = self.payload(machine["id"])

        workflow = self.api(8006, "POST", "/workflows", payload)
        self.assertEqual(workflow["status"], "pending")

        result = self.api(
            8006, "POST",
            f"/workflows/{workflow['id']}/execute",
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["current_step"], "parts_registered")
        self.assertIsNone(result["error"])

        context = result["context"]
        self.assertEqual(len(context["part_ids"]), 2)

        repeated_create = self.api(
            8006, "POST", "/workflows", payload
        )
        repeated_execute = self.api(
            8006, "POST",
            f"/workflows/{workflow['id']}/execute",
        )
        self.assertEqual(repeated_create, result)
        self.assertEqual(repeated_execute, result)

        order = self.api(
            8001, "GET", f"/orders/{context['order_id']}"
        )
        self.assertEqual(order["status"], "registered")

        for part_id in context["part_ids"]:
            part = self.api(8003, "GET", f"/parts/{part_id}")
            self.assertEqual(part["status"], "printed")
            self.assertEqual(part["order_id"], order["id"])

            inspections = self.api(
                8004, "GET", f"/inspections?part_id={part_id}"
            )
            self.assertEqual(inspections, [])

        runs = self.api(8003, "GET", "/runs")
        matching = [
            run for run in runs
            if run["machine_id"] == machine["id"]
        ]
        self.assertEqual(len(matching), 1)
        self.assertEqual(
            self.machine_status(machine["id"]), "available"
        )
        print("PASS: orchestration completed without duplicate execution.")

    def test_request_key_conflict(self):
        machine = self.create_machine()
        payload = self.payload(machine["id"])

        original = self.api(8006, "POST", "/workflows", payload)

        self.api(
            8006, "POST", "/workflows",
            {**payload, "quantity": 3},
            expected=409,
        )

        unchanged = self.api(
            8006, "GET", f"/workflows/{original['id']}"
        )
        self.assertEqual(unchanged, original)
        self.assertEqual(unchanged["status"], "pending")
        print("PASS: conflicting input did not modify the workflow.")

    def test_material_failure_blocks_reexecution(self):
        machine = self.create_machine("ALUMINIUM")
        payload = self.payload(machine["id"])

        workflow = self.api(8006, "POST", "/workflows", payload)
        result = self.api(
            8006, "POST",
            f"/workflows/{workflow['id']}/execute",
        )

        # HTTP 200 returns workflow state, not business success.
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["current_step"], "plan_run")
        self.assertEqual(result["error"]["http_status"], 409)
        self.assertIn("order_id", result["context"])
        self.assertIn("package_id", result["context"])
        self.assertNotIn("run_id", result["context"])

        self.api(
            8006, "POST",
            f"/workflows/{workflow['id']}/execute",
            expected=409,
        )

        unchanged = self.api(
            8006, "GET", f"/workflows/{workflow['id']}"
        )
        self.assertEqual(unchanged, result)

        self.assertEqual(
            self.machine_status(machine["id"]), "available"
        )
        runs = self.api(8003, "GET", "/runs")
        self.assertFalse(any(
            run["machine_id"] == machine["id"] for run in runs
        ))
        print("PASS: failed workflow retained context and blocked reexecution.")


if __name__ == "__main__":
    unittest.main(verbosity=2)
