# CUAI 账号与号池接入

## 两个后台的关系

- CUAI 主站：下游在这里拥有采购账号、余额/订阅及个人访问 Key。
- 本站 Sub2API/CUAI 后台：发行包自带的管理后台，维护本站用户、下游 Key、号池映射、计费和用量。无需另外找一个第三方 Sub2API 服务。
- 调用链：下游客户 → 本站 → 下游自己的 CUAI Key → CUAI。

连接通过 HTTP API 完成，不连接 CUAI 的数据库，不分发 CUAI 管理员令牌、供货账号或供货 Key。

## 第一次身份验证

引导下游在 `https://cuai.de5.net` 注册或登录。现有注册流程需要邮箱验证码和图形验证码；启用了双因素验证的账号还需本人完成相应步骤。使用浏览器工具时，遇到图形验证码必须交还用户操作。

完成后使用下游自己的短期会话。脚本接受一个由用户明确提供的私有 JSON 文件：

```json
{"access_token": "该用户自己的短期登录令牌"}
```

此文件不随技能发布，不从其他账号或其他应用提取令牌。只有模型 API Key 时不能冒充登录会话；改为直接配置现有 Key，或请用户完成登录授权。

## 自动创建用户 Key

```sh
python3 <skill-dir>/scripts/onboard.py \
  --session-file /private/cuai-session.json \
  --target /absolute/path/cuai-relay
```

脚本流程：

1. `GET /api/v1/auth/me`：确认当前用户。
2. `GET /api/v1/groups/available`：只读取该用户当前获授权的号池。
3. `GET /api/v1/keys`：查找本安装实例已经创建的 Key。
4. `POST /api/v1/keys`：为每个受支持号池创建一个独立访问 Key，绑定对应 `group_id`。创建请求携带稳定的 `Idempotency-Key`。
5. 将结果保存在本站 `.cuai-upstreams.json`，权限 `0600`；终端只输出数量、状态和文件路径。

支持 OpenAI、Anthropic、Gemini 协议。其他号池会列为未导入；不要猜测协议后强行接入。账号没获授权的号池不会出现在清单中。脚本不会创建 CUAI 管理端账号，也不会调整余额、订阅或权限。

一把 Key 的 `auto_groups` 在当前源码中最多允许 5 个同平台号池，因此全量接入采用一池一 Key，分别对应本站连接。重复执行复用同一用户、安装实例、号池的 Key。

## 配置本站后台

使用本站管理员会话，不使用 CUAI 管理员权限。可在管理界面操作，也可按以下经过源码核对的接口执行：

- 登录：`POST /api/v1/auth/login`，请求 `{email, password}`，读取返回 `data.access_token`。遇到验证要求时按实际流程完成。
- 查看现有分组：`GET /api/v1/admin/groups`，查看现有连接：`GET /api/v1/admin/accounts`，按分页读取。
- 创建本站分组：`POST /api/v1/admin/groups`，至少包含 `name`、`platform`；售卖倍率等配置按下游明确选择，不复制 CUAI 隐藏的采购倍率或猜测价格。
- 创建连接：`POST /api/v1/admin/accounts`，使用 `name`、`platform`、`type:"apikey"`、`credentials:{api_key,base_url:"https://cuai.de5.net"}`、`group_ids:[本站分组ID]`，并按用户设置填写并发等运行参数。

每次创建后将 CUAI `group_id`、本站分组 ID 和连接 ID 的对应关系写入私有映射。再次执行先查映射及现存对象，避免重名新建。只读取、更新本安装实例的对象。

最后在本站读取模型目录，按用户要求创建下游 Key，并用最小真实请求验证。模型目录可用不代表余额足够；权限、订阅或余额不足时保留具体失败原因，不自动充值。

## 后续优化

若要让首次接入更接近“一键授权”，CUAI 服务端可新增短期、一次性的安装授权码，明确显示账号和授权号池范围，再由技能兑换。当前发行包没有该接口，不能假装已实现，也不能将主站管理员 Token 作为替代。

协议依据：发行包 `backend/internal/server/routes/user.go`、`handler/api_key_handler.go`、`service/api_key_group_routing.go`、`handler/cuai_registration_handler.go`。服务端以后变更接口时，以实际返回和更新后的源码为准。
