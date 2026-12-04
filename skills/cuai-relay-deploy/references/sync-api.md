# 号池选择与实扣查询

CUAI 主站提供 v2 同步接口。本站使用含参考价与托管路由接口的 CUAI 专用运行包 2.2.0。先在部署主机匿名探测两端，再以本站管理员身份验证本站运行版。

```sh
python3 <skill-dir>/scripts/sync.py preflight --target /opt/cuai-relay
```

## 本人授权并选号池

1. 本站管理员通过 `/native/admin/dashboard` 确认本站管理员协议。下游本人完成 CUAI 登录和验证码或 MFA。用本人正常登录取得的短期访问令牌，私下在终端输入或由本人放入部署主机权限为 `0600` 的私有文件。原生会话用 `{"access_token":"本人短期会话"}`，浏览器会话增加 `"kind":"browser"`。手工安装的站点指定稳定的 `--installation-name`。
2. 运行 `sync.py authorize --target /opt/cuai-relay` 换取本站安装令牌。可指定 `--session-file`，终端输入原生令牌时使用 `--session-kind native`。之后的同步使用安装令牌，CUAI 侧不用给下游主站管理员资格。
3. 运行 `sync.py catalog --target /opt/cuai-relay`。由站主把要接的公开号池写进安装目录的 `cuai-relay-pools.json`。每个 ID 为目录给出的 `svc_` 加 24 位十六进制字符。空列表表示全部不接入。示例中的 ID 仅用于说明格式。

```json
{"enabled":["svc_a1b2c3d4e5f6a1b2c3d4e5f6"]}
```

4. 运行 `sync.py once --target /opt/cuai-relay`。Skill 只请求选中并仍有权限的号池 Key。由 Skill 部署的站点会在本项目的 Compose 数据库中补齐新池的公开标识、名称和模型目录。新建池默认跟随 CUAI 公开参考价，站主在本站后台设置销售倍率并手动启用。修改选择文件后可立即运行 `once`，已取消的托管连接会停用。本地分组、已有手工价及已配置的公开字段会保留。`connect` 可合并首次授权和同步。

手工部署的站点通过自己的后台管理目录。先为新增号池和缺少公开身份的既有组保存公开资料，然后重跑 `once`。测试客户应能在本站选中已启用的公开号池并创建 API Key。

`install-service` 默认间隔 60 秒，使用已有系统任务时可直接运行 `watch`。撤销安装授权会中止后续读取与建 Key，已签发的模型 Key 可在 CUAI 单独撤销。取消本站选中会先停用本站托管号池和连接，CUAI 暂时无法访问时也能执行。主站已签发的 Key 可在 CUAI 单独管理。

## 公开价格同步与自主定价

CUAI v2 目录提供获授权的公开标识、名称、协议、模型可用性和版本。独立的参考价接口提供同一账号与目录版本下的公开单价，已包含 CUAI 展示倍率。安装令牌只能获取该账号获授权的号池。采购系数、内部销售系数、供应商连接和计价表达式由 CUAI 主站持有。

站主可以按池配置定价模式。

```json
{
  "enabled": ["svc_a1b2c3d4e5f6a1b2c3d4e5f6"],
  "price_modes": {
    "svc_a1b2c3d4e5f6a1b2c3d4e5f6": "follow_cuai_reference"
  }
}
```

- `follow_cuai_reference` 将公开价写入本站原生价卡，后续跟随公开价变化。本站销售倍率由站主在原生后台设置，同步保留该倍率、手动停用和未参与同步的本地模型。
- `manual` 保留本站手工价，由站主维护。已有托管池未指定模式时沿用该模式，新建池未指定时采用跟随模式。已保存的选择在取消和重新接入后仍然有效。

跟随价为 CUAI 的公开参考单价 `B×D`。例如公开输入价为每百万 Token 20 美元，站主销售倍率为 1.5，本站按该价卡计算的输入费用为每百万 Token 30 美元。CUAI 自己对该账号的实际扣费通过 `usage` 单独查询。

同步只覆盖已公开的价格维度。`unpublished_price_dimensions` 列出未公开的缓存、图片 Token 等维度，本站已有的明确单价会保留，新卡的其他维度继续使用本站原生计价行为。它们的来源由站主核对。`unmapped_reference_models` 列出无法从公开标签恢复计费选择条件的模型，完整参考数字仍可通过 `catalog` 查看；跟随模式不会将这些模型自动纳入可售范围。站主可以配置手工价并将该池切换为 `manual`。

价卡、托管号池状态和模型范围使用本站原生管理员条件更新接口。管理员同期修改会使本轮写入返回冲突，下次同步读取新状态后继续。新建池持续停用，直到站主确认价卡和销售倍率并手动启用。已因失去可售模型而停用的池，如果站主此后有修改或新的有效参考价不同，会继续等待手动启用。

`sync.py usage --target /opt/cuai-relay --pool-id svc_...` 读取本安装已获发 Key 的逐笔实际消费，可选 `--request-id` 和 `--page`。账单记录包含 CUAI 请求 ID、时间和 `actual_cost`，金额为 USD。可用这些实扣做下游经营核算。实际成本会随用量变化，历史消费总额不能直接替代本站面向客户的单位售价。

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
| `GET /api/v2/relay/catalog` | 返回版本、账号归属和公开号池元数据。 |
| `GET /api/v2/relay/reference-prices` | 返回与目录版本一致的公开参考价及计费单位。 |
| `POST /api/v2/relay/keys/reconcile` | 请求 `{"group_ids":["svc_..."]}`，按本安装和所选公开 ID 创建或复用 Key。 |
| `GET /api/v2/relay/usage?group_id=svc_...` | 只返回本安装该 Key 的实扣，可额外用 `request_id` 筛选。 |

目录、参考价、Key 和实扣接口使用 `Authorization: Bearer <安装令牌>`。普通模型 Key 只用于对应的 CUAI 模型调用能力。本站管理使用本站管理员原生会话，`GET/PATCH /api/v1/admin/relay/group-pricing` 复用原生价卡事务。
