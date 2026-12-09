"""Concurrent reservation test against running HTTP services."""

import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import test_scenarios as helpers


class ConcurrencyTests(unittest.TestCase):
    api = helpers.ScenarioTests.api
    create_order = helpers.ScenarioTests.create_order
    create_package = helpers.ScenarioTests.create_package
    create_machine = helpers.ScenarioTests.create_machine
    machine_status = helpers.ScenarioTests.machine_status

    def test_two_clients_reserve_one_machine(self):
        order = self.create_order()
        package = self.create_package(order)
        machine = self.create_machine()

        payload = {
            "package_id": package["id"],
            "machine_id": machine["id"],
            "quantity": 1,
        }

        barrier = threading.Barrier(2)

        def reserve():
            request = Request(
                "http://localhost:8003/runs",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )

            barrier.wait(timeout=10)

            try:
                with urlopen(request, timeout=30) as response:
                    return response.status, json.load(response)
            except HTTPError as error:
                try:
                    return error.code, json.loads(error.read().decode())
                finally:
                    error.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(reserve) for _ in range(2)]
            results = [future.result(timeout=45) for future in futures]

        print(
            "Concurrent response statuses:",
            sorted(status for status, _ in results),
            flush=True,
        )

        self.assertEqual(
            sorted(status for status, _ in results),
            [201, 409],
            f"Unexpected concurrent responses: {results}",
        )

        conflict = next(
            body for status, body in results if status == 409
        )
        self.assertEqual(
            conflict["detail"], "Machine is already reserved"
        )

        created = next(
            body for status, body in results if status == 201
        )

        runs = self.api(8003, "GET", "/runs")
        matching = [
            run for run in runs
            if run["machine_id"] == machine["id"]
        ]

        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["id"], created["id"])
        self.assertEqual(
            self.machine_status(machine["id"]), "reserved"
        )

        print(
            "PASS: exactly one run created and machine reserved once.",
            flush=True,
        )

        # Finish the synthetic run to return its machine to available.
        self.api(
            8003, "POST", f"/runs/{created['id']}/start"
        )
        self.api(
            8003, "POST", f"/runs/{created['id']}/complete"
        )
        self.assertEqual(
            self.machine_status(machine["id"]), "available"
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
