import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path

from scu_mcp_common import CONFIG, ServiceError, private_write


def read_todos(path):
    if not path.exists():
        return []
    if path.stat().st_mode & 0o077:
        raise ServiceError("待办文件权限应为 600。")
    todos = json.loads(path.read_text())
    if not isinstance(todos, list):
        raise ServiceError("本地待办文件格式异常。")
    return todos


def list_todos():
    return read_todos(CONFIG / "scu-todos.json")


@contextmanager
def update_todos(confirm):
    if os.getenv("SCU_ENABLE_TODO_WRITES") != "1" or not confirm:
        raise ServiceError("待办写入需要 SCU_ENABLE_TODO_WRITES=1 及 confirm=true。")
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = CONFIG / "scu-todos.lock"
    descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = CONFIG / "scu-todos.json"
        todos = read_todos(path)
        yield todos
        private_write(path, lambda name: Path(name).write_text(json.dumps(todos, ensure_ascii=False)))
