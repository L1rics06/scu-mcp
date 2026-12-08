# 参与贡献 / Contributing

本项目封装了通过逆向分析得到的网页接口。上游更改登录流程或数据结构时，相关功能可能失效。欢迎提交 PR 修复接口和解析逻辑，也欢迎补充脱敏的模拟响应。

在仓库根目录运行 `uv sync` 和 `uv run pytest`。测试使用模拟数据，无需校园网或真实账号。请在 PR 中注明涉及的服务、验证方式和已知限制，并从提交及截图中移除凭据、会话和个人数据。

Interface fixes and tests with synthetic data are welcome.
