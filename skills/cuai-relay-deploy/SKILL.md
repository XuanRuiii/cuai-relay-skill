---
name: cuai-relay-deploy
description: 部署或接入基于 CUAI backend192 的独立下游中转站，协助开户和本人授权，自动为可用号池创建 Key，持续同步模型与采购价并保留本站售价。用于 CUAI 专用下游一键建站、号池同步或接入排故。
license: MIT
---

# CUAI 下游中转站

下游有自己的站点、数据库、管理员和客户，模型请求通过下游自己的 CUAI Key 转发到 `https://cuai.de5.net`。本技能操作下游站点及其 CUAI 账号，不修改 Codex 的供应商设置。

## 选择入口

- **已有站点。** 在其主机运行 `scripts/sync.py preflight --local-url http://127.0.0.1:8080`，或用 `--target /absolute/path/cuai-relay` 从安装配置读地址。分别检查 CUAI 主站和本站同步路由。HTTP 401 表示匿名请求到达鉴权入口，后续仍需验证登录及同步。任一侧 404 时先解决该侧接口。
- **新建站点。** 读 [部署说明](references/deployment.md)，使用已提供的 backend192 下游发行包和可信 SHA-256。只给了源码版本或旧包时，先核对兼容发行包，不能把老版压缩包当作 backend192。部署需要目标主机、目录和管理员邮箱，复用已有信息。

## 首次接入

1. 让本站管理员通过 `/native/admin/dashboard` 阅读并确认管理员协议。协助下游到 CUAI 注册或登录，可填写他提供的普通资料。邮箱验证码、图形验证码和 MFA 由本人完成。
2. 读 [授权与同步](references/sync-api.md) 获取私有会话交接方式。已有合法的短期会话后，在目标主机调用 `scripts/sync.py connect --target /absolute/path/cuai-relay --session-file /private/session.json`。手工安装的站点增加 `--installation-name`，之后保持同一个名称。重复执行复用已存的安装授权。
3. 首次成功后，需持续同步且目标具备 systemd/root 权限时执行 `scripts/sync.py install-service --target /absolute/path/cuai-relay --interval 60`。已有监督程序可运行 `watch`。需要即时同步时运行 `once`。

自动接入限于该采购账号可用、对其可见且受支持的 CUAI 号池。一池一 Key，保留本站展示倍率 D、独立销售系数 S、独立媒体费率和历史账单。确认完整快照后才下架，接口故障保留最近一次有效配置。上游采购价与本站新请求实扣分别核验。

## 验收

按实际结果汇报本站健康、登录授权、导入号池与 Key、周期任务、参考价、实际模型调用及逐笔扣费。需要真实调用时先确认该账号与额度可用于测试；逐笔核对用 `request_id`，费用以账单 `actual_cost` 为准。私有文件只报路径；不把账号密码、短期会话、同步凭据或模型 Key 写进对话、日志和仓库。
