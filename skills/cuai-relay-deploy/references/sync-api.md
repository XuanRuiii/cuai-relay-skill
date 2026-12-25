# 账号自动同步与实扣查询

CUAI 主站提供 v2 同步接口。本站使用含参考价与托管路由接口的 CUAI 专用人民币候选运行包 2.3.0-cny1。先在部署主机匿名探测两端，再以本站管理员身份验证本站运行版。

```sh
python3 <skill-dir>/scripts/sync.py preflight --target /opt/cuai-relay
```

## 登录一次，按账号自动同步

1. 本站管理员通过 `/native/admin/dashboard` 确认本站管理员协议。下游本人完成 CUAI 登录和验证码或 MFA。用本人正常登录取得的短期访问令牌，私下在终端输入或由本人放入部署主机权限为 `0600` 的私有文件。原生会话用 `{"access_token":"本人短期会话"}`，浏览器会话增加 `"kind":"browser"`。手工安装的站点指定稳定的 `--installation-name`。
2. 运行 `sync.py connect --target /opt/cuai-relay` 完成账号授权和首次同步。可指定 `--session-file`，终端输入原生令牌时使用 `--session-kind native`。脚本在后台建立本安装的同步授权并保存凭据，不需要站主领取或填写授权编号，也不需要 CUAI 管理员资格。
3. 首次接入默认持续发现 CUAI 已对外发布运营、当前启用且这个账号有权使用的公开号池，站主确认后在账号下逐池创建或复用模型 Key，再写入本站连接。内部、未发布、隐藏、停用和已删除的池不属于同步范围。配置保存在安装目录的 `cuai-relay-pools.json`，每次读取最新完整目录，不会把首次池列表固定下来。

CUAI 端使用 `/api/v1/relay/authorizations` 或 `/api/user/relay/authorizations` 建立用户安装授权，以该授权读取 `/api/v2/relay/catalog`，并通过 `/api/v2/relay/keys/reconcile` 创建或复用该用户的模型 Key。下游不使用 CUAI 管理员接口，也不取得供应商 URL、Key 或采购配置。

```json
{"mode":"all_authorized","excluded":[],"price_modes":{}}
```

4. `setup` 默认安装间隔 10 秒的自动同步服务；独立接入后运行 `sync.py install-service --target /opt/cuai-relay`。已有监督程序可以持续运行 `sync.py watch --target /opt/cuai-relay`。每轮完成后等待 10 秒，实际传播时间还包含接口请求和本站写回，不是推送。手动执行 `once` 可立即开始一轮同步。新增池经站主确认后自动配置但保持停用，等待站主设置自己的售价和倍率并启用。参考价变化会出现在同步结果中，只有显式选择跟随模式的池才改写本站价卡。

不想接入某个池时，将目录给出的 ID 加入 `excluded`；该池的本站托管连接会停用。旧的 `{"enabled":["svc_..."]}` 手选配置仍可用，只同步列出的池，不自动扩大范围。每个 ID 是 `svc_` 加 24 位十六进制字符，示例不是实际号池 ID。

站主要求未来新增池也自动跟随时，在部署主机执行：

```sh
python3 <skill-dir>/scripts/sync.py follow-all --target /opt/cuai-relay
python3 <skill-dir>/scripts/sync.py install-service --target /opt/cuai-relay
```

`follow-all` 在同步锁内将选择模式保存为 `all_authorized`，保留已有 `excluded`、`price_modes` 和托管映射，然后立即拉取完整目录并同步。它不会把新增池直接定价上线。若上游请求失败，已保存的自动发现模式仍有效，下次 `once` 或后台轮询继续处理。

已有明确全量自动同步要求时，将以上两步作为接入或升级工作完成并验证，不要求用户每次新增池都重跑。核对 `selection_mode: "all_authorized"`、后台服务 `active: true` 和运行脚本摘要；已有明确排除项继续保留。

已有 `enabled` 站点如果需要自动发现以后新上线的授权池，同时保持当前未选池继续排除，可执行：

```sh
python3 <skill-dir>/scripts/sync.py follow-new --target /opt/cuai-relay
python3 <skill-dir>/scripts/sync.py install-service --target /opt/cuai-relay
```

`follow-new` 在同步锁内先读取并验证完整的公开目录和公开参考价，再把当前目录中未列在 `enabled` 的池写入 `excluded`，保留已有 `price_modes`，并立即同步。目录或参考价请求失败时不会修改选择文件；后续轮询会继续使用原配置。未来新增池、撤回池和池内模型增减仍按 `all_authorized` 规则处理。

手工部署的站点通过自己的后台管理目录。先为新增号池和缺少公开身份的既有组保存公开资料，然后重跑 `once`。测试客户应能在本站选中已启用的公开号池并创建 API Key。

同步结果的 `changes` 包含 `new_pools`、`removed_pools`、`stopped_pools`、`models_added`、`models_removed`、`renamed_pools`、`settings_changed`、`capabilities_changed` 和 `reference_price_changes`；`watch` 将结果写入服务日志。可用 `journalctl -u <install-service 返回的服务名>` 查看。最近成功同步的完整参考报价保存在 `.cuai-sync-state.json` 的 `upstream_observed` 中，与本站售价分开；需要即时查询时运行 `sync.py catalog`。

公开目录的基础字段保持兼容；分组设置由 `GET /api/v2/relay/group-settings` 提供，并绑定同一 `catalog_revision`。同步器只接受并写入这些公开字段：`long_context_pricing_enabled`、`allow_image_generation`、`image_count_billing`、`peak_enabled`、`peak_start`、`peak_end`、`peak_multiplier`、`subscription_type`、`peak_timezone`。它们通过本站 `PUT /api/v1/admin/groups/{id}` 更新，不会覆盖本站 `rate_multiplier` 或 `status`。`peak_timezone` 只做公开字段校验并在结果的 `unsupported_public_settings` 中报告；当前 Sub2API 分组 PUT 没有按组时区字段，继续使用本站全局时区。旧主站没有设置接口时按兼容模式继续同步号池和价格。公开字段从目录中移除时，若该值是同步器此前写入的，会清回本站默认值；站主后来手动改过的值会保留。目录中的其他未知字段（包括内部供应商字段）直接 fail-closed。

### 号池待确认

`once` 和常驻 `watch` 报告 `pending_pools`，`review` 只读本站最近一次同步结果。`new` 为新池，`reopened` 为恢复池，`deleted` 为托管 Key 已删除。首次默认安装也先列出待确认池。明确手选的 `enabled` 名单代表首次接入决定；仅当尚无成功同步记录时，站主明确执行 `follow-all` 表示同意首批全部未排除池，不代表同意后续新增池。不要代站主做这个决定。

```sh
python3 scripts/sync.py review --target /opt/cuai-relay
python3 scripts/sync.py join --target /opt/cuai-relay --pool-id 'svc_替换为实际公开ID'
# 或跳过：从手选名单移除，自动发现模式则加入 excluded
python3 scripts/sync.py skip --target /opt/cuai-relay --pool-id 'svc_替换为实际公开ID'
```

`join` 核对用户可见目录和公开 ID。`inactive` 和 `expired` 在 CUAI 用户端处理。`deleted` 不自动恢复；站主用本人短期会话（私有文件权限 0600，也可省略文件并在终端输入）只续接该池，不换整站授权：

```sh
python3 scripts/sync.py renew --target /opt/cuai-relay --pool-id svc_实际公开ID --session-file /private/cuai-session.json
```

日常安装令牌不能单独补发。重复确认不会创建第二把 Key，旧账单仍可查询。旧主站若不支持此接口，保留原授权。

`protocol_changed` 表示同一公开 ID 换了协议。旧连接暂停，其他池继续同步。站主先核对本站分组、公开身份、客户 Key、历史、倍率和模型定价，再运行预览。站主确认目标后才执行第二条。`adopt` 也可用于待接入的新池。目标须有同协议、匹配的模型价卡且无其他托管映射。只增加专属连接，保留目标组及其他账号。若仍提示 `deleted`，再执行单池 `renew`。

```sh
python3 scripts/sync.py adopt --target /opt/cuai-relay --pool-id svc_实际公开ID --local-group-id 具体数字
python3 scripts/sync.py adopt --target /opt/cuai-relay --pool-id svc_实际公开ID --local-group-id 具体数字 --confirm
```

[同一把 GPT Key 聊天和生图](gpt-images.md)：生图走 `/v1/images/generations`。`once` 和 `review` 的 `gpt_images` 是上次成功同步时的分组配置，不能据此判断 Responses 托管工具可用。图片独立倍率仅初始化符合条件的新组，不从主站复制销售倍率。

### 新上线或删除号池没有出现在本站

在部署主机执行 `sync.py once --target /opt/cuai-relay`，按真实输出定位：

- `selection_mode: "enabled"`：只处理固定名单。需要发现未来新池时，执行 `follow-new`（保留当前未选池的排除状态）或 `follow-all`（纳入当前全部公开授权池），两者都会保留已有 `price_modes`。
- `changes.new_pools` 已列出新池，且在 `waiting_for_local_activation` 中：已同步，需要本站定价并手动启用；不是同步失败。
- `waiting_for_local_pricing` 列出缺少本站售价的模型：完整公开能力快照仍会同步，模型路由等本站定价后开放，不改写本站手工价或倍率。
- `changes.removed_pools` 或 `stopped_pools`：上游删除、停用或撤回后，本站对应托管池和连接停止使用，分组模型路由、账号模型列表及公开目录清空。保留历史组记录与价卡，不物理删除账单。重复同步没有新变化时，这些数组为空。
- 手动 `once` 成功但之后不再更新：检查同步服务日志及最近 `last_success`。仅运行一次不会持续同步。

后台执行部署目录 `.cuai-sync-runtime/scripts` 中的独立副本，不直接执行你电脑上的 Skill。更新部署主机上的 Skill 后，运行：

```sh
python3 <skill-dir>/scripts/sync.py once --target /opt/cuai-relay
python3 <skill-dir>/scripts/sync.py install-service --target /opt/cuai-relay
```

`install-service` 会先核对现有服务归属，再从当前执行的 Skill 目录复制脚本并重启同步器；返回 `active: true` 和三个运行脚本的 SHA-256。必须使用新版 Skill 目录运行，不能从旧 `.cuai-sync-runtime/scripts` 运行并据此声称完成升级；命令不拉取 GitHub。只重启同步器，不重启模型转发容器。发现手工修改的服务或附加配置时，在覆盖脚本前报错，保留该配置供核对。

CUAI 关闭或撤回权限的池会在成功取得完整快照后停用；移除的模型会从本站托管目录和路由删除。网络故障或不完整快照会报错，保留上一份有效配置，不会被当成“全部关池”。明确排除或从旧手选列表移除的池可在 CUAI 暂时不可达时先停用。

撤销安装授权会中止后续读取与建 Key；已签发模型 Key 可在 CUAI 单独管理或撤销。同步凭据过期或被撤销时，由站主重新登录授权。

已有授权文件失效时，反复执行 `setup` 不会自动换掉该文件。本人重新登录后，用新的私有会话完成授权，再验证及恢复同步：

```sh
python3 <skill-dir>/scripts/sync.py authorize --target /opt/cuai-relay \
  --session-file /private/cuai-session.json
python3 <skill-dir>/scripts/sync.py once --target /opt/cuai-relay
python3 <skill-dir>/scripts/sync.py install-service --target /opt/cuai-relay
```

手工安装站点在 `authorize` 时继续传入原来的 `--installation-name`。无需删除原号池、价卡、数据库或历史映射。

## 公开价格同步与自主定价

每池对应的本站托管账号并发上限由同步器统一设为 `9999`，包括从旧版 `1` 升级的已有账号。只更新经过账号归属和号池绑定核对的托管连接，不修改其他本地账号、用户并发、密钥限额或手动启停。此数值是配置上限，实际可用并发仍受 CUAI 授权、上游限流和部署容量约束。

在 `cuai-relay-pools.json` 顶层可设置 `"openai_passthrough_default": false`，仅影响新建 OpenAI 连接，省略默认 true。旧账号缺失的透传字段保持未设置，已填值保留。Anthropic 沿用原策略。Gemini 原生导入使用目录基础 ID，如 `gemini-4-argon`；若同时有 `-low`、`-medium`、`-high` 变体，只导入基础型号，推理档位读取基础型号的独立声明。CC Switch 选择 Gemini 原生，已导入的 Antigravity 配置需重新选基础型号。公开能力按下表同步，保留本站手动覆盖；同步不改变云端工具费用上限，也不强制改换目录声明的协议。轮换 Key 时保留账号现有非敏感连接配置，只替换 CUAI 入口与本次签发的 Key。

### 参数覆盖与运行版兼容

模型能力使用 `GET /api/v2/relay/catalog?include_model_capabilities=true&catalog_view=customer`。不带参数的目录形态不变。`revision` 继续绑定参考价和分组设置，另用 `capabilities_revision` 标识能力内容。尚未收到用户端目录的站点可继续使用旧版，结果标为 `legacy`，保留未声明的能力。首次成功导入 `customer` 后若又收到旧版，停止该轮，保留上次有效目录。正常撤池、失权仍按完整的用户端目录处理。

| CUAI 公开参数 | 本站保存与使用 |
|---|---|
| 公开模型名、协议、可用范围 | 更新托管目录和路由；已下架模型不再路由 |
| 推理能力、档位和默认档位 | 写入 `extra.upstream_model_metadata`；2.3.0-cny1 消费已声明的档位并保留 `persistent` |
| 输入模态、上下文和最大上下文 | 写入能力快照；2.3.0-cny1 的 Codex 目录采用文本/图片模态与上下文 |
| 最大输出 Token | 写入能力快照；2.3.0-cny1 输出到 Codex 目录，并取相关账号的已知上限交集 |
| `ultra` | 写入独立 `cuai_relay_client_workflows`，表示客户端工作流；不是 API `reasoning.effort`，2.3.0-cny1 不把该独立标记作为 API 档位 |
| 长上下文计价、生图开关、按张计费、峰时开关/起止/倍率、订阅类型 | 更新分组对应的 8 类公开设置，保留本站倍率、启停及后续手动覆盖 |
| 峰时区 | 校验并报告 `unsupported_public_settings`；本站仍采用全局时区 |
| 公开输入/输出、缓存读取/写入/1 小时写入、阶梯/时段和固定图片价 | 仅跟随模式写入价卡；手工价保留。当前 schema 无独立 12 小时缓存价字段 |
| Fast、Flex 以外的服务档位/推理档位独立加价、分组推理上限/映射、云端工具费用上限 | 当前公开 schema 未导出，下游不自动复刻；CUAI 主站仍执行自身配置 |
| 并发 | 托管账号统一 9999，不复制主站资源限制 |

能力只能来自主站公开白名单，包含未知字段的响应会拒绝。供应商地址、供应商密钥、内部账号编号、采购倍率、计价表达式与私有模型别名不下发。本站连接中保存的地址与 Key 是 CUAI 公网入口及 CUAI 为本安装签发的模型 Key。

已知能力字段缺失时保留本站旧值；主站声明的新值只覆盖同步器此前管理且未被本站修改的字段。输出上限是模型能力声明，不能替代请求实际用量或作为额外配额预扣。

CUAI v2 目录提供获授权的公开标识、名称、协议、模型可用性和版本。独立的参考价接口提供同一账号与目录版本下的原生账户报价，展示倍率不重复乘算。安装令牌只能获取该账号获授权的号池。采购系数、内部销售系数、供应商连接和计价表达式由 CUAI 主站持有。

**多组共用**：在本站 Sub2API「账号管理 → 编辑 → 分组」中保留原绑定，再多选同协议自建组，无需复制 Key。自建组由站主维护单价、模型白名单、启停和公开信息。配套 Compose 站点给无任何目录配置的新组补齐隐藏身份，不自动公开，已存在的公开 ID 保留。原托管组没有售价时，已在自建组定价的模型仍可使用。上游撤回或删除 Key 时停用该托管连接，不停自建组或其他账号。

**手填价卡**：在 `price_modes` 中将该池设为 `manual`，执行 `once`，再用原生分组定价填写每百万 Token 的输入、输出和缓存单价，例如 `0.123` 和 `3.456` 元。要按手填原价销售时将本站组倍率设为 `1`，并核对个人倍率和时段设置。保留三位小数及已有更高精度，不对每 Token 的底层小数截断。自建组始终由站主定价。

Claude 点号和连字符别名同价只写一张卡，异价列入 `unmapped_reference_models`。一小时写入价缺失或为 null 时父卡和区间各保留原值，明确 0 才写零。

站主可以按池配置定价模式。

```json
{
  "mode": "all_authorized",
  "excluded": [],
  "price_modes": {
    "svc_a1b2c3d4e5f6a1b2c3d4e5f6": "follow_cuai_reference"
  }
}
```

- `follow_cuai_reference` 将公开价写入本站原生价卡，后续跟随公开价变化。本站销售倍率由站主在原生后台设置，同步保留该倍率、手动停用和未参与同步的本地模型。
- `manual` 保留本站手工价，由站主维护。新建池默认采用此模式；已有托管池未指定模式时沿用原模式。CUAI 的参考价仍会持续读取并报告变化，但不会替代本站售价。已保存的选择在取消和重新接入后仍然有效。

跟随价使用主站已算好的原生人民币价。`display_multiplier` 只用于展示。例如公开输入价为每百万 Token 20 元人民币，站主销售倍率为 1.5，本站按该价卡计算的输入费用为每百万 Token 30 元人民币。下游在 CUAI 的实际消费作为采购成本，站主自行设置售价和倍率，并在本站模型广场展示。

同步只覆盖已公开的价格维度。`unpublished_price_dimensions` 列出未公开的缓存、图片 Token 等维度，本站已有的明确单价会保留，新卡的其他维度继续使用本站原生计价行为。`unmapped_reference_models` 列出无法映射计费条件或同池仅大小写不同却有不同参考价的模型。跟随模式跳过这些模型，完整参考价可以用 `catalog` 查看。本站为同池仅大小写不同的模型名保存一条本地定价和路由配置。站主可以配置手工价并将该池切换为 `manual`。

价卡、托管号池状态和模型范围使用本站原生管理员条件更新接口。管理员同期修改会使本轮写入返回冲突，下次同步读取新状态后继续。新建池持续停用，直到站主确认价卡和销售倍率并手动启用。已因失去可售模型而停用的池，如果站主此后有修改或新的有效参考价不同，会继续等待手动启用。

`sync.py usage --target /opt/cuai-relay --pool-id svc_...` 读取本安装已获发 Key 的逐笔实际消费，可选 `--request-id` 和 `--page`。账单记录包含 CUAI 请求 ID、时间和 `actual_cost`，金额为 CNY，作为本站采购成本用于经营核算。

支持缓存计量的 CUAI 主站接受 `--include-token-counts`。逐笔记录增加 `cache_read_tokens` 和 `cache_creation_tokens`，代表 CUAI 账本的缓存读取和写入 Token 数。主站通过 `includes_cache_token_counts: true` 确认可提供这两个字段。旧版主站没有此确认时，命令明确报错。

## 本站管理员 MFA 与后台会话

首次需要二次验证时，由本人在交互终端执行。

```sh
python3 <skill-dir>/scripts/sync.py local-login --target /opt/cuai-relay
```

脚本使用原生 `/api/v1/auth/login` 与 `/api/v1/auth/login/2fa`，验证码通过不回显输入读取。非交互环境可由本人将原生登录返回的 `access_token` 和 `refresh_token` 保存到 `0600` 私有 JSON 文件，再执行。

```sh
python3 <skill-dir>/scripts/sync.py local-login --target /opt/cuai-relay \
  --local-session-file /private/local-admin-session.json
```

脚本通过本站原生个人资料接口核对导入会话及刷新后会话的管理员身份。新 Token 对会先以 `0600` 原子写入 `.cuai-local-session.pending.json`，身份核对成功后转入 `.cuai-local-session.json` 并清理待核对文件。后台只使用已核对的主会话。主会话绑定本站地址与管理员邮箱，后续同步自动刷新。刷新凭据失效时，由本人重新登录。接口暂时故障会保留错误状态，下一轮重新尝试。

## 主站接口

| 接口 | 请求与返回 |
|---|---|
| `/api/v1/relay/authorizations` 或 `/api/user/relay/authorizations` | 本人登录签发、查询或撤销安装授权。新令牌仅签发时返回，部署主机私有保存。 |
| `GET /api/v2/relay/catalog` | 返回版本、账号归属和公开号池元数据；`include_model_capabilities=true` 追加公开能力及独立能力版本。 |
| `GET /api/v2/relay/group-settings` | 返回与目录版本绑定的公开号池设置，不包含内部连接或供应商字段。 |
| `GET /api/v2/relay/reference-prices` | 返回与目录版本一致的公开参考价及计费单位。 |
| `POST /api/v2/relay/keys/reconcile` | 请求 `{"group_ids":["svc_..."]}`，按本安装和所选公开 ID 创建或复用 Key。 |
| `GET /api/v2/relay/usage?group_id=svc_...` | 返回本安装该 Key 的实扣，可用 `request_id` 筛选。支持的主站接受 `include_token_counts=true` 返回缓存读取和写入 Token 数。 |

目录、参考价、Key 和实扣接口使用 `Authorization: Bearer <安装令牌>`。普通模型 Key 只用于对应的 CUAI 模型调用能力。本站管理使用本站管理员原生会话，`GET/PATCH /api/v1/admin/relay/group-pricing` 复用原生价卡事务。


## 原生人民币账本兼容

v1.5 及以上版本仅支持原生人民币运行版。同步写入前必须由本站已登录的 `/api/v2/relay/status` 明确返回 `cuai_only: true`、`ledger_currency: "CNY"` 和 `ledger_epoch: "cny-v1"`。旧 2.2.0 仅返回 `cuai_only`，不能作为迁移完成证据；同步器会在创建连接、修改价卡和调组之前停止。页面显示人民币或汇率设为 1 不能替代真实账本迁移。

公开报价和实扣查询显式请求 `currency=CNY`，响应中的币种也必须是 CNY。同步器不猜测汇率、不把 USD 改标签成 CNY，也不转换下游已有余额。站主自行按[人民币升级步骤](cny-upgrade.md)备份、停写、迁移账本并升级运行版，完成后恢复同步。本站手工价、销售倍率、手动启停、模型映射和账单须保留其真实含义。

`setup` 为新站下载固定 SHA-256 的 2.3.0-cny1 运行包；已有目录复用安装记录，不自动替换旧程序，也不会替站主迁移账本。

## v1.5.5 服务档位与缺池排查

仅 `GET /api/v2/relay/reference-prices?currency=CNY` 发送 `X-CUAI-Relay-Price-Features: service-tiers-v1`。Token 参考价可带 `service_tiers`，只允许有限正数 `fast_multiplier`、`flex_multiplier`。标准单价已包含 CUAI 账号适用的静态倍率，附加档位写入原生倍率字段，不能再乘到标准单价。未返回该对象时不更改本地档位；对象移除某个字段时，只清理仍等于上次同步公开值的档位。旧客户端收不到新字段，标准价保留。没有可核验的价卡时不补零价。

主站对旧同步器继续返回标准档人民币参考价，避免仅因存在 Fast 或 Flex 就把在售模型误判为无报价。旧同步器的附加档位沿用本站配置。v1.5.5 在跟随价模式下同步原生 Fast、Flex 倍率，标准价不重复乘 CUAI 倍率。手工定价、本站销售倍率和手工停用状态保留。

已有人民币站点更新 Skill 后，在站点主机的新版 Skill 目录执行（替换为实际部署目录）：

```bash
python3 scripts/sync.py once --target /opt/cuai-relay
python3 scripts/sync.py review --target /opt/cuai-relay
python3 scripts/sync.py install-service --target /opt/cuai-relay
```

`once` 成功再用 root 运行 `install-service` 更新常驻同步器。`review` 读取最近成功同步结果：`pending_pools` 等待接入确认，`waiting_for_local_activation` 等待本站启用，`waiting_for_local_pricing` 等待本站定价，`unpriced_reference_models` 表示跟随价池缺少主站参考价，`unmapped_reference_models` 表示报价不能映射。恢复池、新池和已删 Key 仍由站主决定。无需重装运行包。
