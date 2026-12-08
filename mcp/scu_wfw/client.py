import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

import requests

from scu_mcp_common import ServiceError
from scu_sso.cas import WFW, ServiceSessionExpired
from scu_sso.state import REAUTH

CARD = "/cardhis/wap/default/get-index"
DEVICES = "/netclient/wap/default/get-index"
OFFLINE = "/netclient/wap/default/offline"
SEARCH = "/mashupapp/wap/real/search"
PAYMENTS = "/mashupapp/wap/new-real/pay-home"
HEADERS = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/plain, */*",
           "Referer": f"{WFW}/"}


def wfw_request(session, endpoint, *, payload=None, params=None):
    response = session.request("GET" if payload is None else "POST", f"{WFW}{endpoint}",
                               headers=HEADERS, timeout=12, allow_redirects=False,
                               data=payload, params=params)
    expired = f"WFW 会话已失效。可以再次查询以换取 CAS 会话。{REAUTH}"
    if response.is_redirect or response.status_code in {401, 403}:
        raise ServiceSessionExpired(expired)
    response.raise_for_status()
    try:
        data = response.json()
    except requests.JSONDecodeError:
        raise ServiceError("WFW 接口没有返回 JSON 数据。") from None
    if not isinstance(data, dict):
        raise ServiceError("WFW 返回的数据无法解析。")
    code = str(data.get("e", ""))
    if code == "10013":
        raise ServiceSessionExpired(expired)
    if code != "0":
        raise ServiceError(f"WFW 拒绝请求（返回代码 {code if code.isascii() and code.isdecimal() else '未知'}）。")
    return data.get("d")


def amount(value):
    if value is None or value == "":
        return None
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        raise ServiceError("WFW 返回了无法解析的一卡通金额。") from None
    if not parsed.is_finite():
        raise ServiceError("WFW 返回了无法解析的一卡通金额。")
    return parsed


def money(value):
    return format(value, ".2f") if value is not None else None


def time_key(value):
    parts = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", value or "")
    return tuple(int(part or 0) for part in parts.groups()) if parts else (0, 0, 0)


def card_status(session, today):
    start = today - timedelta(days=29)
    data = wfw_request(session, CARD, payload={"sdate": start.isoformat(), "edate": today.isoformat()})
    if not isinstance(data, dict):
        raise ServiceError("WFW 返回的一卡通数据无法解析。")
    upstream_start = date.fromisoformat(data["sdate"]) if data.get("sdate") else start
    upstream_end = date.fromisoformat(data["edate"]) if data.get("edate") else today
    dates = data["list"]
    if dates == []:
        dates = {}
    if not isinstance(dates, dict):
        raise ServiceError("WFW 返回的一卡通流水无法解析。")

    records = []
    current_balance = amount(data.get("balance"))
    today_spent = Decimal(0) if upstream_start <= today <= upstream_end else None
    for day_key, items in sorted(dates.items(), reverse=True):
        day = date.fromisoformat(day_key)
        if not start <= day <= today:
            continue
        for item in sorted(items, key=lambda row: time_key(row.get("time")), reverse=True):
            value = amount(item.get("xfje"))
            balance = amount(item.get("syje"))
            kind = item.get("type")
            if current_balance is None and balance is not None:
                current_balance = balance
            if day == today and kind == "消费" and today_spent is not None:
                today_spent = today_spent + abs(value) if value is not None else None
            records.append({"date": day_key, "time": item.get("time"), "type": kind,
                            "merchant": item.get("toname"), "amount_yuan": money(value),
                            "balance_yuan": money(balance)})
    return {"balance_yuan": money(current_balance), "today_spent_yuan": money(today_spent),
            "start_date": start.isoformat(), "end_date": today.isoformat(),
            "upstream_start_date": upstream_start.isoformat(), "upstream_end_date": upstream_end.isoformat(),
            "record_count": len(records), "records": records}


def network_status(session):
    data = wfw_request(session, DEVICES, payload={})
    if not isinstance(data, dict):
        raise ServiceError("WFW 返回的校园网数据无法解析。")
    entries = data["list"]
    if not isinstance(entries, list):
        raise ServiceError("WFW 返回的在线设备列表无法解析。")
    devices = []
    for item in entries:
        device_id = item.get("device_id")
        mac = item.get("mac") or device_id
        digits = re.sub(r"[:-]", "", str(mac or ""))
        mac = ":".join(re.findall("..", digits.upper())) if re.fullmatch(r"[0-9A-Fa-f]{12}", digits) else None
        devices.append({"device_id": device_id, "ip": item.get("ip"), "mac": mac,
                        "name": item.get("device_name") or item.get("name") or item.get("hostname") or item.get("os")})
    quota = next((data[key] for key in ("max_devices", "maxDevices", "device_limit", "max_online", "maxOnline")
                  if data.get(key) is not None), None)
    quota = int(quota) if re.fullmatch(r"[0-9]+", str(quota)) else None
    offline = data.get("offline")
    can_offline = offline in (True, 1, "1", "true") if offline is not None else None
    return {"online_count": len(devices), "max_devices": quota, "can_offline": can_offline, "devices": devices}
