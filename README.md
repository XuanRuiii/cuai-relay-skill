# CUAI × Sub2API 自建站 · 使用自己的服务器

**本仓库只用于自建。** 已有 Linux 服务器，请使用 `cuai-relay-deploy`，从[新站安装](#新站安装)开始。下文的“托管 Key”指自动同步的模型连接，不包含服务器托管。

**需要使用 CUAI 服务器？** 请到 [CUAI 下游建站](https://cuai.de5.net/downstream) 选择「CUAI 托管」，通过售后微信联系并添加 CUAI 站长，取得同意后使用独立的[托管版 `cuai-hosted`](https://github.com/XuanRuiii/cuai-hosted-skill) 申请。无需安装自建版。

通过自己的 CUAI 账号，把可用号池自动接入自己的 Sub2API 中转站。CUAI 负责网关转发；下游站主自己决定售价、倍率和启停。

**Skill v1.5.7** 配套 **CUAI 专用 Sub2API 运行包 2.3.0-cny1**，新站直接使用人民币账本。运行包包含后端、用户站点和原生管理后台，通过 Docker Compose 配套启动 PostgreSQL 和 Redis。模型连接统一指向 CUAI 公开网关。

v1.5.7 支持[同一把 GPT Key 聊天和生图](skills/cuai-relay-deploy/references/gpt-images.md)。对已公开生图和按张计费的 GPT Image 池，新建托管组默认启用原生图片独立倍率 1；已有组保留站主定价。`once` 和 `review` 的 `gpt_images` 列出各池本地模型和开关。Codex 自然语言出图可按指南选配客户端 MCP；同步目录本身不会让文本模型自动画图。

v1.5.6 支持在 Sub2API 账号管理中保留原绑定并多选同协议自建组，一把托管 Key 可以服务多个组。每组可独立手填三位小数价格。旧 OpenAI 账号不再补开透传。已删除 Key 支持站主单池续接，协议变化需确认同协议目标。详见[操作说明](skills/cuai-relay-deploy/references/sync-api.md#号池待确认)。

主站对旧同步器继续返回标准档人民币参考价，避免仅因存在 Fast 或 Flex 就把在售模型误判为无报价。旧同步器的附加档位沿用本站配置。v1.5.5 在跟随价模式下同步原生 Fast、Flex 倍率，标准价不重复乘 CUAI 倍率。手工定价、本站销售倍率和手工停用状态保留。

已有人民币站点更新 Skill 后，在站点主机的新版 Skill 目录执行（替换为实际部署目录）：

```bash
python3 scripts/sync.py once --target /opt/cuai-relay
python3 scripts/sync.py review --target /opt/cuai-relay
python3 scripts/sync.py install-service --target /opt/cuai-relay
```

`once` 成功再用 root 运行 `install-service` 更新常驻同步器。`review` 读取最近成功同步结果：`pending_pools` 等待接入确认，`waiting_for_local_activation` 等待本站启用，`waiting_for_local_pricing` 等待本站定价，`unpriced_reference_models` 表示跟随价池缺少主站参考价，`unmapped_reference_models` 表示报价不能映射。恢复池、新池和已删 Key 仍由站主决定。无需重装运行包。

v1.5.3 按站主在 CUAI 用户端可见且有权绑定的公开目录同步。`catalog_view` 为 `customer` 表示主站已支持用户端目录。`legacy` 表示主站仍在返回旧版目录，组合池及推理参数可能缺失。维护者可查看[主站补丁](server-patch/README.md)。

旧 2.2.0 站点需要先备份、停写并迁移账本，再升级运行包和同步器。只安装新版 Skill 不会替远程站点完成迁移；新版同步器会拒绝向旧美元运行版导入人民币价卡。

本版同步公开推理档位、上下文和最大输出上限，运行包保留 `persistent` 并向客户端目录提供输出上限。同步只使用公开能力，不携带 CUAI 内部供应商 URL、Key 或采购倍率。覆盖范围与保留规则见 [参数覆盖与运行版兼容](skills/cuai-relay-deploy/references/sync-api.md#参数覆盖与运行版兼容)。

2026-12-19 v1.4.0 补齐了撤池后的模型目录清理、托管连接默认透传与换 Key 时的配置保留，新增 `follow-all`、`follow-new` 命令，并同步 CUAI 对外公开的分组设置。

## 已实现的功能

| 功能 | 实际行为 |
| --- | --- |
| 按 CUAI 账号接入 | 站主本人登录并授权一次，脚本保存本安装的同步凭据；不需要手工填写授权编号。 |
| 自动创建 API Key | 自动发现账号有权限使用的公开号池，站主确认后在该账号下创建或复用 Key，并配置到本站 Sub2API 连接。 |
| 持续同步 | 默认每轮完成后等待 10 秒，继续检查新增号池、关闭或撤回权限的号池、模型增减、公开参数和参考价变化。 |
| 下游自主经营 | 新池默认停用并采用手工定价，等待站主设置售价和倍率、确认启用。 |
| 可选跟随参考价 | 只有明确设置为 `follow_cuai_reference` 的池才更新本站价卡；本站销售倍率和手工停用状态保留。 |
| 断链后继续 | 失败会报错，保留上次有效配置；重试复用已创建的 Key 和连接，不重复开户。 |

CUAI 端使用站主本人的用户授权接口，自动发现池，确认后创建或复用用户 Key；本站使用 **Sub2API 后台接口 + 后台同步服务** 写入分组和连接。首次 CUAI 登录在 CUAI 网页完成，再由部署程序读取本人短期会话，不需要 CUAI 管理员权限或逐池手工建 Key。当前没有在 Sub2API 页面内新增 CUAI 登录或同步设置面板。

10 秒是相邻同步轮次之间的等待时间，传播还需要接口请求与本站写回时间；这不是主站主动推送。CUAI 撤池或删模型后，对应下游目录和路由自动移除，保留历史账单。

同步仅限 **CUAI 已对外发布运营、当前启用且该账号有权使用** 的号池。`all_authorized` 不包含主站内部、未发布、隐藏、停用或已删除的池。

## 新站安装

部署主机需要 Python 3.9+、Linux amd64、Docker Engine 和 Compose。默认自动同步使用 systemd，需要以 root 运行部署命令。

先在使用 Codex 的环境安装 Skill：

```sh
gh skill install XuanRuiii/cuai-relay-skill cuai-relay-deploy@v1.5.7 --agent codex --scope user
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
3. 程序自动发现授权号池，列出待确认项，并安装默认间隔 10 秒的同步服务。
4. 用 `review` 查看，选择 `join` 后自动配置 Key 和连接。在本站后台设置新池的售价、销售倍率并启用。未定价的新池保持停用。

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

这个模式每轮读取账号最新的授权目录，未来新增池进入待确认列表。默认采用 `manual`，不会用 CUAI 参考价覆盖本站售价。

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

## 号池变更由站主确认

v1.5.4 的 `once`、`watch` 输出 `pending_pools`，包含公开名称、公开 ID、模型、原因和处理提示。新池、恢复开放的池和已删除托管 Key 的池等待站主决定。已接入池继续同步改名、模型和公开参数并记录变化；撤池、撤权或移除模型立即收回相应路由。手工价和本站倍率保留。

从 Skill 目录运行 `python3 scripts/sync.py review --target /opt/cuai-relay`。选 `join` 接入或 `skip` 跳过。`deleted` 用 `renew` 单池续接；换协议用 `adopt` 预览后指定同协议组。详见[接入决定与重新授权](skills/cuai-relay-deploy/references/sync-api.md#号池待确认)。

## 同步结果

立即同步一次：

```sh
python3 <skill-dir>/scripts/sync.py once --target /opt/cuai-relay
```

结果报告新增或移除的池、实际停用的池、模型增减、参考价变化和等待本站启用的池。后台运行时，同样的结果写入服务日志，可用 `journalctl -u <安装时返回的服务名>` 查看。

同步器从 `/api/v2/relay/group-settings` 读取公开分组开关与高峰设置，并写入本站分组接口：`long_context_pricing_enabled`、`allow_image_generation`、`image_count_billing`、`peak_enabled`、`peak_start`、`peak_end`、`peak_multiplier`、`subscription_type`。同步不改本站销售倍率和启停状态；按组 `peak_timezone` 目前仅报告为不支持并沿用本站全局时区。旧主站没有设置接口时仍可同步号池和价格。目录字段消失时只清理同步器此前写入的值，站主手工改动会保留。

最近成功同步的参考报价和变更摘要保存在本站 `.cuai-sync-state.json`，与本站售价分开。主站网络故障或返回不完整目录时，程序明确报错，不把故障当成“全部关池”。主站成功返回完整目录后，已关闭或撤回权限的池会停用，已移除的模型会从托管目录和路由移除。

`selection_mode` 为 `all_authorized` 才会发现未来新池；`enabled` 保持固定名单。新池出现在 `waiting_for_local_activation` 表示已经同步、等待本站定价启用。`waiting_for_local_pricing` 列出已同步参数但缺少本站售价的模型，不会绕过定价开放调用。CUAI 删除的池会停用并退出可用目录，历史组记录与价卡仍保留。

需要全部公开号池自动跟随时，在接入或升级时从新版 Skill 目录执行下面两步，之后由常驻服务处理 CUAI 的池和模型变动。`follow-all` 将旧固定名单切换为自动发现，保留已有排除项及定价模式，并立即同步：

```sh
python3 <skill-dir>/scripts/sync.py follow-all --target /opt/cuai-relay
python3 <skill-dir>/scripts/sync.py install-service --target /opt/cuai-relay
```

如果旧站使用 `enabled` 固定名单，只想从现在开始发现未来新增池、暂时保持当前未选池排除，可运行：

```sh
python3 <skill-dir>/scripts/sync.py follow-new --target /opt/cuai-relay
```

该命令先完整校验公开目录和公开参考价，再写入 `all_authorized` 与当前排除项；任一上游请求失败时保留原 `enabled` 文件。之后运行 `install-service` 将新版同步脚本更新到后台服务。

撤池或失去可用 Key 时，新版同时清空托管分组模型路由、账号模型列表及公开目录。旧 OpenAI 账号透传保持原样，新建默认值可配置；轮换 Key 保留现有非敏感连接配置。

## 已有站点升级

- 旧 2.2.0 使用美元账本。按[人民币升级步骤](skills/cuai-relay-deploy/references/cny-upgrade.md)先备份、排空请求并停写，使用站主明确指定的正汇率迁移余额、售价和历史费用，再换成 2.3.0-cny1。倍率、Token 和已是人民币的实付金额不换算。不要用 `setup` 覆盖旧目录或创建新数据库代替迁移。
- 原有 `enabled` 手选号池配置保持原范围，不会因升级自动扩大。需要纳入当前全部公开授权池时执行 `follow-all`；只跟随未来新增池时执行 `follow-new`。
- 本站确认 `ledger_currency=CNY`、`ledger_epoch=cny-v1` 且主站人民币接口就绪后，运行 `once` 核对结果，再运行以下命令更新后台同步脚本：

```sh
python3 <skill-dir>/scripts/sync.py install-service --target /opt/cuai-relay
```

- **只更新你电脑上的 Skill 不会升级远程站点。** 必须在部署主机使用新版脚本执行上述命令。成功返回 `active: true` 和运行脚本摘要；支持更新旧生成服务的 Python 路径、间隔和本站地址，自定义服务在覆盖脚本前报错。
- 普通官方 Sub2API 需要先具备 CUAI 专用运行版的参考价、托管路由和状态接口，不能直接假定任意版本都兼容。迁移前保留原数据库、账单、价卡及连接映射，按 [旧站迁移](skills/cuai-relay-deploy/references/onboarding.md) 操作。

## 验证和文档

v1.5.3 通过 183 项合成测试，覆盖用户端目录、Gemini 分组、目录降级保护和正式撤池。v1.5.2 已用隔离 PostgreSQL 验证托管池改名。已经在旧版丢失自动恢复标记的池仍需站主核对后启用。各部署主机仍需更新后台脚本。

v1.5.0 通过 170 项 Python 回归，包含人民币协议、旧运行版拒绝、公开能力、价格同步与站主设置保留。运行包在 HPC 隔离 PostgreSQL、Redis 和合成上游验证新装、迁移及普通/流式人民币扣费。具体计数和实测范围见[验证记录](VALIDATION.md)。发布运行包不代表任何远程下游已完成升级。

- [Skill 入口](skills/cuai-relay-deploy/SKILL.md)
- [账号授权、同步接口和实扣查询](skills/cuai-relay-deploy/references/sync-api.md)
- [部署说明](skills/cuai-relay-deploy/references/deployment.md)
- [旧站迁移](skills/cuai-relay-deploy/references/onboarding.md)
- [CUAI 主站配置](skills/cuai-relay-deploy/references/cuai-main.md)
- [验证记录](VALIDATION.md)

## 许可

本仓库 Skill 与脚本使用 [MIT License](LICENSE)。运行包中各组件保留各自的许可声明。
