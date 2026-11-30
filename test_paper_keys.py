import unittest
from unittest.mock import Mock,patch
from paper_client import AccountClient


class NewKeyTests(unittest.TestCase):
    def test_new_api_keys_use_apikey_header(self):
        response=Mock(status_code=200,content=b"{}",json=lambda:{})
        client=AccountClient({"url":"https://example.supabase.co","anon_key":"sb_publishable_test",
                              "service_role_key":"sb_secret_test"})
        with patch("paper_client.requests.request",return_value=response) as request:
            client.signup("a@example.test","passphrase")
            self.assertNotIn("Authorization",request.call_args.kwargs["headers"])
            self.assertEqual(request.call_args.kwargs["headers"]["apikey"],"sb_publishable_test")
            client.rpc("paper_fill_order",{},service=True)
            self.assertNotIn("Authorization",request.call_args.kwargs["headers"])
            self.assertEqual(request.call_args.kwargs["headers"]["apikey"],"sb_secret_test")
