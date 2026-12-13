import unittest
from unittest.mock import Mock, patch

from helix_schwab_auth import TokenStaleError
from helix_schwab_auth.broker import BrokerError

from app.config import Settings
from app.schwab import TOKEN_CACHE_SECONDS, SchwabClient


def response(status, payload=None):
    resp = Mock(status_code=status, headers={})
    resp.json.return_value = payload or {}
    resp.raise_for_status.side_effect = None if status < 400 else Exception(f"{status} error")
    return resp


def client_with(reader):
    client = SchwabClient(Settings(), token_reader=reader)
    client.pacer = Mock()
    return client


class SharedTokenTests(unittest.TestCase):
    def test_reader_is_created_lazily_with_no_token_cache(self):
        with patch("app.schwab.HelixReaderClient") as reader_class:
            client = SchwabClient(Settings())
            reader_class.assert_not_called()
            client.token_reader()
            client.token_reader()
        reader_class.assert_called_once_with(snapshot_ttl_sec=TOKEN_CACHE_SECONDS)

    def test_access_token_comes_from_the_shared_reader(self):
        reader = Mock()
        reader.access_token.return_value = "shared-token"
        self.assertEqual(client_with(reader).access_token(), "shared-token")

    def test_stale_or_broker_errors_point_at_broker_login(self):
        for error in (TokenStaleError("expired"), BrokerError("authorization_required", "needs attention"),
                      FileNotFoundError("no credentials file")):
            reader = Mock()
            reader.access_token.side_effect = error
            with self.subTest(error=type(error).__name__):
                with self.assertRaisesRegex(RuntimeError, "broker-login"):
                    client_with(reader).access_token()

    def test_unauthorized_retries_once_with_a_fresh_token(self):
        reader = Mock()
        reader.access_token.side_effect = ["old-token", "new-token"]
        client = client_with(reader)
        with patch("app.schwab.requests.get", side_effect=[response(401), response(200, {"ok": True})]) as get:
            self.assertEqual(client.get("/quotes"), {"ok": True})
        sent = [call.kwargs["headers"]["Authorization"] for call in get.call_args_list]
        self.assertEqual(sent, ["Bearer old-token", "Bearer new-token"])

    def test_second_unauthorized_fails_with_auth_help(self):
        reader = Mock()
        reader.access_token.return_value = "token"
        client = client_with(reader)
        with patch("app.schwab.requests.get", side_effect=[response(401), response(401)]) as get:
            with self.assertRaisesRegex(RuntimeError, "broker-login"):
                client.get("/quotes")
        self.assertEqual(get.call_count, 2)

    def test_never_calls_the_oauth_token_endpoint(self):
        reader = Mock()
        reader.access_token.return_value = "token"
        client = client_with(reader)
        with patch("app.schwab.requests.post") as post, \
                patch("app.schwab.requests.get", side_effect=[response(401), response(401)]):
            with self.assertRaises(RuntimeError):
                client.get("/quotes")
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
