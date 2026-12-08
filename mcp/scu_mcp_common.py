import json
import os
import tempfile
from functools import wraps
from pathlib import Path

import requests

CONFIG = Path.home() / ".config" / "scu-mcp"


class ServiceError(Exception):
    pass


def credentials_setup(section: str) -> str:
    return (
        f"请将仓库中的 credentials.example.json 复制到 ~/.config/scu-mcp/credentials.json，"
        f"填写 {section} 的 username 和 password，并将文件权限设为 600。"
    )


def credentials(section: str, prefix: str) -> tuple[str, str]:
    username = os.getenv(f"{prefix}_USER")
    password = os.getenv(f"{prefix}_PASS")
    if not username or not password:
        path = CONFIG / "credentials.json"
        try:
            if path.stat().st_mode & 0o077:
                raise ServiceError(credentials_setup(section))
            record = json.loads(path.read_text())[section]
            username = username or record["username"]
            password = password or record["password"]
        except (OSError, ValueError, KeyError, TypeError):
            raise ServiceError(credentials_setup(section)) from None
    if not all(isinstance(value, str) and value for value in (username, password)):
        raise ServiceError(credentials_setup(section))
    return username, password


def private_write(path: Path, writer) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, candidate = tempfile.mkstemp(dir=path.parent)
    os.close(descriptor)
    try:
        writer(candidate)
        os.replace(candidate, path)
    finally:
        Path(candidate).unlink(missing_ok=True)


def guarded(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except ServiceError as exc:
            return {"error": str(exc)}
        except requests.HTTPError as exc:
            return {"error": f"上游返回 HTTP {exc.response.status_code}。"}
        except requests.RequestException:
            return {"error": "无法连接上游服务或请求超时。"}
        except (ValueError, KeyError, TypeError, OSError):
            return {"error": "无法读取本地会话或解析上游响应。"}
    return wrapped
