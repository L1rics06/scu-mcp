import math
from urllib.parse import urlsplit

import requests

from scu_mcp_common import ServiceError
from scu_sso.cas import PAYAPP, ServiceSessionExpired
from scu_sso.state import REAUTH

BASE = f"{PAYAPP}/eleFees"
HEADERS = {"Referer": f"{BASE}/air/home", "X-Requested-With": "XMLHttpRequest", "Accept": "application/json"}


def electric_request(session, endpoint, body):
    response = session.post(f"{BASE}/electric/{endpoint}", json=body, headers=HEADERS,
                            timeout=10, allow_redirects=False)
    location = urlsplit(response.headers.get("Location", ""))
    if response.status_code in {401, 403} or (response.is_redirect and (
        location.hostname in {"id.scu.edu.cn", "wfw.scu.edu.cn"} or "/oauth/" in location.path
    )):
        raise ServiceSessionExpired(f"电费会话已失效。可以再次查询以换取 CAS 会话。{REAUTH}")
    response.raise_for_status()
    try:
        data = response.json()
    except requests.JSONDecodeError:
        raise ServiceError("电费接口没有返回 JSON 数据。") from None
    code = str(data.get("respCode", ""))
    if code != "00":
        message = str(data.get("respDesc") or "")
        if any(marker in message for marker in ("未登录", "请登录", "重新登录", "会话失效")):
            raise ServiceSessionExpired(f"电费会话已失效。可以再次查询以换取 CAS 会话。{REAUTH}")
        raise ServiceError(f"电费接口拒绝请求（返回代码 {code if code.isascii() and code.isdecimal() else '未知'}）。")
    return data.get("data")


def account_params(account):
    return {"cusNo": account["cusNo"], "cusName": account["cusName"]}


def number(value):
    if value is None or value == "":
        return None
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Non-finite electricity reading")
    return result


def room_balance(session, account, fee_type):
    data = electric_request(session, "queryRoomInfo", account_params(account) | {"type": fee_type})
    if not isinstance(data, dict) or not data:
        raise ServiceError("该回路没有可用的房间数据。")
    return {"balance_kwh": number(data.get("balance")), "price_yuan_per_kwh": number(data.get("price")),
            "room": {"campus": data.get("schoolName"), "building": data.get("regName"),
                     "unit": data.get("unitName"), "room_no": data.get("roomNo")}}
