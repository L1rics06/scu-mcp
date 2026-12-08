import json
import time
from stat import S_IMODE
from unittest.mock import Mock

import pytest
import requests

from scu_jwc import scu_login_interactive as login
from scu_jwc import server
from scu_mcp_common import ServiceError


@pytest.mark.parametrize("location", [
    "http://zhjw.scu.edu.cn/index",
    "/student",
    "/student/home",
    "https://zhjw.scu.edu.cn/index",
])
def test_submit_login_accepts_student_redirect(location):
    session = login_response(302, location)
    login.submit_login(session, {"tokenValue": ""}, "", "", "")
    session.post.assert_called_once()
    session.get.assert_not_called()


@pytest.mark.parametrize(("status", "location", "message"), [
    (302, "/login?errorCode=badCaptcha", "验证码未通过，本次登录已结束。"),
    (302, "/index?errorCode=badCredentials", "教务系统拒绝了账号或口令，本次登录已结束。"),
    (302, "/student?errorCode=", "教务系统未确认登录成功，本次登录已结束。"),
    (302, "/student?errorCode=unknown", "教务系统未确认登录成功，本次登录已结束。"),
    (302, "http://example.invalid/index", "教务系统未确认登录成功，本次登录已结束。"),
    (302, "/student-other", "教务系统未确认登录成功，本次登录已结束。"),
    (302, None, "教务系统未确认登录成功，本次登录已结束。"),
    (200, "/index", "教务系统未确认登录成功，本次登录已结束。"),
])
def test_submit_login_rejects_other_responses(status, location, message):
    session = login_response(status, location)
    with pytest.raises(ServiceError, match=message):
        login.submit_login(session, {"tokenValue": ""}, "", "", "")
    session.post.assert_called_once()
    session.get.assert_not_called()


def login_response(status, location):
    response = requests.Response()
    response.status_code = status
    response._content = b""
    if location is not None:
        response.headers["Location"] = location
    return Mock(post=Mock(return_value=response))


@pytest.mark.parametrize("refresh", ["extend", "rotate", "unchanged", "expired"])
def test_keep_alive_persists_only_verified_session(tmp_path, monkeypatch, refresh):
    cookie_path = tmp_path / "scu-cookies.json"
    monkeypatch.setattr(login, "CONFIG", tmp_path)
    monkeypatch.setattr(login, "COOKIES", cookie_path)
    monkeypatch.setattr(server, "COOKIES", cookie_path)
    expires = int(time.time()) + 900
    old_value, new_value = object(), object()
    old_cookie = {"name": "JSESSIONID", "value": str(id(old_value)), "domain": login.HOST,
                  "path": "/", "expires": expires, "secure": False}
    login.save_cookies([old_cookie])
    new_cookie = {**old_cookie, "value": str(id(new_value))}
    if refresh == "extend":
        new_cookie["expires"] += 900

    def probe(session, method, url, **kwargs):
        assert method == "GET"
        assert url == server.BASE + "/index"
        assert kwargs["allow_redirects"] is False
        assert session.cookies.get("JSESSIONID") == old_cookie["value"]
        response = requests.Response()
        response.status_code = 200
        response._content = "<title>URP高校教学管理与服务平台（学生）</title>".encode()
        response.encoding = "utf-8"
        if refresh != "unchanged":
            session.cookies.set(**new_cookie)
        if refresh == "expired":
            response.status_code = 302
            response.headers["Location"] = "/login"
        return response

    monkeypatch.setattr(requests.Session, "request", probe)
    result = server.scu_keep_alive()
    updated = refresh in ("extend", "rotate")
    assert json.loads(cookie_path.read_text()) == [new_cookie if updated else old_cookie]
    assert S_IMODE(cookie_path.stat().st_mode) == 0o600
    assert result["authenticated"] is (refresh != "expired")
    if refresh != "expired":
        assert result["cookies_updated"] is updated
        assert result["cookie_expiry_extended"] is (refresh == "extend")
        assert ("无法确认续期" in result.get("message", "")) is (refresh != "extend")
