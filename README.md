# CUAI 下游中转站技能

下游站主从 CUAI 已授权的公开号池中自选接入，在本站独立定价。Skill 使用 CUAI 签发的安装令牌读取公开目录和实扣，并为已选号池创建或复用 CUAI 模型 Key。下游模型连接使用 CUAI 公开网关。

**`v1.1.0-rc4` 是 Skill 源码预览。** 实际接入需要 CUAI 主站启用 v2 接口，以及通过审查的 CUAI 专用 backend192 下游运行包。CUAI 生产 v2 接口尚未开放。本次预览不附下游运行包或 v2 后端补丁。

```sh
gh skill install XuanRuiii/cuai-relay-skill cuai-relay-deploy@v1.1.0-rc4 --agent codex --scope user
```

接入方式见 [Skill 入口](skills/cuai-relay-deploy/SKILL.md)，主站与下游运行版要求见 [CUAI 主站配置](skills/cuai-relay-deploy/references/cuai-main.md)。已经安装旧预览的站点见 [迁移说明](skills/cuai-relay-deploy/references/onboarding.md)。

## 下游站主操作

1. 本人登录 CUAI 并授权给自己的下游。查看自己能用的公开号池。
2. 明确选择接入项。默认空选，只有选中且仍获授权的号池才请求模型 Key。
3. 在本站为新池配置售价并启用。后续同步维护目录和连接，保留本站价格。需要核算采购支出时查询 CUAI 逐笔实扣。

## 部署前提

新站需要独立审查的下游 ZIP 和可信 SHA-256。发布维护者检查实际制品中的源码、编译产物、前端与运维文件。旧完整包含供应商地址线索，不能用于该保密部署。部署步骤见 [部署说明](skills/cuai-relay-deploy/references/deployment.md)。

[验证记录](VALIDATION.md) 包含本版及此前预览的测试范围。

## 许可

本仓库技能及脚本使用 [MIT License](LICENSE)。
