# 号池选择与实扣查询

CUAI 主站提供 v2 同步接口。本站需要支持 v2 状态检查的 CUAI 专用 backend192。先在部署主机匿名探测两端，再以本站管理员身份验证本站运行版。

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

4. 运行 `sync.py once --target /opt/cuai-relay`。Skill 只请求选中并仍有权限的号池 Key。由 Skill 部署的站点会在本项目的 Compose 数据库中补齐新池的公开标识、名称和模型目录。站主在本站后台保存自己的价卡，运行 `once` 绑定连接，再启用号池。修改选择文件后可立即运行 `once`，已取消的托管连接会停用。本地分组、售价及已经配置的公开字段会保留。`connect` 可合并首次授权和同步。

手工部署的站点通过自己的后台管理目录。先为新增号池和缺少公开身份的既有组保存公开资料，然后重跑 `once`。测试客户应能在本站选中已启用的公开号池并创建 API Key。

`install-service` 默认间隔 60 秒，使用已有系统任务时可直接运行 `watch`。撤销安装授权会中止后续读取与建 Key，已签发的模型 Key 可在 CUAI 单独撤销。取消本站选中只改变本站连接，主站已签发的 Key 可在 CUAI 单独管理。

## 自主定价和查账

CUAI v2 目录只发获授权的公开标识、名称、协议、模型可用性和版本。目录不含主站价卡、档位单价、返点、倍率或计价表达式。本站配置自己的单位价、展示倍率和销售系数，Skill 不从 CUAI 写入或覆盖售价。新模型只有配置了本站所需的售价后才纳入本站可售模型范围。

`sync.py usage --target /opt/cuai-relay --pool-id svc_...` 读取本安装已获发 Key 的逐笔实际消费，可选 `--request-id` 和 `--page`。账单记录包含 CUAI 请求 ID、时间和 `actual_cost`，金额为 USD。可用这些实扣做下游经营核算。实际成本会随用量变化，历史消费总额不能直接替代本站面向客户的单位售价。

## 主站接口

| 接口 | 请求与返回 |
|---|---|
| `/api/v1/relay/authorizations` 或 `/api/user/relay/authorizations` | 本人登录签发、查询或撤销安装授权。新令牌仅签发时返回，部署主机私有保存。 |
| `GET /api/v2/relay/catalog` | 返回版本、账号归属和公开号池元数据。 |
| `POST /api/v2/relay/keys/reconcile` | 请求 `{"group_ids":["svc_..."]}`，按本安装和所选公开 ID 创建或复用 Key。 |
| `GET /api/v2/relay/usage?group_id=svc_...` | 只返回本安装该 Key 的实扣，可额外用 `request_id` 筛选。 |

后三个接口使用 `Authorization: Bearer <安装令牌>`。普通模型 Key 只用于对应的 CUAI 模型调用能力。本站管理使用本站管理员凭据。
