import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

import requests
import collector


class DiscoveryDiagnosticsTests(unittest.TestCase):

    def setUp(self):
        collector.reset_ao3_transport_state()

        self.addCleanup(
            collector.reset_ao3_transport_state
        )

        sleep_patch = patch(
            "collector.time.sleep"
        )

        sleep_patch.start()
        self.addCleanup(sleep_patch.stop)

        request_patch = patch(
            "collector.requests.get"
        )

        self.mock_get = request_patch.start()

        self.addCleanup(request_patch.stop)

    def make_response(
        self,
        status_code,
        body,
        headers=None,
    ):
        response = Mock()

        response.status_code = status_code

        response.headers = (
            headers if headers is not None else {}
        )

        response.text = body

        response.url = (
            "https://archiveofourown.org/works/search"
        )

        return response

    def test_503_diagnostics_preserve_failure(self):
        response = self.make_response(
            503,
            """
            <html>
              <title>Service Unavailable</title>
              <body>Temporarily unavailable</body>
            </html>
            """,
            {
                "Server": "cloudflare",
                "CF-Ray": "simulated-ray-id",
                "Retry-After": "7200",
                "Content-Type": "text/html",
                "Set-Cookie": "private-cookie-value",
            },
        )

        self.mock_get.return_value = response

        output = io.StringIO()

        with redirect_stdout(output):
            with self.assertRaises(
                collector.AO3HTTPError
            ) as context:
                collector.fetch_user_works(
                    "test_author"
                )

        logs = output.getvalue()

        self.assertIn("status=503", logs)
        self.assertIn("elapsed=", logs)
        self.assertIn("simulated-ray-id", logs)
        self.assertIn("service_unavailable", logs)
        self.assertIn("Service Unavailable", logs)

        self.assertNotIn(
            "private-cookie-value",
            logs,
        )

        self.assertEqual(
            context.exception.retry_after,
            7200,
        )

        self.assertEqual(
            context.exception.attempts,
            1,
        )

        self.mock_get.assert_called_once()

        response.close.assert_called_once()

    def test_cloudflare_challenge_indicators(self):
        response = self.make_response(
            503,
            """
            <html>
              <title>Just a moment...</title>
              <body>Verify you are human</body>
            </html>
            """,
            {
                "CF-Mitigated": "challenge",
                "Content-Type": "text/html",
            },
        )

        self.mock_get.return_value = response

        output = io.StringIO()

        with redirect_stdout(output):
            with self.assertRaises(
                collector.AO3HTTPError
            ):
                collector.fetch_user_works(
                    "test_author"
                )

        logs = output.getvalue()

        self.assertIn(
            "cloudflare_challenge",
            logs,
        )

        self.assertIn(
            "CF-Mitigated='challenge'",
            logs,
        )

        self.mock_get.assert_called_once()

    def test_consent_prompt_indicator(self):
        response = self.make_response(
            200,
            """
            <html>
              <title>Search Works</title>
              <body>
                <button>
                  I agree/consent to these Terms
                </button>
              </body>
            </html>
            """,
        )

        self.mock_get.return_value = response

        output = io.StringIO()

        with redirect_stdout(output):
            works = collector.fetch_user_works(
                "test_author"
            )

        self.assertIn(
            "consent_prompt",
            output.getvalue(),
        )

        self.assertEqual(works, [])

        self.mock_get.assert_called_once()

    def test_timeout_diagnostics(self):
        self.mock_get.side_effect = (
            requests.ReadTimeout(
                "Simulated timeout"
            )
        )

        output = io.StringIO()

        with redirect_stdout(output):
            with self.assertRaises(RuntimeError):
                collector.fetch_user_works(
                    "test_author"
                )

        logs = output.getvalue()

        self.assertIn(
            "exception=ReadTimeout",
            logs,
        )

        self.assertIn("elapsed=", logs)

        self.mock_get.assert_called_once()

    def test_logging_failure_preserves_response(self):
        response = self.make_response(
            200,
            """
            <html>
              <li class="work blurb">
                <h4 class="heading">
                  <a href="/works/123">
                    Test Work
                  </a>
                </h4>
              </li>
            </html>
            """,
        )

        self.mock_get.return_value = response

        with patch(
            "collector.log_ao3_search_response",
            side_effect=RuntimeError(
                "Simulated logging failure"
            ),
        ):
            output = io.StringIO()

            with redirect_stdout(output):
                works = collector.fetch_user_works(
                    "test_author"
                )

        self.assertIn(
            "diagnostics unavailable",
            output.getvalue(),
        )

        self.assertEqual(len(works), 1)

        self.assertEqual(
            works[0]["ao3_work_id"],
            123,
        )

        self.mock_get.assert_called_once()


if __name__ == "__main__":
    unittest.main()