---
name: cuai-relay-deploy
description: 接入只使用 CUAI backend192 的下游中转站。站主从获授权公开号池中自主选择，独立设置本站售价，按 CUAI 实扣查账。用于 CUAI 下游部署、号池同步或接入排故。
license: MIT
---

# CUAI 下游中转站

本站的模型连接使用 CUAI 公网入口 `https://cuai.de5.net` 和 CUAI 签发的模型 Key。部署或接入使用已审查的 CUAI 专用运行版。供应商账号、URL、Key 和计价配置由 CUAI 主站持有。

## 接入流程

1. 读 [部署说明](references/deployment.md) 检查应用版和来源。新站使用经离线审查且有独立 SHA-256 的精简下游 ZIP。已有站点先运行 `scripts/sync.py preflight --target /absolute/path/cuai-relay`，只有地址时使用 `--local-url` 做匿名探测。新接口未就绪时将 [主站配置](references/cuai-main.md) 交给维护者。
2. 下游本人完成 CUAI 登录和验证。按 [授权与同步](references/sync-api.md) 换取本站安装令牌，再用 `scripts/sync.py catalog` 读取公开号池。请站主明确选择要接入的号池，默认空选。将选择保存在本站的 `cuai-relay-pools.json`，然后运行 `once` 或 `connect`。
3. 新接入号池等站主在本站后台配置售价并手动启用。同步维护已选号池的连接、已授权模型名单和上下架，保留本站定价和历史记录。使用 `usage` 查询 CUAI 的逐笔实扣。需要后台轮询时，在首次成功后运行 `install-service`，或用已有监督程序运行 `watch`。

## 验收

核实未选池没有建 Key、未开价的新池没有启用、已选池仅转发到 CUAI，以及 CUAI 更新目录时本站售价不变。既有站点的版本迁移见 [迁移说明](references/onboarding.md)。真实调用使用获授权的测试账号和额度。对凭据只报告私有文件位置。
