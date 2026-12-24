import io
import unittest

from contextlib import redirect_stdout
from types import SimpleNamespace

import collector


class DiscoveryErrorBodyTests(unittest.TestCase):

    def capture_diagnostics(
        self,
        status_code,
        content_type,
        body,
    ):
        response = SimpleNamespace(
            status_code=status_code,
            headers={
                "Content-Type": content_type,
            },
            text=body,
        )

        output = io.StringIO()

        with redirect_stdout(output):
            collector.log_ao3_search_response(
                response,
                0.25,
            )

        return output.getvalue()

    def test_plain_text_errors_captured(self):
        for status_code in (429, 503):
            with self.subTest(
                status_code=status_code
            ):
                logs = self.capture_diagnostics(
                    status_code,
                    "text/plain; charset=utf-8",
                    "Simulated server error.",
                )

                self.assertIn(
                    "error_body='Simulated server error.'",
                    logs,
                )

                self.assertIn(
                    "truncated=False",
                    logs,
                )

    def test_html_error_body_not_captured(self):
        logs = self.capture_diagnostics(
            503,
            "text/html",
            "<html><body>Private content</body></html>",
        )

        self.assertNotIn("error_body=", logs)
        self.assertNotIn("Private content", logs)

    def test_successful_body_not_captured(self):
        logs = self.capture_diagnostics(
            200,
            "text/plain",
            "Successful response",
        )

        self.assertNotIn("error_body=", logs)

    def test_error_body_truncated(self):
        logs = self.capture_diagnostics(
            429,
            "text/plain",
            "x" * 512 + "BODY_END_MARKER",
        )

        self.assertIn("truncated=True", logs)

        self.assertNotIn(
            "BODY_END_MARKER",
            logs,
        )

    def test_newlines_escaped(self):
        logs = self.capture_diagnostics(
            429,
            "text/plain",
            "First line\nSecond line",
        )

        self.assertIn(
            "First line\\nSecond line",
            logs,
        )


if __name__ == "__main__":
    unittest.main()