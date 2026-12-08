from datetime import datetime
from ipaddress import ip_address
from zoneinfo import ZoneInfo

from mcp.server.fastmcp import FastMCP
from pydantic import StrictBool

from scu_mcp_common import ServiceError, guarded
from scu_sso.cas import service_session
from scu_wfw.client import OFFLINE, PAYMENTS, SEARCH, card_status, network_status, wfw_request

server = FastMCP("scu_wfw")
CAMPUS_TIMEZONE = ZoneInfo("Asia/Shanghai")


@server.tool()
@guarded
def wfw_card_status() -> dict:
    """查询一卡通余额、北京时间今日消费与近 30 天流水。"""
    with service_session("wfw") as (session, _):
        return card_status(session, datetime.now(CAMPUS_TIMEZONE).date())


@server.tool()
@guarded
def wfw_network_status() -> dict:
    """查询校园网在线终端及其 IP、MAC 和上游报告的并发上限。"""
    with service_session("wfw") as (session, _):
        return network_status(session)


@server.tool()
@guarded
def wfw_network_offline(device_id: str, ip: str, confirm: StrictBool = False) -> dict:
    """对 wfw_network_status 中指定的设备执行一次下线，需要显式 confirm=true。"""
    if confirm is not True:
        raise ServiceError("远程下线需要显式传入 confirm=true。")
    device_id = device_id.strip()
    ip = ip.strip()
    if not device_id:
        raise ServiceError("设备 ID 不能为空。")
    try:
        ip_address(ip)
    except ValueError:
        raise ServiceError("请提供在线终端的有效 IP 地址。") from None
    with service_session("wfw") as (session, _):
        wfw_request(session, OFFLINE, payload={"device_id": device_id, "ip": ip})
    return {"offlined": True, "device_id": device_id, "ip": ip}


@server.tool()
@guarded
def wfw_search_apps(keyword: str) -> dict:
    """通过四川大学微服务平台按关键词搜索微应用。"""
    term = keyword.strip()
    if not term:
        raise ServiceError("搜索词不能为空。")
    with service_session("wfw") as (session, _):
        apps = wfw_request(session, SEARCH, params={"keyword": term})["list"]
    if not isinstance(apps, list):
        raise ServiceError("WFW 返回的微应用搜索结果无法解析。")
    return {"keyword": term, "apps": apps}


@server.tool()
@guarded
def wfw_payment_hub() -> dict:
    """查询微服务缴费专区的项目和入口。"""
    with service_session("wfw") as (session, _):
        apps = wfw_request(session, PAYMENTS)["apps"]
    if not isinstance(apps, list):
        raise ServiceError("WFW 返回的缴费项目无法解析。")
    return {"apps": apps}


if __name__ == "__main__":
    server.run()
