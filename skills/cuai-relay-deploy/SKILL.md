---
name: cuai-relay-deploy
description: 一键部署或接入只使用 CUAI backend192 的下游中转站。站主自选获授权的公开号池、独立定价、查询 CUAI 实扣。用于新站部署、号池同步或接入排故。
license: MIT
---

# CUAI 下游中转站

本站的模型连接使用 CUAI 公网入口 `https://cuai.de5.net` 和 CUAI 签发的模型 Key。部署或接入使用已审查的 CUAI 专用运行版。供应商账号、URL、Key 和计价配置由 CUAI 主站持有。

## 接入流程

1. 新站先读 [部署说明](references/deployment.md)。正式运行包已绑定且主站 v2 开放后，在部署主机运行 `scripts/deploy.py setup --target /absolute/path/cuai-relay --admin-email owner@example.com`。脚本校验运行包后启动本站，可重复运行以继续接入。当前源码预览尚未绑定运行包，CUAI 生产 v2 也未开放。已有站点可用 `scripts/sync.py preflight --target /absolute/path/cuai-relay` 做匿名探测，只有地址时用 `--local-url`。主站接口未就绪时，将 [主站配置](references/cuai-main.md) 交给维护者。
2. 站主确认本站管理员协议，在 CUAI 网页注册或登录并本人完成验证。`setup` 使用本人短期会话换取安装令牌，首次接入后显示公开号池。已有站点按 [授权与同步](references/sync-api.md) 完成同一流程。让站主确认要接入的号池，再把确认的 ID 写入本站的 `cuai-relay-pools.json` 并执行 `once`。新站默认空选。
3. 同步为 Skill 部署的站点补齐已选号池的公开名称和模型目录。站主在本站后台配置售价，运行同步绑定连接后，再手动启用。同步保留本站售价和已有公开配置。使用 `usage` 查询 CUAI 的逐笔实扣。需要后台轮询时，在首次成功后运行 `install-service`，或用已有监督程序运行 `watch`。

## 验收

核实未选池没有建 Key、未开价的新池没有启用、已选池仅转发到 CUAI，以及 CUAI 更新目录时本站售价不变。号池启用后，用本站测试客户创建 API Key，确认能选到本站公开号池。既有站点的版本迁移见 [迁移说明](references/onboarding.md)。真实调用使用获授权的测试账号和额度。对凭据只报告私有文件位置。
