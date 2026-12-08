# SCU MCP

通过 MCP 客户端查询学习通课程、四川大学本科教务、宿舍电费、一卡通和校园网。五个服务各自使用标准输入输出（stdio）运行。本项目是社区维护的接口封装，非四川大学官方项目。

Unofficial MCP servers for Chaoxing and Sichuan University services.

## 功能矩阵

| 服务 | 工具 | 用途 |
| --- | --- | --- |
| `chaoxing` | `chaoxing_list_courses` | 课程、教师及课程和班级标识 |
| `chaoxing` | `chaoxing_list_todos` | 未提交作业及可用的截止时间 |
| `chaoxing` | `chaoxing_list_exams` | 考试及起止时间 |
| `chaoxing` | `chaoxing_list_notifications` | 通知及已读状态 |
| `chaoxing` | `chaoxing_get` | 超星 HTTPS 页面可见文本 |
| `scu_jwc` | `scu_login_status` / `scu_keep_alive` | 查询登录状态、检查现有会话 |
| `scu_jwc` | `scu_list_schedule` / `scu_get_schedule` | 课表及按校区换算的上课时间 |
| `scu_jwc` | `scu_list_exams` / `scu_get_exams` | 考试安排或按日期区间查询 |
| `scu_jwc` | `scu_list_grades` / `scu_get_grades` | 成绩、学分、加权均分及 GPA |
| `scu_jwc` | `scu_list_credits` / `scu_get_study_plan` | 学分要求、培养方案及修读进度 |
| `scu_jwc` | `scu_simulate_gpa` | 模拟成绩变化后的均分和 GPA |
| `scu_jwc` | `scu_get_free_classrooms` | 教室占用、容量及可用设施 |
| `scu_jwc` | `scu_export_calendar` / `scu_export_grades_csv` | 返回 ICS 日历或 CSV 成绩文本 |
| `scu_jwc` | `scu_todos_list` / `scu_todos_add` / `scu_todos_toggle` | 查看、新增及更新本地待办 |
| `scu_sso` | `sso_status` / `sso_logout` | 检查及清除本地统一认证会话 |
| `scu_sso` | `sso_login` | 密码登录及验证码处理 |
| `scu_sso` | `sso_qrcode_new` / `sso_qrcode_status` | 生成微信二维码及检查授权状态 |
| `scu_ele` | `ele_get_balance` / `ele_history` | 宿舍空调和照明剩余电量、单价及本地快照 |
| `scu_ele` | `ele_list_campuses` / `ele_list_buildings` / `ele_list_units` | 查询校区、楼栋和单元 |
| `scu_ele` | `ele_bind_room` | 切换电费绑定房间 |
| `scu_wfw` | `wfw_card_status` | 一卡通余额、今日消费及近 30 天流水 |
| `scu_wfw` | `wfw_network_status` / `wfw_network_offline` | 查询在线终端及下线指定设备 |
| `scu_wfw` | `wfw_search_apps` / `wfw_payment_hub` | 微应用搜索和缴费入口 |

## 快速开始

安装 uv，在仓库根目录运行。项目要求 Python 3.12 或更高版本，默认使用 3.12。以下 shell 命令适用于 Linux、macOS 或 WSL。

```sh
uv sync
PYTHONPATH=mcp uv run python -m chaoxing.server
```

第二条命令会启动 stdio 服务并等待 MCP 客户端连接。要启动其他服务，将 `chaoxing` 替换为功能矩阵中的服务名。

## 配置

如需使用账号密码登录，将模板放到本地配置目录。仅填写需要的服务，账号文件权限须为 `600`。

```sh
mkdir -p -m 700 ~/.config/scu-mcp
install -m 600 credentials.example.json ~/.config/scu-mcp/credentials.json
```

- **学习通**读取 `chaoxing` 项，首次调用工具时自动登录，随后复用本地 Cookie。也可用 `CHAOXING_USER`、`CHAOXING_PASS` 覆盖对应字段。
- **本科教务**读取 `scu_jwc` 项，也可用 `SCU_JWC_USER`、`SCU_JWC_PASS` 覆盖对应字段。在仓库根目录运行 `PYTHONPATH=mcp uv run python -m scu_jwc.scu_login_interactive`，在弹出的 Chrome 窗口输入验证码并提交一次。查询工具复用保存的会话。也可使用脚本的 `--import-cookies` 参数导入保存在配置目录中、权限为 `600` 的浏览器 JSON Cookie。
- **统一认证**可用 `sso_qrcode_new` 生成图片，用已绑定统一认证的微信扫码，再以返回的 `code` 调用 `sso_qrcode_status`。密码登录读取 `scu_sso` 项，需要 OpenSSL 3 或更高版本。手工识别验证码时先传 `auto_ocr=false`，再提交返回的 `challenge_id` 及验证码。可用 `uv sync --extra ocr` 安装可选的 OCR 依赖。
- **宿舍电费与微服务**共用统一认证会话。令牌过期后，先通过 `scu_sso` 重新登录。

## 接入 MCP 客户端

下列示例都注册 `chaoxing`。将 `/path/to/scu-mcp` 换成检出的仓库目录。为其他服务另建一项并替换名称和模块名。若客户端找不到 `uv`，可在客户端配置中使用该机器上的 uv 可执行文件路径。

### Orca

```sh
orca bot tools add "uv run --directory /path/to/scu-mcp env PYTHONPATH=mcp python -m chaoxing.server" --name chaoxing
```

### Claude Desktop

将此片段合并到 `claude_desktop_config.json` 的 `mcpServers` 中。

```json
{
  "mcpServers": {
    "chaoxing": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/scu-mcp", "python", "-m", "chaoxing.server"],
      "env": {"PYTHONPATH": "mcp"}
    }
  }
}
```

### 通用 stdio

```json
{
  "transport": "stdio",
  "command": "uv",
  "args": ["run", "--directory", "/path/to/scu-mcp", "python", "-m", "chaoxing.server"],
  "env": {"PYTHONPATH": "mcp"}
}
```

## 安全与合规

- 凭据只保存在本机，登录时由服务提交给相应的上游登录端点。会话、凭据及导出的成绩和日历包含个人信息，请勿提交到 Git 或转发给他人。项目不收集遥测。详见 [SECURITY.md](SECURITY.md)。
- 换房绑定（`ele_bind_room`）和远程下线设备（`wfw_network_offline`）默认禁用，每次写操作都须显式传入 JSON 布尔值 `confirm=true`。本地待办写入还须设置 `SCU_ENABLE_TODO_WRITES=1`。
- 仅供个人学习与自用。请勿高频轮询，勿用于抢课、刷课等可能违反校方规定的用途。账号因频繁请求被锁定的风险由使用者自负。

For personal use and learning only. Room binding and remote device logout require explicit confirmation.

## 已知限制

- 接口来自对网页交互的观察，上游修改登录流程、验证码、页面或响应结构可能导致工具失效。部分服务可能要求校园网访问。
- 本科教务适配现有 HTTP 入口。HTTP 传输缺少 TLS 保护，请在可信网络使用。交互登录每次最多提交一次，验证码或账号校验失败后需重新启动。会话过期后重新登录。
- 历史学期的日历导出需要指定教学第一周周一。空闲教室以教务登记占用为准，实际开放以现场为准。
- 电量历史从首次成功查询起累积，充值会影响快照差值。上游缺少余额、并发上限或其他字段时，部分结果可能显示为空。

## 致谢与许可

### 致谢 / Acknowledgements

感谢 AR-26710-1 开源的 [dsh-plugin-scu-urp](https://github.com/AR-26710-1/dsh-plugin-scu-urp)（MIT License）。本项目借鉴了其川大教务 URP 接口协议，包括登录流程、加盐密码算法及课表、成绩、考试和空闲教室接口，也参考了竹云 IDaaS 统一认证与 CAS 票据链路、电费与微服务（WFW）接口规范，以及 ICS 日历导出思路。没有这个项目的前期逆向工作，本项目不可能完成。

本项目采用 [MIT License](LICENSE)。上游完整版权声明与许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
