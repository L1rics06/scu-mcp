# 第三方归属

本项目参考了 AR-26710-1 发布的 dsh-plugin-scu-urp，采用 MIT License。参考实现见 [AR-26710-1/dsh-plugin-scu-urp](https://github.com/AR-26710-1/dsh-plugin-scu-urp)。

- 川大教务 URP 接口协议，包括登录流程、加盐密码算法、课表、成绩、考试和空闲教室接口，以及 ICS 日历导出思路。参考 `URP_API_SPEC.md`、`server/urp_client.py`、`server/calendar_exporter.py` 和 `server/routers/academic.py`。
- 竹云 IDaaS 统一认证、微信扫码与 CAS 票据链路。参考 `ELECTRICITY_SPEC.md` 和 `server/auth_hub.py`。
- 宿舍电费的查询与绑定接口、余额快照，以及微服务（WFW）的一卡通、校园网、微应用搜索与缴费接口规范。参考 `ELECTRICITY_SPEC.md`、`WFW_API_SPEC.md`、`server/ele_client.py`、`server/ele_history.py` 和 `server/wfw_client.py`。

下方保留上游完整的 MIT 许可。

```text
MIT License

Copyright (c) 2026 dsh-plugin-scu-urp Contributors

Permission is hereby granted, free of charge, to any person obtaining a copy of
this software and associated documentation files (the "Software"), to deal in
the Software without restriction, including without limitation the rights to
use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies
of the Software, and to permit persons to whom the Software is furnished to do
so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
