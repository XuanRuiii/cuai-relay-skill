# CUAI × Sub2API 下游中转站

通过自己的 CUAI 账号，把可用号池自动接入自己的 Sub2API 中转站。CUAI 负责网关转发；下游站主自己决定售价、倍率和启停。

**Skill v1.3.1** 使用已审查的 **CUAI 专用 Sub2API 运行包 2.2.0**。运行包包含后端、用户站点和原生管理后台，通过 Docker Compose 配套启动 PostgreSQL 和 Redis。模型连接统一指向 CUAI 公开网关。

Skill v1.3.1 继续下载存放在 v1.2.0 发布页的运行包 2.2.0；本次修复旧同步服务升级被阻止的问题，运行包和校验值保持不变。

## 已实现的功能

| 功能 | 实际行为 |
| --- | --- |
| 按 CUAI 账号接入 | 站主本人登录并授权一次，脚本保存本安装的同步凭据；不需要手工填写授权编号。 |
| 自动创建 API Key | 自动发现账号有权限使用的公开号池，在该账号下逐池创建或复用 Key，并配置到本站 Sub2API 连接。 |
| 持续同步 | 默认每 60 秒检查新增号池、关闭或撤回权限的号池、模型增减和公开参考价变化。 |
| 下游自主经营 | 新池默认停用并采用手工定价，等待站主设置售价和倍率、确认启用。 |
| 可选跟随参考价 | 只有明确设置为 `follow_cuai_reference` 的池才更新本站价卡；本站销售倍率和手工停用状态保留。 |
| 断链后继续 | 失败会报错，保留上次有效配置；重试复用已创建的 Key 和连接，不重复开户。 |

这些功能通过 **Sub2API 后台接口 + 后台同步服务** 实现。首次 CUAI 登录在 CUAI 网页完成，再由部署程序读取本人短期会话；当前没有在 Sub2API 页面内新增 CUAI 登录或同步设置面板。

同步仅限 **CUAI 已对外发布运营、当前启用且该账号有权使用** 的号池。`all_authorized` 不包含主站内部、未发布、隐藏、停用或已删除的池。

## 新站安装

部署主机需要 Python 3.9+、Linux amd64、Docker Engine 和 Compose。默认自动同步使用 systemd，需要以 root 运行部署命令。

先在使用 Codex 的环境安装 Skill：

```sh
gh skill install XuanRuiii/cuai-relay-skill cuai-relay-deploy@v1.3.1 --agent codex --scope user
```

再在部署主机运行，将 `<skill-dir>` 换成 Skill 目录：

```sh
python3 <skill-dir>/scripts/deploy.py setup \
  --target /opt/cuai-relay \
  --admin-email owner@example.com
```

程序下载固定版本运行包、验证 SHA-256、启动本站，并引导完成接入：

1. 在本站 `/native/admin/dashboard` 登录，确认管理员协议。本站初始凭据保存在 `/opt/cuai-relay/.env`。
2. 在 CUAI 网页注册或登录，本人完成验证码或 MFA；按部署程序提示提供短期会话。也可以使用 `--session-file` 指定本人保存的 `0600` 私有会话文件。
3. 程序自动发现授权号池、创建或复用 CUAI Key、配置本站分组和连接，并安装每 60 秒同步的服务。
4. 在本站后台设置新池的售价、销售倍率并启用。未定价的新池保持停用。

途中等待管理员确认或发生网络故障时，处理后重复同一条 `setup` 即可。已有凭据、安装授权和站点数据会复用。

默认本站地址为 `http://127.0.0.1:8080`。公网 HTTPS、域名和手工部署说明见 [部署说明](skills/cuai-relay-deploy/references/deployment.md)。

已有其他监督程序、无需安装 systemd 服务时，给 `setup` 加 `--no-auto-sync`，并让自己的监督程序持续运行：

```sh
python3 <skill-dir>/scripts/sync.py watch --target /opt/cuai-relay
```

单独运行一次 `once` 不会持续同步。

## 号池选择和自主定价

新站默认配置 `/opt/cuai-relay/cuai-relay-pools.json`：

```json
{
  "mode": "all_authorized",
  "excluded": [],
  "price_modes": {}
}
```

这个模式每轮读取账号最新的授权目录，未来新增池也会自动接入。默认采用 `manual`，不会用 CUAI 参考价覆盖本站售价。

不需要某个池时，把该池的真实公开 ID 加入 `excluded`。要跟随某个池的 CUAI 参考价时，在 `price_modes` 中为它设置 `follow_cuai_reference`：

```json
{
  "mode": "all_authorized",
  "excluded": [],
  "price_modes": {
    "svc_a1b2c3d4e5f6a1b2c3d4e5f6": "follow_cuai_reference"
  }
}
```

示例 ID 不是实际号池。运行下面的命令查看自己账号的真实目录和公开参考价：

```sh
python3 <skill-dir>/scripts/sync.py catalog --target /opt/cuai-relay
```

CUAI 参考价已经包含 CUAI 展示倍率，本站销售倍率另行应用。下游在 CUAI 的实际消费作为采购成本，站主自行设置售价和倍率，并在本站模型广场展示。

每个 CUAI 号池对应的本站托管账号并发上限为 `9999`，升级后下次同步也会校正旧账号的并发上限。

## 同步结果

立即同步一次：

```sh
python3 <skill-dir>/scripts/sync.py once --target /opt/cuai-relay
```

结果报告新增或移除的池、实际停用的池、模型增减、参考价变化和等待本站启用的池。后台运行时，同样的结果写入服务日志，可用 `journalctl -u <安装时返回的服务名>` 查看。

最近成功同步的参考报价和变更摘要保存在本站 `.cuai-sync-state.json`，与本站售价分开。主站网络故障或返回不完整目录时，程序明确报错，不把故障当成“全部关池”。主站成功返回完整目录后，已关闭或撤回权限的池会停用，已移除的模型会从托管目录和路由移除。

`selection_mode` 为 `all_authorized` 才会发现未来新池；`enabled` 保持固定名单。新池出现在 `waiting_for_local_activation` 表示已经同步、等待本站定价启用。上游删除的池会停用，历史组记录与价卡仍保留。

## 已有站点升级

- 已通过旧版 Skill 部署的站点可以更新 Skill 后继续使用运行包 2.2.0，无需因本次升级重启模型转发服务。
- 原有 `enabled` 手选号池配置保持原范围，不会因升级自动扩大。需要自动发现未来新池时，改成上面的 `all_authorized` 配置，并保留自己的 `price_modes`。
- 先运行 `once` 核对结果，再运行以下命令更新后台同步脚本：

```sh
python3 <skill-dir>/scripts/sync.py install-service --target /opt/cuai-relay
```

- **只更新你电脑上的 Skill 不会升级远程站点。** 必须在部署主机使用新版脚本执行上述命令。成功返回 `active: true` 和运行脚本摘要；支持更新旧生成服务的 Python 路径、间隔和本站地址，自定义服务在覆盖脚本前报错。
- 普通官方 Sub2API 需要先具备 CUAI 专用运行版的参考价、托管路由和状态接口，不能直接假定任意版本都兼容。迁移前保留原数据库、账单、价卡及连接映射，按 [旧站迁移](skills/cuai-relay-deploy/references/onboarding.md) 操作。

## 验证和文档

v1.3.1 通过 127 项 Python 回归及 Linux systemd 单元静态检查，覆盖同步服务升级、托管账号并发 9999、自动发现、幂等建连、断链恢复、关池、删模型及本地定价保留。真实临时 PostgreSQL 目录更新验证见 v1.3.0 记录。本次继续使用先前已审查和验收的运行包，不代表已替每个下游完成生产接入或真实计费验收。

- [Skill 入口](skills/cuai-relay-deploy/SKILL.md)
- [账号授权、同步接口和实扣查询](skills/cuai-relay-deploy/references/sync-api.md)
- [部署说明](skills/cuai-relay-deploy/references/deployment.md)
- [旧站迁移](skills/cuai-relay-deploy/references/onboarding.md)
- [CUAI 主站配置](skills/cuai-relay-deploy/references/cuai-main.md)
- [验证记录](VALIDATION.md)

## 许可

本仓库 Skill 与脚本使用 [MIT License](LICENSE)。运行包中各组件保留各自的许可声明。
