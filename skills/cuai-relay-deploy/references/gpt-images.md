# 同一把 GPT Key 聊天和生图

客户用本站 GPT Key 发两种请求：聊天走 `/v1/responses`，画图走 `/v1/images/generations`。只要原池授权目录已经包含生图型号，就不需要客户再买视觉 Key，也不需要站主复制 CUAI 的上游账号。**能在聊天里说“生成一个苹果图”还取决于客户端有没有工具执行这一步。**

## 站主：核对 Sub2API 原生设置

在部署主机的新版 Skill 目录里执行，替换安装路径。`once` 是正式同步，`review` 只读上次成功结果。

```sh
python3 scripts/sync.py once --target /opt/cuai-relay
python3 scripts/sync.py review --target /opt/cuai-relay
```

1. 对照 `last_success`、`catalog_view`、`pending_pools` 和 `gpt_images`。这里只列出已接入、公开目录含 `gpt-image-*` 的 OpenAI 协议池。`models_in_local_group` 是原托管组或已确认接管组本轮纳入的型号；`models_not_in_local_group` 查本地定价、白名单和缺失报价。额外挂载的自建组要在其原生后台另查。空列表不表示所有号池都能画图。配置缺失或 `null` 不作已开启处理。
2. **分组管理**：核对允许生图 `allow_image_generation`、按张计费 `image_count_billing`、模型白名单和图片价卡。前两项跟随主站公开设置。已明确开放两项且发布 GPT Image 型号的新托管组在创建时开启 `image_rate_independent`，`image_rate_multiplier` 初始为 1。旧组需要固定图片价时，由站主开启图片独立倍率并确认倍率；关闭独立倍率会受分组有效倍率影响。图片输入、图片 Token 单价和按张生图是不同设置。
3. **定价**：`manual` 在原生分组给每个要开放的图片型号单独填人民币图片单价；`follow_cuai_reference` 只采用可映射的公开报价。不要把按次价自行改成按张价。示例：站主设置 ¥0.010/张、图片独立倍率 1，生成 1 张的图片费用为 ¥0.010。实际采购价看授权报价和 CUAI 实扣，本站零售价由站主决定。同步不改旧组价格策略，不为缺价模型猜价。
4. **账号管理**：确认 `group_active`、`account_active`、`schedulable`，核对账号模型映射、分组归属和客户 Key 限制。原连接同时有文本和图片时直接复用。若站主明确要把已授权图片专线挂入同协议自建组，保留原组并多选目标组，在目标组设置图片权限、白名单和价卡，检查模型映射使图片专线只接图片、文本专线只接文本。多个账号都匹配同一图片型号时，优先级不保证专线独占。没有授权的型号不能靠添加白名单获得。不要批量删除共享账号在其他组所需的模型。
5. `once` 成功后再运行 `python3 scripts/sync.py install-service --target /opt/cuai-relay`，核对 `active: true` 和脚本摘要。不改已有客户 Key，不为此切换请求网关或强开全局生图工具。

## 客户：让 Codex 直接按自然语言画图

**原生方式**：只有对话上游本身支持 Responses 的 `image_generation` 托管工具时，才考虑在 Sub2API 对已验证的账号或渠道启用 Codex 生图桥接。核对账号覆盖、是否剥离工具、透传和客户端类型。该开关不能把一个正在进行的文本请求拆给另一个图片账号。主模型仍选支持该工具的对话模型。确认 `image_generation_call` 返回可解码图片并核对账单，不能用“按张一分钱”推断此入口的总费用。

**需要走独立 Images 线路时**：可在客户电脑上安装 [TypeDreamMoon/gpt-image-mcp](https://github.com/TypeDreamMoon/gpt-image-mcp/tree/5183e5b1dc3a8e6cc2d7af980019d171f57fab60)（MIT，Node.js 18+，无第三方运行依赖）。这不是服务端开关。下面两种工具只选一种，避免重复出图。推荐此方案：

```sh
git clone https://github.com/TypeDreamMoon/gpt-image-mcp.git
cd gpt-image-mcp
git checkout --detach 5183e5b1dc3a8e6cc2d7af980019d171f57fab60
node test.mjs
```

按 [Codex MCP 文档](https://developers.openai.com/codex/mcp/) 合并下列配置到客户自己的 `~/.codex/config.toml`。路径换成实际绝对路径，`IMAGE_BASE_URL` 换成**客户原来调用的下游站点**，型号选该组已定价的图片型号。**仅当 `OPENAI_API_KEY` 已经是该本站 GPT Key 时**才按示例传入；否则把 `env_vars` 改为 `['IMAGE_API_KEY']`，由客户本机的秘密管理工具提供同一把本站 GPT Key。不要发送同步凭据、站主托管 Key 或供应商 Key，不把明文写进配置、聊天或命令行。

```toml
[mcp_servers.cuai_images]
command = "node"
args = ["/absolute/path/gpt-image-mcp/server.mjs"]
env_vars = ["OPENAI_API_KEY"]
enabled_tools = ["generate_image"]
tool_timeout_sec = 630

[mcp_servers.cuai_images.env]
IMAGE_BASE_URL = "https://relay.example.com/v1"
IMAGE_MODEL = "gpt-image-2"
IMAGE_OUTPUT_DIR = "/absolute/path/generated-images"
IMAGE_TIMEOUT_MS = "600000"
```

重开 Codex 会话，在工具列表确认 `cuai_images` 提供 `generate_image`。客户希望明确生图请求默认走本站时，可在其项目 `AGENTS.md` 写入：

> 用户明确要求生成图片时，用 cuai_images 的 generate_image 工具，默认一张，展示返回的图片或文件路径。仅讨论绘图方法时不要调用。失败或超时先说明情况，不自动重复收费或改用其他渠道。

另一种选择是 [sub2api-imagegen-mcp](https://github.com/BillSJC/sub2api-imagegen-mcp/tree/3f97f67e49032b60f6cd08ee0056dd0f3d0d4ced)，按其文档构建；工具名为 `imagegen`，使用 `SUB2API_BASE_URL`、`SUB2API_IMAGE_MODEL`、`SUB2API_IMAGE_OUTPUT_DIR` 与 `SUB2API_API_KEY` 或 `SUB2API_API_KEY_FILE`，不要混用上面的参数。这里只链接项目，不分发第三方代码。

## 分开验收

- 无费用检查：`node test.mjs`（备选项目用 `npm run smoke:stdio`）只连本机模拟接口，检查工具发现、路径和图片保存；不能证明真实账号有权限或模型会主动选工具。
- 获得测试额度授权后，用同一把本站客户 Key 验收文本和生图。在 Codex 输入“生成一张白底红苹果图”，检查实际工具调用、本站 `/v1/images/generations` 记录、能打开的图和出图张数。核对本站使用记录与 CUAI `usage`，文字推理可能另收费。若只返回描述、没有图片，即使 HTTP 200 也判失败。避免重复调用。
- 未看到工具先查客户端配置和新会话；403 核对分组与 Key 权限；没有可用上游时检查映射、可调度状态和接口支持。不要用 `model=gpt-image-*` 直接请求 Responses 代替 Images 验收。授权同步返回 502/503 时先恢复设置服务，不按撤池处理。
