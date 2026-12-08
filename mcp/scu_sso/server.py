from mcp.server.fastmcp import FastMCP

from scu_mcp_common import guarded
from scu_sso.idaas import identity_result, password_login, qrcode_new, qrcode_status
from scu_sso.state import SESSION_FILE, config_lock, load_state

server = FastMCP("scu_sso")


@server.tool()
@guarded
def sso_status() -> dict:
    """查看川大统一认证会话的有效期和 CAS 验证结果，必要时用现有令牌验证一次票据。"""
    with config_lock("sso"):
        return identity_result(load_state())


@server.tool()
@guarded
def sso_login(challenge_id: str | None = None, captcha: str | None = None, auto_ocr: bool = True) -> dict:
    """用本地配置登录统一认证。auto_ocr=false 获取人工验证码，用 challenge_id 和 captcha 提交一次，成功后验证 CAS。"""
    return password_login(challenge_id, captcha, auto_ocr)


@server.tool()
@guarded
def sso_qrcode_new() -> dict:
    """生成川大统一认证微信扫码二维码，返回图片和轮询所需 code。"""
    return qrcode_new()


@server.tool()
@guarded
def sso_qrcode_status(code: str) -> dict:
    """查询二维码状态。微信确认后保存本地统一认证会话。"""
    return qrcode_status(code)


@server.tool()
@guarded
def sso_logout() -> dict:
    """清除本地统一认证、电费和微服务会话以及未完成的授权挑战。"""
    with config_lock("sso"):
        SESSION_FILE.unlink(missing_ok=True)
    return {"authenticated": False, "scope": "local"}


if __name__ == "__main__":
    server.run()
