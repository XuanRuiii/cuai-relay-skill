---
name: cuai-relay-deploy
description: 部署或接入 CUAI backend192 下游中转站。本人授权后使用 CUAI 签发的凭据创建号池 Key，同步模型与应付价并保留本站售价。用于 CUAI 下游部署、同步或接入排故。
license: MIT
---

# CUAI 下游中转站

下游有自己的站点、数据库和客户。所有模型请求与账号同步均经 `https://cuai.de5.net`。使用 CUAI 签发的安装令牌和模型 Key。无需索取供应商地址、密钥、账号或 CUAI 管理员凭据。

## 选择入口

- **已有站点。** 在其主机运行 `scripts/sync.py preflight --local-url http://127.0.0.1:8080`，或用 `--target /absolute/path/cuai-relay` 从安装配置读地址。接口匿名返回 `401` 表示到达鉴权入口；`404` 表示该入口尚未就绪。
- **新建站点。** 读 [部署说明](references/deployment.md)，使用经独立审查的精简下游 ZIP 与可信 SHA-256。部署需要目标主机、目录和管理员邮箱。
- **主站配置。** 主站接口缺失时，向有权限的维护者提供 [CUAI 主站配置](references/cuai-main.md)。

## 首次接入

1. 让本站管理员通过 `/native/admin/dashboard` 阅读并确认管理员协议。协助下游到 CUAI 注册或登录，可填写他提供的普通资料。邮箱验证码、图形验证码和 MFA 由本人完成。
2. 读 [授权与同步](references/sync-api.md) 获取私有会话交接方式。在目标主机调用 `scripts/sync.py connect --target /absolute/path/cuai-relay --session-file /private/session.json`。手工安装的站点增加 `--installation-name`，之后使用同一个名称。首次换取 CUAI 安装令牌，重复执行复用已有授权。
3. 首次成功后，需持续同步且目标具备 systemd/root 权限时执行 `scripts/sync.py install-service --target /absolute/path/cuai-relay --interval 60`。已有监督程序可运行 `watch`。需要即时同步时运行 `once`。

自动接入限于该账号可用、对其可见且受支持的 CUAI 号池。一池一 CUAI 模型 Key，保留本站展示倍率 D、独立销售系数 S、独立媒体费率和历史账单。确认完整快照后才下架，接口故障保留最近一次有效配置。

## 验收

按实际结果汇报两端预检、登录授权、导入号池、周期任务和价卡。真实调用使用已授权的测试账号和额度，逐笔按 `request_id` 核对用量及 `actual_cost`。私有文件只报路径。账号密码、短期会话、安装令牌和模型 Key 只在授权流程和目标主机私有配置中使用。
