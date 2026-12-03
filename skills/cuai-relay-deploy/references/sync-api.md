# CUAI Relay Sync API v1

此接口由本仓库的服务端补丁提供。源码完成不等于生产开放；安装时实际检查服务响应，不把旧 CUAI 版本误报为已支持。

## 首次注册与授权

下游本人在 CUAI 注册/登录，可由 Codex 填写非验证资料。本人完成邮箱、图形验证码及已启用的 MFA。把本人短期会话保存在目标主机私有文件，之后只用于创建一次安装授权：

```json
{"access_token":"本人短期会话"}
```

原生 JWT 使用 `/api/v1/relay/authorizations`。CUAI 浏览器会话使用 `/api/user/relay/authorizations`，会话文件增加 `"kind":"browser"`。脚本对该路径发送 CUAI Origin，不跨站转发会话。主站密码不进入公开技能或发行包。

`POST .../authorizations` 接收：

```json
{"name":"本站安装名称","manage_keys":true,"expires_in_days":365}
```

返回一次性可见的 `data.token` 和到期时间。服务端只存 SHA-256；目标主机 `.cuai-sync-authorization.json` 权限为 0600。不能把 `manage_keys:true` 称为只读授权。

`GET .../authorizations` 列出本人的安装授权，`DELETE .../authorizations/{id}` 撤销。撤销立即阻止该授权继续读取目录、价卡和管理 Key；已经产生的模型 Key 仍可在 CUAI Key 页面单独管理。

## 长期同步接口

下列请求使用 `Authorization: Bearer cuai_sync_...`，不接受普通模型 Key 或匿名会话：

| 方法与路径 | 数据与作用 |
|---|---|
| `GET /api/v1/relay/catalog` | 本人获授权、可见号池，模型及 USD 单位价、缓存价、阶梯、服务档位和时间规则 |
| `POST /api/v1/relay/keys/reconcile` | 仅在 `manage_keys:true` 时创建/复用本安装的号池 Key，不扩大账号权限 |
| `GET /api/v1/relay/usage?key_id=...&request_id=...` | 仅本安装生成的本人 Key 的逐笔 `request_id`、用量、`actual_cost` |

目录响应包括 `schema_version:1`、`complete:true`、`revision`、`user_id`、`currency:"USD"`、`generated_at`、`effective_at` 和 `groups`。

`pricing` 是已含该采购用户常设费率的单位价，不是 CUAI 内部供货成本。每 Token 单位为 USD/Token，固定价格为 USD/对应计费单位。请求服务档位、推理强度、时间段与缓存规则保留在价卡中；原始客户结算表达式另列 `settlement_rules`。不要再次乘 CUAI 的常设费率。

`effective_at` 是这次确认当前合同的时刻，`source_updated_at` 是源分组更新时间；二者不声称给出所有历史调价的精确生效时刻。历史逐笔结算以 `actual_cost` 为准，不用新价卡重算或改写旧账单。

## 本站写入与售价

脚本用本站管理员身份调用本站原生管理 API，并通过新增 `PUT /api/v1/relay/groups/{id}/pricing` 更新引用价卡。这个写入接口不接受 CUAI 同步凭据。

同一采购账号/号池映射到同一个本站分组和连接。新连接默认为一并发，用户可在本站调整；同步不擅自提高采购额度或并发。

- 采购价是 CUAI 对此下游的结算费率。
- 本站参考价是采购价 × 本站展示倍率 D。
- 本站实际售卖价再乘本站销售系数 S。
- 图片/视频等独立销售费率沿用本站已有设置。
- 只更新当前引用价卡，不改本站客户余额和历史账单。

时段费率按目标机当前时间规则物化，默认每 60 秒检查；传播期间可能与 CUAI 刚刚变化的费率不同。网络或目录错误会明确记录并保留最后一次有效配置，不用空列表覆盖。金额仍须由真实请求和采购账单核验。

## `/api/log/token`

现有代码已把此路径注册到模型 Key 的计费查询入口。使用本人模型 Key 能查询该 Key 自己的记录，字段包括 `request_id`、输入/输出/缓存 Token、`created_at`、`actual_cost`，金额为 USD。不提供其他 Key 或整个账号的资料。

线上是否可用应以实际带本人 Key 的响应为准；未登录请求返回 401 只能证明鉴权入口存在，不能证明本人账单查询已经验收。
