import unittest
from datetime import datetime, timezone
from unittest.mock import patch, Mock

import requests
import collector


class RetryAfterTests(unittest.TestCase):

    def setUp(self):
        self.now = datetime(
            2026, 11, 28, 12, 0,
            tzinfo=timezone.utc,
        )

    def test_numeric_retry_after(self):
        self.assertEqual(
            collector.parse_retry_after("3600"),
            3600,
        )

    def test_zero_retry_after(self):
        self.assertEqual(
            collector.parse_retry_after("0"),
            0,
        )

    def test_http_date_retry_after(self):
        self.assertEqual(
            collector.parse_retry_after(
                "Sat, 28 Nov 2026 13:00:00 GMT",
                now=self.now,
            ),
            3600,
        )

    def test_expired_http_date(self):
        self.assertEqual(
            collector.parse_retry_after(
                "Sat, 28 Nov 2026 11:00:00 GMT",
                now=self.now,
            ),
            0,
        )

    def test_missing_retry_after(self):
        self.assertIsNone(
            collector.parse_retry_after(None)
        )

    def test_invalid_retry_after(self):
        for value in (
            "",
            "invalid",
            "-100",
            "1.5",
        ):
            with self.subTest(value=value):
                self.assertIsNone(
                    collector.parse_retry_after(
                        value
                    )
                )

    def test_default_transport_delay(self):
        response = Mock()
        response.headers = {}

        self.assertEqual(
            collector.get_retry_delay(
                response, 429
            ),
            collector.RETRY_DELAYS[429],
        )


class DiscoveryTransportTests(unittest.TestCase):

    def setUp(self):
        collector.reset_ao3_transport_state()

        self.addCleanup(
            collector.reset_ao3_transport_state
        )

        sleep_patch = patch(
            "collector.time.sleep"
        )

        self.mock_sleep = sleep_patch.start()
        self.addCleanup(sleep_patch.stop)

        request_patch = patch(
            "collector.requests.get"
        )

        self.mock_get = request_patch.start()
        self.addCleanup(request_patch.stop)

    def make_response(
        self,
        status_code,
        retry_after=None,
    ):
        response = Mock()

        response.status_code = status_code
        response.headers = {}

        if retry_after is not None:
            response.headers["Retry-After"] = (
                retry_after
            )

        return response

    def test_discovery_429_without_header(self):
        response = self.make_response(429)
        self.mock_get.return_value = response

        with self.assertRaises(
            collector.AO3HTTPError
        ) as context:
            collector.fetch_user_works(
                "test_author"
            )

        error = context.exception

        self.assertEqual(error.status_code, 429)
        self.assertIsNone(error.retry_after)
        self.assertEqual(error.attempts, 1)

        self.mock_get.assert_called_once()
        response.close.assert_called_once()

    def test_discovery_429_with_header(self):
        response = self.make_response(
            429, "7200"
        )

        self.mock_get.return_value = response

        with self.assertRaises(
            collector.AO3HTTPError
        ) as context:
            collector.fetch_user_works(
                "test_author"
            )

        self.assertEqual(
            context.exception.retry_after,
            7200,
        )

        self.mock_get.assert_called_once()
        response.close.assert_called_once()

    def test_discovery_503(self):
        response = self.make_response(503)
        self.mock_get.return_value = response

        with self.assertRaises(
            collector.AO3HTTPError
        ) as context:
            collector.fetch_user_works(
                "test_author"
            )

        self.assertEqual(
            context.exception.status_code,
            503,
        )

        self.mock_get.assert_called_once()
        response.close.assert_called_once()

    def test_discovery_timeout(self):
        self.mock_get.side_effect = (
            requests.ReadTimeout(
                "Simulated read timeout"
            )
        )

        with self.assertRaises(RuntimeError):
            collector.fetch_user_works(
                "test_author"
            )

        self.mock_get.assert_called_once()

    def test_collection_retries_preserved(self):
        first_response = self.make_response(503)
        second_response = self.make_response(200)

        self.mock_get.side_effect = [
            first_response,
            second_response,
        ]

        result = collector.fetch_ao3_page(
            "https://archiveofourown.org/works/123"
        )

        self.assertIs(
            result,
            second_response,
        )

        self.assertEqual(
            self.mock_get.call_count,
            2,
        )

        first_response.close.assert_called_once()

    def test_discovery_success(self):
        response = self.make_response(200)

        response.url = (
            "https://archiveofourown.org/works/search"
        )

        response.text = """
        <html>
          <body>
            <li class="work blurb">
              <h4 class="heading">
                <a href="/works/123">
                  Test Work
                </a>
              </h4>
            </li>
          </body>
        </html>
        """

        self.mock_get.return_value = response

        works = collector.fetch_user_works(
            "test_author"
        )

        self.assertEqual(len(works), 1)

        self.assertEqual(
            works[0]["ao3_work_id"],
            123,
        )

        self.assertEqual(
            works[0]["title"],
            "Test Work",
        )

        self.mock_get.assert_called_once()
        response.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()