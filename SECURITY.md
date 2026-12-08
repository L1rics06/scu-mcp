# 安全政策 / Security Policy

账号密码配置位于 `~/.config/scu-mcp/credentials.json`，请将文件权限设为 `600`，建议配置目录权限设为 `700`。服务将会话、Cookie 和本地快照存放在同一目录，并以仅当前用户可读写的权限保存。账号密码会在登录时提交至对应的上游服务。

本项目不收集任何遥测。MCP 客户端可能保存工具结果，请按客户端的隐私设置管理其中的二维码、课表、成绩和交易记录。

发现漏洞时，请使用 GitHub 仓库 **Security → Report a vulnerability** 私下报告，并提供受影响的提交、复现步骤和影响范围。若仓库暂未启用私下报告，可开一个仅请求私下联络方式的 issue。请在提交报告前移除凭据、Cookie、令牌及个人数据。

Report vulnerabilities privately and redact credentials and personal data from reports.
