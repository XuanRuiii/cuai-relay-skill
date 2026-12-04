# CUAI 下游中转站技能

下游站主从 CUAI 已授权的公开号池中自选接入，在本站独立定价。Skill 使用 CUAI 签发的安装令牌读取公开目录和实扣，并为已选号池创建或复用 CUAI 模型 Key。下游模型连接使用 CUAI 公开网关。

**正式版 `v1.2.0` 绑定 CUAI 专用运行包 `2.2.0`。** 一条部署命令完成下载、SHA-256 校验和 Docker 启动，再由站主本人授权并选号池。

```sh
gh skill install XuanRuiii/cuai-relay-skill cuai-relay-deploy@v1.2.0 --agent codex --scope user
```

接入方式见 [Skill 入口](skills/cuai-relay-deploy/SKILL.md)，主站与下游运行版要求见 [CUAI 主站配置](skills/cuai-relay-deploy/references/cuai-main.md)。已经安装旧预览的站点见 [迁移说明](skills/cuai-relay-deploy/references/onboarding.md)。

## 一键部署与接入

在部署主机运行下面一条命令。将 `<skill-dir>` 换成 Skill 的安装目录。

```sh
python3 <skill-dir>/scripts/deploy.py setup \
  --target /opt/cuai-relay --admin-email owner@example.com
```

脚本从 GitHub 下载固定版本运行包、验证 SHA-256、启动本站并接入 CUAI。本人在网页完成注册或登录与验证，授权后可查看公开号池。站主自己选号池、定售价并启用。 [部署说明](skills/cuai-relay-deploy/references/deployment.md)

## 下游站主操作

1. 本人登录 CUAI 并授权给自己的下游。查看自己能用的公开号池。
2. 明确选择接入项。默认空选，只有选中且仍获授权的号池才请求模型 Key。
3. 为新池核对公开参考价并设置本站销售倍率，然后手动启用。跟随模式更新公开价，手工模式保留本站定价。需要核算支出时查询 CUAI 逐笔实扣。公开价格同步和原生 MFA 后台会话的接口要求见 [迁移说明](skills/cuai-relay-deploy/references/onboarding.md)。

## 信息范围

站主可查看 CUAI 公网地址、获授权的公开池名称与模型、公开参考价格、本站专用凭据和逐笔实扣。公开名称沿用主站配置，包括可能提供来源线索的域名样式名称。站主也能根据用量与实扣估算自己的收费水平。供应商连接凭据和采购配置保存在 CUAI 主站。

## 部署前提

新站需要 Python 3.9+、Linux amd64 Docker Engine 和 Compose。发布维护者审查实际下游运行包的源码、编译产物、前端与运维文件，并固定版本与 SHA-256。旧完整包带有供应商地址线索，部署入口会拒绝已识别的旧包。

[验证记录](VALIDATION.md) 包含本版及此前预览的测试范围。

## 许可

本仓库技能及脚本使用 [MIT License](LICENSE)。
