# CUAI 下游中转站技能

使用 Codex 接入基于 CUAI backend192 的独立下游站点，并同步账号有权使用的 CUAI 号池。

技能预览版 **v1.1.0-rc2** 支持匿名检查两端接口、首次授权、自动建 Key，以及持续同步模型上下架和采购价。主站与下游都需要开放兼容的 backend192 同步接口。

## 安装

体验候选版，使用支持 `gh skill` 的 GitHub CLI：

```sh
gh skill install XuanRuiii/cuai-relay-skill cuai-relay-deploy@v1.1.0-rc2 --agent codex --scope user
```

或者告诉 Codex：

> 使用 $skill-installer 从 XuanRuiii/cuai-relay-skill 的 v1.1.0-rc2 安装 skills/cuai-relay-deploy。

下一轮告诉 Codex：

> 使用 $cuai-relay-deploy 检查我现有的 CUAI 下游站点。两端接口就绪后，协助我授权并同步全部可用号池和采购价。

新建站点时，提供部署主机、目录、管理员邮箱以及可信的 backend192 下游 ZIP 和 SHA-256。首次注册或登录时，下游本人完成邮箱验证码、图形验证码和双因素验证。

## 自动化范围

- 现有站点匿名预检，或使用提供的 ZIP 和 SHA-256 准备新站。
- 生成独立站点管理员密码、数据库密码、JWT 与 TOTP 密钥，保存在权限为 `0600` 的 `.env`。
- 使用 Docker Compose 启动并检查 HTTP 健康；重复运行保留原配置。
- 用户完成登录授权后，为其全部受支持的可用号池创建个人 Key；一池一 Key，重复执行复用。
- 首次授权后不再依赖短期网页登录态，使用可撤销的专用同步凭据。
- 自动配置本站连接和价卡，默认每 60 秒轮询模型/号池/单价变化，保留本站销售系数 S 和展示倍率 D。
- 目录读取失败时保留最后有效配置并报告错误；不会把错误响应当成全部下架。
- 真实调用验收仍使用下游自己的额度；没有真实请求成功时只报告同步配置结果。

原站供货账号密钥不向下游分发。技能不附带 CUAI Key，不充值、不赋予订阅权限，也不修改 Codex 自身的模型设置。

需要 Python 3.9+、Linux amd64 Docker Engine 与 Compose。默认监听 `127.0.0.1:8080`；公网入口使用主机 HTTPS 反向代理。

## 账号和后台关系

```text
下游客户 → 下游自己的 Sub2API/CUAI 后台 → 下游的 CUAI 访问 Key → CUAI
```

发行包已包含本站后台，不需要另找第三方 Sub2API 服务。首次注册可由技能填写资料，邮箱、图形验证码和双因素验证由本人完成。一次性安装授权码的网页交互尚未实现，候选版先用本人短期会话换取专用长期凭据。

## 发布与验证

v1.1.0-rc2 更新技能源码和测试。旧版 v1.1.0-rc1 关联的 2.1.0-rc1 运行包用于旧版流程。新版首次同步以两端接口实测为准。

[VALIDATION.md](VALIDATION.md) 记录技能测试、backend192 隔离联调和生产接口状态。

## 许可

本仓库技能及脚本使用 [MIT License](LICENSE)。Release 发行包分别保留 Sub2API、控制台及第三方许可证。地址和出口限制由源码与容器配置执行，源码和主机持有者可修改它们。
