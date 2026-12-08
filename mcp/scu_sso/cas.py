import html
import re
import time
from contextlib import contextmanager
from urllib.parse import unquote, urlsplit

import requests
from bs4 import BeautifulSoup

from scu_mcp_common import ServiceError
from scu_sso.http import ID, ID_HEADERS, add_query, redirect_chain
from scu_sso.state import MISSING_TOKEN, REAUTH, config_lock, load_state, new_session, save_cookies, save_state

PAYAPP = "https://payapp.scu.edu.cn"
WFW = "https://wfw.scu.edu.cn"
CAS_HOSTS = {"id.scu.edu.cn", "wfw.scu.edu.cn", "payapp.scu.edu.cn"}
ENTRIES = {"ele": f"{PAYAPP}/eleFees/oauth/airWarrant", "wfw": add_query(f"{WFW}/a_scu/api/cas/login", redirect=f"{WFW}/")}


class ServiceSessionExpired(ServiceError):
    pass


def electricity_identity(page):
    soup = BeautifulSoup(page, "html.parser")
    identity = {}
    for field in ("cusNo", "cusName", "type"):
        variable = re.search(rf"\bvar\s+{field}\s*=\s*(['\"])(.*?)\1", page)
        form_value = soup.find(id=field)
        identity[field] = html.unescape(variable[2]).strip() if variable else (
            str(form_value.get("value", "")).strip() if form_value else ""
        )
    return identity


def has_electricity_identity(account):
    return account["cusNo"] and account["cusName"]


def activate(session, identity, service):
    token = identity.get("token")
    if not token:
        raise ServiceError(MISSING_TOKEN)
    response = redirect_chain(session, ENTRIES[service], CAS_HOSTS)
    response.raise_for_status()
    if urlsplit(response.url).hostname == "id.scu.edu.cn":
        if identity.get("expires_at", 0) <= time.time():
            raise ServiceError(REAUTH)
        # The opaque value uses base64 padding and may contain literal or percent-encoded symbols.
        sp_code = re.search(r"[?&]sp_code=([A-Za-z0-9+/_=.%~-]+)", response.text)
        application = re.search(r"[?&]application_key=([\w-]+)", response.text)
        if not sp_code or not application:
            raise ServiceError("CAS 登录页未提供电费或微服务的单点登录参数。")
        if application[1] != "scdxplugin_cas_apereo17":
            raise ServiceError("CAS 返回了意外的应用标识。")
        response = redirect_chain(session, add_query(
            f"{ID}/api/bff/v1.2/commons/sp_logged", sp_code=unquote(sp_code[1]),
            application_key=application[1], access_token=token,
        ), CAS_HOSTS, headers=ID_HEADERS)
        if response.status_code in (401, 403) or urlsplit(response.url).hostname == "id.scu.edu.cn":
            raise ServiceError("已取得 access_token，但统一认证未能签发 CAS 票据。")
        response.raise_for_status()

    if service == "ele":
        if urlsplit(response.url).hostname != "payapp.scu.edu.cn":
            raise ServiceError("电费 CAS 票据未返回电费系统。")
        account = electricity_identity(response.text)
        if not has_electricity_identity(account):
            response = redirect_chain(session, ENTRIES[service], CAS_HOSTS)
            response.raise_for_status()
            if urlsplit(response.url).hostname == "payapp.scu.edu.cn":
                account = electricity_identity(response.text)
        if not has_electricity_identity(account):
            raise ServiceError("电费登录页未返回有效的校园卡身份。")
        return account
    if urlsplit(response.url).hostname != "wfw.scu.edu.cn":
        raise ServiceError("WFW CAS 票据未返回微服务平台。")
    profile = session.get(f"{WFW}/uc/wap/user/get-info", timeout=8, allow_redirects=False,
                          headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"})
    profile.raise_for_status()
    try:
        data = profile.json()
    except requests.JSONDecodeError:
        data = None
    if not isinstance(data, dict) or str(data.get("e")) != "0":
        raise ServiceError("CAS 已返回 WFW，但 WFW 未确认登录态。")
    return {}


def cache_service(state, session, service):
    identity = state.get("identity", {})
    account = activate(session, identity, service)
    entry = {"account": account, "cookies": save_cookies(session)}
    state.setdefault("services", {})[service] = entry
    identity["cas_verified_at"] = int(time.time())
    save_state(state)
    return entry


@contextmanager
def service_session(service):
    """Restore or exchange a CAS session without submitting any credentials."""
    with config_lock("sso"):
        state = load_state()
        services = state.get("services", {})
        current = services.get(service)
        other = services.get("wfw" if service == "ele" else "ele", {})
        with new_session((current or other).get("cookies", [])) as session:
            if current is None:
                current = cache_service(state, session, service)
            try:
                yield session, current["account"]
            except ServiceSessionExpired:
                state["services"].pop(service)
                save_state(state)
                raise
            cookies = save_cookies(session)
            if cookies != current["cookies"]:
                current["cookies"] = cookies
                save_state(state)
