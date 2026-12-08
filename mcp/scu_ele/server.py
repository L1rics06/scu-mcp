import requests
from mcp.server.fastmcp import FastMCP
from pydantic import StrictBool

from scu_mcp_common import ServiceError, guarded
from scu_ele.client import account_params, electric_request, room_balance
from scu_ele.history import get_history, record_balances
from scu_sso.cas import ServiceSessionExpired, service_session

server = FastMCP("scu_ele")


@server.tool()
@guarded
def ele_get_balance() -> dict:
    """查询当前房间的空调和照明剩余电量（度）以及单价（元/度）。"""
    balances = {}
    errors = {}
    with service_session("ele") as (session, account):
        air_type = 1 if account.get("type") == "1" else 2
        for circuit, fee_type in (("air", air_type), ("light", 3 - air_type)):
            try:
                balances[circuit] = room_balance(session, account, fee_type)
            except ServiceSessionExpired:
                raise
            except (ServiceError, requests.RequestException, ValueError) as exc:
                balances[circuit] = None
                errors[circuit] = str(exc) if isinstance(exc, ServiceError) else "请求失败或电量数据无法解析。"
    result = {**balances, "errors": errors}
    if any(balances.values()):
        try:
            record_balances(balances)
        except (ServiceError, OSError, ValueError, KeyError, TypeError):
            result["history_warning"] = "无法保存本次电量快照。"
    return result


def dictionary(endpoint, payload, key):
    with service_session("ele") as (session, _):
        records = electric_request(session, endpoint, payload)["datas"]
    if not isinstance(records, list):
        raise ServiceError("电费系统返回的房间字典无法解析。")
    return {key: records}


@server.tool()
@guarded
def ele_list_campuses() -> dict:
    """查询宿舍电费系统的校区代码。"""
    return dictionary("getCampus", {}, "campuses")


@server.tool()
@guarded
def ele_list_buildings(school_code: str) -> dict:
    """查询校区下的宿舍楼栋代码。"""
    return dictionary("getArchitecture", {"schoolCode": school_code}, "buildings")


@server.tool()
@guarded
def ele_list_units(school_code: str, reg_code: str) -> dict:
    """查询宿舍楼栋内的单元。若该楼无单元划分，上游列表为空。"""
    return dictionary("getUnit", {"schoolCode": school_code, "regCode": reg_code}, "units")


@server.tool()
@guarded
def ele_bind_room(school_code: str, reg_code: str, unit_code: str, room_no: str, confirm: StrictBool = False) -> dict:
    """切换电费绑定房间。confirm=true 才发送一次绑定请求，无单元时 unit_code 传空字符串。"""
    if confirm is not True:
        raise ServiceError("换房绑定需要显式传入 confirm=true。")
    if not all(field.strip() for field in (school_code, reg_code, room_no)):
        raise ServiceError("校区、楼栋代码及房间号不能为空。")
    with service_session("ele") as (session, account):
        data = electric_request(session, "verificationRoom", account_params(account) | {
            "type": 1, "schoolCode": school_code.strip(), "regCode": reg_code.strip(),
            "unitCode": unit_code.strip(), "roomNo": room_no.strip(),
        })
    if not isinstance(data, dict) or data.get("status") not in (True, 1, "1", "true"):
        raise ServiceError("电费系统未确认换房，请核对房间号。")
    return {"bound": True}


@server.tool()
@guarded
def ele_history(days: int = 14) -> dict:
    """读取本机历史抄表快照和同房同回路净电量降幅。每次查询余额记录一次，每天保留最新值。"""
    return get_history(days)


if __name__ == "__main__":
    server.run()
