# CUAI 下游中转站技能

下游用 Codex 下载固定发行包、配置独立站点，并协助连接自己有权使用的 CUAI 号池。

## 安装

使用支持 `gh skill` 的 GitHub CLI：

```sh
gh skill install XuanRuiii/cuai-relay-skill cuai-relay-deploy --agent codex --scope user
```

或者告诉 Codex：

> 使用 $skill-installer 从 https://github.com/XuanRuiii/cuai-relay-skill 安装 skills/cuai-relay-deploy。

下一轮告诉 Codex：

> 使用 $cuai-relay-deploy，在 user@server 的 /opt/cuai-relay 部署中转站，管理员邮箱为我的邮箱；登录 CUAI 后配置我的全部可用号池。

替换示例主机、目录和邮箱。首次注册或登录时，下游本人完成邮箱验证码、图形验证码和双因素验证，后续步骤交给技能执行。

## 自动化范围

- 固定版本下载和 SHA-256 校验。
- 生成独立站点管理员密码、数据库密码、JWT 与 TOTP 密钥，保存在权限为 `0600` 的 `.env`。
- 使用 Docker Compose 启动并检查 HTTP 健康；重复运行保留原配置。
- 用户完成登录授权后，为其全部受支持的可用号池创建个人 Key；一池一 Key，重复执行复用。
- 技能指导本站连接映射、模型目录及真实调用验收；这些步骤仍需要实际管理会话与用户的计费选择。

原站供货账号密钥不向下游分发。技能不附带 CUAI Key，不充值、不赋予订阅权限，也不修改 Codex 自身的模型设置。

需要 Python 3.9+、Linux amd64 Docker Engine 与 Compose。默认监听 `127.0.0.1:8080`；公网入口使用主机 HTTPS 反向代理。

## 账号和后台关系

```text
下游客户 → 下游自己的 Sub2API/CUAI 后台 → 下游的 CUAI 访问 Key → CUAI
```

发行包已包含本站后台，不需要另找第三方 Sub2API 服务。首次身份验证仍由本人完成；完全免复制的“一次性安装授权码”需要 CUAI 服务端另行提供，当前没有宣称实现。

## 发布与验证

当前技能版本为 v1.0.1。[v1.0.0 Release](https://github.com/XuanRuiii/cuai-relay-skill/releases/tag/v1.0.0) 提供 `cuai-relay-bound-2.0.0-comments1.zip`。技能固定其哈希，运行包版本仍为 2.0.0。

[VALIDATION.md](VALIDATION.md) 列出本次真实验证范围。原发行包未完成 Docker 首次建库和真实模型调用验证，目标服务器仍需完成实际验收。

## 许可

本仓库技能及脚本使用 [MIT License](LICENSE)。Release 发行包分别保留 Sub2API、控制台及第三方许可证。地址和出口限制由源码与容器配置执行，源码和主机持有者可修改它们。
