import unittest
from unittest.mock import Mock, patch

from app.config import Settings
from app.rate_limit import MAX_RETRY_AFTER_SECONDS, RequestPacer, retry_after_seconds
from app.schwab import SchwabClient


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def response(status, payload=None, retry_after=None):
    resp = Mock(status_code=status, headers={"Retry-After": retry_after} if retry_after else {})
    resp.json.return_value = payload or {}
    resp.raise_for_status.side_effect = None if status < 400 else Exception(f"{status} error")
    return resp


def client_without_init():
    client = SchwabClient.__new__(SchwabClient)
    client.chain_volumes = {}
    client.settings = Settings()
    client.pacer = Mock()
    client.access_token = Mock(return_value="token")
    return client


class RequestPacerTests(unittest.TestCase):
    def test_spaces_consecutive_calls_by_min_interval(self):
        fake = FakeClock()
        pacer = RequestPacer(0.5, clock=fake.clock, sleep=fake.sleep)
        pacer.wait()
        pacer.wait()
        pacer.wait()
        self.assertEqual(fake.sleeps, [0.5, 0.5])

    def test_does_not_sleep_when_interval_already_elapsed(self):
        fake = FakeClock()
        pacer = RequestPacer(0.5, clock=fake.clock, sleep=fake.sleep)
        pacer.wait()
        fake.now += 2
        pacer.wait()
        self.assertEqual(fake.sleeps, [])


class RetryAfterTests(unittest.TestCase):
    def test_uses_numeric_retry_after_header(self):
        self.assertEqual(retry_after_seconds("3", attempt=1), 3.0)

    def test_falls_back_to_exponential_backoff(self):
        self.assertEqual(retry_after_seconds(None, attempt=1), 2.0)
        self.assertEqual(retry_after_seconds("not-a-number", attempt=2), 4.0)

    def test_caps_long_waits(self):
        self.assertEqual(retry_after_seconds("600", attempt=1), MAX_RETRY_AFTER_SECONDS)


class SchwabRateLimitTests(unittest.TestCase):
    @patch("app.schwab.time.sleep")
    @patch("app.schwab.requests.get")
    def test_get_retries_after_429_then_succeeds(self, http_get, sleep):
        http_get.side_effect = [response(429, retry_after="2"), response(200, {"ok": True})]
        client = client_without_init()
        self.assertEqual(client.get("/quotes", {"symbols": "JNJ"}), {"ok": True})
        sleep.assert_called_once_with(2.0)
        self.assertEqual(client.pacer.wait.call_count, 2)

    @patch("app.schwab.time.sleep")
    @patch("app.schwab.requests.get")
    def test_get_gives_up_after_max_retries(self, http_get, sleep):
        http_get.return_value = response(429)
        client = client_without_init()
        with self.assertRaises(Exception):
            client.get("/quotes", {"symbols": "JNJ"})
        self.assertEqual(http_get.call_count, 4)

    def test_option_snapshots_batches_quotes_into_one_request(self):
        client = client_without_init()
        quotes = {"AAPL": {"quote": {"lastPrice": 200}}, "JNJ": {"quote": {"lastPrice": 150}}}
        client.get = Mock(side_effect=lambda endpoint, params: quotes if endpoint == "/quotes" else {})
        client.option_snapshots(["AAPL", "JNJ"])
        quote_calls = [c for c in client.get.call_args_list if c.args[0] == "/quotes"]
        self.assertEqual(len(quote_calls), 1)
        self.assertEqual(quote_calls[0].args[1], {"symbols": "AAPL,JNJ"})

    def test_failed_batch_falls_back_to_per_symbol_quote(self):
        client = client_without_init()
        calls = []

        def fake_get(endpoint, params):
            calls.append((endpoint, params.get("symbols") or params.get("symbol")))
            if endpoint == "/quotes" and "," in params["symbols"]:
                raise RuntimeError("batch failed")
            return {}

        client.get = Mock(side_effect=fake_get)
        client.option_snapshots(["AAPL", "JNJ"])
        self.assertIn(("/quotes", "AAPL"), calls)
        self.assertIn(("/quotes", "JNJ"), calls)


if __name__ == "__main__":
    unittest.main()
