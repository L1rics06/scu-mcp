import json
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import requests

from scu_mcp_common import ServiceError
from scu_sso import cas, idaas
from scu_sso.state import MISSING_TOKEN


def response(url, payload=None, *, body=None, status=200, location=None):
    reply = requests.Response()
    reply.url = url
    reply.status_code = status
    reply.encoding = "utf-8"
    reply._content = (body if body is not None else json.dumps(payload)).encode("utf-8")
    if location:
        reply.headers["Location"] = location
    return reply


class PasswordCASTest(unittest.TestCase):
    def setUp(self):
        for target in ("scu_sso.idaas.save_state", "scu_sso.cas.save_state", "scu_sso.idaas.sm2_encrypt"):
            patcher = patch(target)
            self.addCleanup(patcher.stop)
            patcher.start()
        self.password_session = MagicMock()
        self.cas_session = MagicMock()
        self.cas_session.__enter__.return_value = self.cas_session
        patcher = patch("scu_sso.idaas.new_session", return_value=self.cas_session)
        self.addCleanup(patcher.stop)
        self.new_session = patcher.start()

    def submit(self, reply):
        self.password_session.post.side_effect = [
            response(f"{idaas.PUBLIC_API}/sm2_key", {"success": True, "data": {"code": "key", "publicKey": "test"}}),
            reply,
        ]
        try:
            return idaas.submit_password({}, self.password_session, {"code": "captcha"}, "aB01", ("user", "test"))
        finally:
            paths = [urlsplit(call.args[0]).path.rsplit("/", 1)[-1] for call in self.password_session.post.call_args_list]
            self.assertEqual(paths, ["sm2_key", "rest_token"])

    def mock_cas(self, profile_code):
        self.cas_session.get.side_effect = [
            response(f"{idaas.ID}/login", body=(
                'var goUrl = "/frontend/login#/login?sp_code=Ab+Cd%2F==";'
                'goUrl += "&application_key=scdxplugin_cas_apereo17";'
            )),
            response(f"{idaas.ID}/api/bff/v1.2/commons/sp_logged", status=302, location=f"{cas.WFW}/"),
            response(f"{cas.WFW}/", body="Login"),
            response(f"{cas.WFW}/uc/wap/user/get-info", {"e": profile_code}),
        ]

    def submit_token(self):
        return self.submit(response(f"{idaas.PUBLIC_API}/rest_token", {"code": "200", "data": {"access_token": "test"}}))

    def test_preserves_padded_sp_code_and_verifies_wfw(self):
        self.mock_cas(0)
        result = self.submit_token()
        self.assertTrue(result["authenticated"])
        self.assertEqual(result["verification"], "cas")
        request_url = self.cas_session.get.call_args_list[1].args[0]
        self.assertEqual(parse_qs(urlsplit(request_url).query)["sp_code"], ["Ab+Cd/=="])
        self.assertEqual(self.cas_session.get.call_args.args[0], f"{cas.WFW}/uc/wap/user/get-info")

    def test_token_with_unverified_cas_is_partial(self):
        self.mock_cas(10013)
        result = self.submit_token()
        self.assertFalse(result["authenticated"])
        self.assertEqual((result["status"], result["stage"]), ("AUTH_PARTIAL", "cas_ticket"))

    def test_missing_access_token_is_partial_without_a_cas_request(self):
        result = self.submit(response(f"{idaas.PUBLIC_API}/rest_token", {"code": "200", "data": {}}))
        self.assertFalse(result["authenticated"])
        self.assertEqual((result["status"], result["stage"]), ("AUTH_PARTIAL", "access_token"))
        self.assertEqual(result["message"], MISSING_TOKEN)
        self.new_session.assert_not_called()

    def test_lockout_stops_after_one_password_submission(self):
        with self.assertRaisesRegex(ServiceError, "锁定"):
            self.submit(response(f"{idaas.PUBLIC_API}/rest_token", {"message": "账户锁定"}, status=423))
        self.new_session.assert_not_called()

    def test_activation_with_no_token_fails_before_network(self):
        with self.assertRaises(ServiceError) as raised:
            cas.activate(self.cas_session, {}, "ele")
        self.assertEqual(str(raised.exception), MISSING_TOKEN)
        self.cas_session.get.assert_not_called()
