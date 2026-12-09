"""Isolated dependency-failure tests. No database writes or real HTTP calls."""

import unittest
from unittest.mock import MagicMock, patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services.history import router, fetch


class DependencyFailureTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def response(self, status=200, **kwargs):
        return httpx.Response(
            status,
            request=httpx.Request(
                "GET", "http://production-service:8000/parts/test-part"
            ),
            **kwargs,
        )

    def assert_api_failure(self, expected, response=None, error=None):
        dependency = MagicMock()

        if error is not None:
            dependency.get.side_effect = error
        else:
            dependency.get.return_value = response

        with patch("services.history.httpx.Client") as factory:
            factory.return_value.__enter__.return_value = dependency

            result = self.client.get(
                "/traceability/parts/test-part"
            )

        self.assertEqual(
            result.status_code, expected, result.text
        )
        self.assertIn("detail", result.json())
        self.assertNotIn("part", result.json())
        dependency.get.assert_called_once()
        print(
            f"PASS: controlled HTTP {expected}: {result.json()}",
            flush=True,
        )

    def test_connection_failure_returns_503(self):
        self.assert_api_failure(
            503,
            error=httpx.ConnectError("Synthetic connection failure"),
        )

    def test_timeout_returns_503(self):
        self.assert_api_failure(
            503,
            error=httpx.ReadTimeout("Synthetic timeout"),
        )

    def test_upstream_500_returns_502(self):
        self.assert_api_failure(
            502,
            response=self.response(500, json={"detail": "Synthetic failure"}),
        )

    def test_invalid_json_returns_502(self):
        self.assert_api_failure(
            502,
            response=self.response(
                200,
                content=b"not-json",
                headers={"Content-Type": "application/json"},
            ),
        )

    def test_missing_part_returns_404(self):
        self.assert_api_failure(
            404,
            response=self.response(404, json={"detail": "Part not found"}),
        )

    def test_invalid_record_structure_returns_502(self):
        self.assert_api_failure(
            502,
            response=self.response(200, json={"id": 123}),
        )

    def test_request_can_succeed_after_temporary_failure(self):
        dependency = MagicMock()
        expected_record = {"id": "test-part"}

        dependency.get.side_effect = [
            httpx.ConnectError("Synthetic temporary failure"),
            self.response(200, json=expected_record),
        ]

        # The application does not retry automatically.
        # These are two explicit calls to the dependency adapter.
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as captured:
            fetch(dependency, "http://synthetic/parts/test-part", "test-service")

        self.assertEqual(captured.exception.status_code, 503)

        recovered = fetch(
            dependency, "http://synthetic/parts/test-part", "test-service"
        )

        self.assertEqual(recovered, expected_record)
        self.assertEqual(dependency.get.call_count, 2)
        print("PASS: a new explicit request succeeds after recovery.", flush=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
