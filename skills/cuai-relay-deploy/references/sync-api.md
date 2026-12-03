# CUAI Relay Sync API v1

CUAI 主站和本站均须运行兼容的 backend192 同步 API。先执行 `sync.py preflight --target <dir>`，只有本站地址时用 `sync.py preflight --local-url <url>`。主站目录和本站授权路由的匿名探测均应返回 `401`。登录后以 `connect` 或 `once` 的结果验收。主站待配置时见 [CUAI 主站配置](cuai-main.md)。

## 首次注册与授权

下游本人在 CUAI 注册或登录。本人完成邮箱、图形验证码及已启用的 MFA。首次使用本人通过正常登录流程获取的短期访问令牌，可在具有交互终端的 `connect` 私下输入，也可由本人直接在目标主机提供权限为 `0600` 的私有文件：

```json
{"access_token":"本人短期会话"}
```

原生 JWT 使用 `/api/v1/relay/authorizations`。CUAI 浏览器会话使用 `/api/user/relay/authorizations`，会话文件增加 `"kind":"browser"`，并向 CUAI 发送本站点要求的 Origin。会话只发往 CUAI 公开网关。

交互输入默认使用浏览器会话，原生 JWT 输入增加 `--session-kind native`。`connect` 发现已有授权文件时直接复用。续期时通过账号会话撤销旧授权，再用同一站点名称运行 `authorize` 换取新凭据。当前首次接入使用正常登录后取得的短期会话。

`POST .../authorizations` 接收：

```json
{"name":"本站安装名称","manage_keys":true,"expires_in_days":365}
```

返回一次性可见的 `data.token` 和到期时间。服务端保存 SHA-256，目标站点的 `.cuai-sync-authorization.json` 权限为 `0600`。`manage_keys:true` 授权为本安装创建或复用号池模型 Key。

`GET .../authorizations` 列出本人的安装授权，`DELETE .../authorizations/{id}` 撤销。撤销立即阻止该授权继续读取目录、价卡和管理 Key；已经产生的模型 Key 仍可在 CUAI Key 页面单独管理。

## 长期同步接口

下列请求使用 `Authorization: Bearer cuai_sync_...`，不接受普通模型 Key 或匿名会话：

| 方法与路径 | 数据与作用 |
|---|---|
| `GET /api/v1/relay/catalog` | 本人获授权、可见号池，模型及 USD 单位价、缓存价、阶梯、服务档位和时间规则 |
| `POST /api/v1/relay/keys/reconcile` | 仅在 `manage_keys:true` 时创建/复用本安装的号池 Key，不扩大账号权限 |
| `GET /api/v1/relay/usage?key_id=...&request_id=...` | 仅本安装生成的本人 Key 的逐笔 `request_id`、用量、`actual_cost` |

目录响应包括 `schema_version:1`、`complete:true`、`revision`、`user_id`、`currency:"USD"`、`generated_at`、`effective_at` 和 `groups`。

号池来自本账号可绑定且在 CUAI 目录配置了可见范围的服务组。目录 `groups[].id` 和 Key 响应 `keys[].group_id` 使用相同的公开号池 ID，兼容两个字段都使用旧版数字 ID 的后端。快照保留可选的 `pool_type` 和 `pool_types`。目录仅发布有价卡且可供该账号调用的模型。自动建 Key 支持 OpenAI、Anthropic 和 Gemini 协议。收到 `deleted` 状态时，脚本停用该 Key 对应的号池，其余有效号池继续同步。

`pricing` 是 CUAI 对该下游账号的应付单位价，已经包含该账号常设费率。每 Token 单位为 USD/Token，固定价格为 USD/对应计费单位。技能按明确字段构造下游价卡，保留适用的服务档位、推理强度、时间段和缓存规则。旧版主站目录可能带原始对客结算表达式 `settlement_rules`，该字段不会写入本站价卡。

`effective_at` 是这次确认当前价卡的时刻，`source_updated_at` 是源分组更新时间。历史逐笔结算以 `actual_cost` 为准。

## 本站写入与售价

脚本用本站管理员身份调用本站原生管理 API，并通过新增 `PUT /api/v1/relay/groups/{id}/pricing` 更新引用价卡。这个写入接口不接受 CUAI 同步凭据。

同一采购账号/号池映射到同一个本站分组和连接。新连接默认为一并发，用户可在本站调整；同步不擅自提高采购额度或并发。

- 本站首次导入沿用源号池分类，已有本站分类继续使用。
- 源号池撤销、模型全部下架或托管 Key 失效时，同步停用本站号池和连接。恢复可用后，仅恢复同步停用的对象。
- 采购价是 CUAI 对此下游的结算费率。
- 本站参考价是采购价 × 本站展示倍率 D。
- 本站实际售卖价再乘本站销售系数 S。
- 图片/视频等独立销售费率沿用本站已有设置。
- 只更新当前引用价卡，不改本站客户余额和历史账单。

首次同步成功后，可执行 `install-service` 安装默认 60 秒轮询的 systemd 服务。时段费率按当前规则物化，CUAI 调价到本站应用之间有轮询延迟。网络或目录错误保留最后一次有效配置。金额以实际请求与采购账单核验。

## `/api/log/token`

现有代码已把此路径注册到模型 Key 的计费查询入口。使用本人模型 Key 能查询该 Key 自己的记录，字段包括 `request_id`、输入/输出/缓存 Token、`created_at`、`actual_cost`，金额为 USD。不提供其他 Key 或整个账号的资料。

线上是否可用应以实际带本人 Key 的响应为准；未登录请求返回 401 只能证明鉴权入口存在，不能证明本人账单查询已经验收。
