---
name: cuai-relay-deploy
description: 部署或接入 CUAI 下游中转站，通过站主账号自动建 API Key，持续同步授权号池、模型和参考价，保留下游自主定价与启停。用于新站部署、自动同步、配置同一把 GPT Key 聊天和生图、排查 Codex 生图接入。
license: MIT
---

# CUAI 下游中转站

本站的模型连接使用 CUAI 公网入口 `https://cuai.de5.net` 和 CUAI 签发的模型 Key。部署或接入使用已审查的 CUAI 专用运行版。供应商账号、URL、Key 和计价配置由 CUAI 主站持有。

自动同步从站主的 CUAI 用户授权开始：持续读取该用户可见的公开号池，确认接入后自动创建或复用用户 Key，再同步本站分组、连接、模型与公开参数。CUAI 新增、修改或撤下池和模型后，常驻同步器负责收敛；不要求站主逐池复制 Key 或找 CUAI 管理员接线。新增池的本地售价与启用仍由站主决定。

同步范围必须同时满足：CUAI 已对外发布运营、当前启用、对该账号可见且允许使用。只读取主站 v2 发布目录；不得用主站管理员号池列表、内部连接或模型 Key 的模型清单补齐未发布池。`all_authorized` 指上述范围内的全部号池，不是主站全部内部号池。

公开目录保持兼容；分组设置从 `/api/v2/relay/group-settings` 读取并按白名单同步：`long_context_pricing_enabled`、`allow_image_generation`、`image_count_billing`、`peak_enabled`、`peak_start`、`peak_end`、`peak_multiplier`、`subscription_type`。它们写入下游分组 PUT；`rate_multiplier`、`status` 和内部字段永不覆盖。`peak_timezone` 校验后报告为当前下游不支持，沿用下游全局时区。旧主站没有该接口时继续同步号池和价格。公开设置被移除时仅清理同步器此前写入的值。

## 同一把 GPT Key 聊天和生图

接入、升级或处理“Codex 说没有生图工具”时，按[原生分组与 Codex 验收指南](references/gpt-images.md)检查 `once` 和 `review` 的 `gpt_images`。对已明确开放图片且按张计费的 OpenAI 协议 GPT Image 池，v1.5.7 新建托管组采用原生图片独立倍率 1。已有组、自建组和站主的独立倍率由站主维护，不替站主改价。不得另发视觉 Key、自动接入别的池、复制供应商资料或强开透传。

先确认客户同一把本站 Key 的 Images 调用，再区分 Codex 原生 Responses 工具和客户端 MCP。若要用独立图片线路，让客户在自己的 Codex 端选配指南中的工具。不能把模型上架、看到工具、HTTP 200 或纯文字当作出图；记录实际入口、有效图片、张数及两侧账单，未实测的明确标出。

## 号池变更提示

每次接入、升级或排查同步后，读 `pending_pools` 和 `changes`，把待确认的公开名称、模型、原因及“接入 / 跳过”选项告诉站主。新池、恢复池和已删除 Key 必须先由站主决定。运行 `scripts/sync.py review --target 安装目录` 查看待办及最近一次非空变更。只对站主选定的公开 ID 执行 `join` 或 `skip`，命令均需 `--target 安装目录 --pool-id 公开ID`。`deleted` 由站主本人用 `renew` 单池续接，不换整站授权；`protocol_changed` 须先用 `adopt --local-group-id 数字` 预览，站主明确确认目标后才能加 `--confirm`；见[号池待确认](references/sync-api.md#号池待确认)。

已接入池改名、增减模型、推理能力和公开参数自动跟随并提示。撤权或下架立即停用。后台轮询将提示写入服务日志。对已同步但缺价或未启用的池，明确告诉站主还要在本站设置售价或启用。不要展示供应商连接、令牌或本地密钥。

## 接入流程

1. 新站先读 [部署说明](references/deployment.md)，在部署主机运行 `scripts/deploy.py setup --target /absolute/path/cuai-relay --admin-email owner@example.com`。脚本下载并校验绑定的正式运行包后启动本站，可重复运行以继续接入。已有站点可用 `scripts/sync.py preflight --target /absolute/path/cuai-relay` 做匿名探测，只有地址时用 `--local-url`。主站接口异常时按 [主站配置](references/cuai-main.md) 排查。
2. 站主确认本站管理员协议，在 CUAI 网页注册或登录并本人完成验证。`setup` 使用本人短期会话完成账号授权，内部保存和复用同步凭据，不要求站主获取或填写授权编号。已有站点按 [授权与同步](references/sync-api.md) 接入。首次接入默认 `all_authorized`，每轮自动发现该账号当前有权使用的公开号池，经站主确认后创建或复用 CUAI API Key。已有 `enabled` 手选配置保留原范围；站主需要自动发现时才切换。
3. 同步为站点配置 CUAI 连接，维护号池名称、模型目录并记录参考价变化。主站关闭或撤回权限时停用对应托管池；移除模型时从下游托管目录和路由移除。新池默认 `manual`，等待站主定价并手动启用。站主可按池选择 `follow_cuai_reference`；只有该模式才将参考价写入本站售价。跟随价已经包含 CUAI 展示倍率，本站销售倍率另行应用；同步保留本站倍率和手动停用。用 `usage` 查询 CUAI 逐笔实扣。
4. `setup` 默认安装以 10 秒间隔持续检查的 systemd 服务，需在部署主机以 root 运行。已有监督程序使用 `--no-auto-sync` 并持续运行 `watch`。本站管理员启用 MFA 时，由本人在交互终端运行 `scripts/sync.py local-login --target /absolute/path/cuai-relay` 并输入验证码。非交互环境可用 `--local-session-file` 导入本人提供的 `0600` 原生会话文件。后台复用原生 refresh token，轮换后原子保存。独立接入或更新脚本后运行 `install-service` 安装或更新同步服务。每轮完成后等待 10 秒再检查，传播时间还包含接口与本站写回耗时，不是主站推送。

每个 CUAI 号池对应的本站托管账号并发上限统一为 `9999`；新建时写入，已有托管账号在下次同步时校正并核对保存结果。下游在 CUAI 的实际消费作为采购成本，站主自行设置售价和倍率，并在本站模型广场展示。

新建 OpenAI 连接可配置 `openai_passthrough_default`；旧账号未设透传就保持未设，明确关闭也保留。Gemini 使用目录基础型号，推理档位单独设置，不向原生接口拼接 Antigravity 后缀。更新模型 Key 或入口地址时保留已有模型映射、协议和请求头设置；不把旧密钥或脱敏占位值写回。透传配置不代表模型能力或回答质量已经验收。

同步器通过 `catalog?include_model_capabilities=true&catalog_view=customer` 读取主站公开的推理档位、默认档位、输入模态、上下文与输出 Token 上限，写入本站托管账号的能力快照。主站未声明的字段不清空旧值，本站管理员后来手动改过的值保留。`ultra` 单独记录为客户端工作流，不作为 API 推理档位。配套运行包 2.3.0-cny1 消费推理、默认档位、图片输入、上下文与最大输出上限，保留 `persistent`。旧 2.2.0 的运行包限制需要换包才能修复，详见[参数覆盖与运行版兼容](references/sync-api.md#参数覆盖与运行版兼容)。

## 新增或删除号池没有同步

核对 `catalog` 或 `once` 输出的 `catalog_view`。`customer` 表示主站使用用户端公开协议、公开 ID、名称和可见性规则，并校验站主的绑定权限和模型准入。`legacy` 表示主站还没有确认使用这套规则，可能缺少组合分组或模型能力。已成功同步 `customer` 后若只收到旧目录，暂停该轮，避免误撤池。不要拿匿名广场或供应商资料代替授权目录。

同一公开 ID 改名或撤下后重新开放时，按 ID 核对托管分组。v1.5.2 起，配套 Compose 站点会更新仍沿用旧名的公开名称，保留站主自定义公开别名。同步器自行写入新参数不会阻止原可售池恢复。旧版若已丢失自动停用标记，无法区分站主手动停用，需由站主核对 `waiting_for_local_activation`、售价和模型后启用原池，无需重建 Key。

v1.5.6 支持在原生账号管理中保留原组并多选站主自建组，同一托管连接无需复制 Key。手填单价先设 `manual`，用原生分组模型定价，保留三位小数，不对每 Token 金额截断。跟随参考价时自动接收原生 Fast、Flex，手工价和本站销售倍率不变。缺池先看 `review` 的待确认、待启用、待定价和缺报价明细，再按站主决定操作。升级后要更新主机上的常驻同步器。

先在部署主机运行新版 `scripts/sync.py once --target /absolute/path/cuai-relay`，查看 `selection_mode`、`changes` 和 `waiting_for_local_activation`。`all_authorized` 每轮发现未来新池；`enabled` 只同步原手选名单。站主要求持续跟随 CUAI 新增及减少的全部授权池时，运行 `scripts/sync.py follow-all --target /absolute/path/cuai-relay`，它保留已有排除项和定价模式，切换为自动发现并立即同步。已有 `enabled` 站点若要从下一轮开始发现未来新池、但暂时保持当前未选池不接入，运行 `scripts/sync.py follow-new --target /absolute/path/cuai-relay`；它先校验完整公开目录和公开参考价，再将当前未选池写入 `excluded`，之后自动发现未来新增池。之后运行 `install-service` 更新常驻同步器。

用户已要求全部公开号池自动跟随时，接入或升级同轮完成 `follow-all` 和 `install-service`，核对 `selection_mode: all_authorized`、服务 `active: true` 和运行脚本摘要；不能只做一次同步或留下逐池手工建 Key 的步骤。保留明确的排除项与本站价卡、倍率、手动启停。模型能力参数独立同步；缺少本站售价的模型在 `waiting_for_local_pricing` 中报告，尚不开放路由。

新池已经发现但等待定价启用，与没有同步不同。成功完整快照中消失、撤权或失去可用 Key 的池会停用其托管连接，并清空分组路由、账号模型列表和公开目录，保留历史账单和本站价卡。移除部分模型时只收缩对应目录与路由。主站故障或快照不完整不视为撤池。

安装 Skill 不会替换其他主机正在运行的同步器。更新部署主机上的 Skill 后运行 `install-service`，确认返回 `active: true` 和运行脚本摘要；不能只更新本机 Skill 就宣称所有下游已升级。授权失效、固定名单和服务日志排查见 [授权与同步](references/sync-api.md)，旧站切换自动发现见 [迁移说明](references/onboarding.md)。

## 验收

核实后续新增池自动建 Key 和下游连接、排除池不接入、关池与删模型收敛、新池等待定价和启用、手工价及倍率保持、跟随价按模式更新。查看同步结果中的变更及待启用列表，检查 `unpublished_price_dimensions` 和 `unmapped_reference_models`。主站不可达或快照不完整时应明确报错，不得当成全量关池。号池启用后，用本站测试客户创建 API Key，确认能够选池调用。既有站点迁移见 [迁移说明](references/onboarding.md)。真实调用使用获授权的测试账号和额度。对凭据只报告私有文件位置。


## 原生人民币账本兼容

v1.5 及以上版本仅支持原生人民币运行版。同步写入前必须由本站已登录的 `/api/v2/relay/status` 明确返回 `cuai_only: true`、`ledger_currency: "CNY"` 和 `ledger_epoch: "cny-v1"`。旧 2.2.0 仅返回 `cuai_only`，不能作为迁移完成证据；同步器会在创建连接、修改价卡和调组之前停止。页面显示人民币或汇率设为 1 不能替代真实账本迁移。

公开报价和实扣查询显式请求 `currency=CNY`，响应中的币种也必须是 CNY。同步器不猜测汇率、不把 USD 改标签成 CNY，也不转换下游已有余额。本站站主按[人民币升级步骤](references/cny-upgrade.md)备份、停写、迁移账本并升级到 2.3.0-cny1，再恢复同步。本站手工价、销售倍率、手动启停、模型映射和账单须保留其真实含义。维护方发布 GitHub Skill 和运行包不等于已升级站主服务器。

新站通过 `setup` 安装固定摘要的 2.3.0-cny1；旧站按人民币升级步骤迁移后换包。不得把发布 Skill 当成已升级远程服务。
