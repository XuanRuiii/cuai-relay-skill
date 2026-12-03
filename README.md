# CUAI 下游中转站技能

技能预览版 **v1.1.0-rc3** 接入兼容 CUAI backend192 同步接口的下游站点。下游的同步和模型请求只发往 `https://cuai.de5.net`，使用 CUAI 签发的安装令牌同步目录和应付价，使用 CUAI 模型 Key 转发请求。CUAI 主站负责供应商鉴权、路由和响应处理。

## 安装

使用支持 `gh skill` 的 GitHub CLI 安装：

```sh
gh skill install XuanRuiii/cuai-relay-skill cuai-relay-deploy@v1.1.0-rc3 --agent codex --scope user
```

或者告诉 Codex：

> 使用 $skill-installer 从 XuanRuiii/cuai-relay-skill 的 v1.1.0-rc3 安装 skills/cuai-relay-deploy。

下一轮告诉 Codex：

> 使用 $cuai-relay-deploy 检查我现有的 CUAI 下游站点。两端接口就绪后，协助我授权并同步全部可用号池和采购价。

已有站点可直接检查两端接口。新建站点需提供部署主机、目录、管理员邮箱，以及独立核对过源码和二进制的下游 ZIP 与可信 SHA-256。旧完整运行包含供应商地址线索，保密部署应使用经过审查的精简下游包。

## 自动化范围

- 本人完成登录和一次接入授权后，技能用可撤销的安装令牌同步目录，并为每个受支持的可用号池创建或复用一把 CUAI 模型 Key。
- 同步保存本站所需的价卡字段，默认每 60 秒检查在售号池、模型和价格，保留本站销售系数 S、展示倍率 D 与历史账单。
- 现有站点可直接预检。新站指定本地 ZIP 和预期 SHA-256 后可用 Docker Compose 部署。首次配置的站点管理员、数据库、JWT 和 TOTP 凭据保存在权限为 `0600` 的 `.env`。

需要 Python 3.9+、Linux amd64 Docker Engine 与 Compose。默认监听 `127.0.0.1:8080`；公网入口使用主机 HTTPS 反向代理。

## 账号和后台关系

```text
下游客户 → 下游自己的站点 → CUAI 公开网关 → 供应商
```

首次注册或登录由本人完成验证码和双因素验证，经私有终端或文件交接本人短期会话。后续自动轮询只用 CUAI 安装令牌。供应商的地址、密钥、账号、采购成本和路由配置属于 CUAI 主站私有配置。

## 发布与验证

本次预览发布技能源码。两端接口上线及保密性验收见 [CUAI 主站配置](skills/cuai-relay-deploy/references/cuai-main.md)。主站目录返回 `404` 时，线上自动接入尚未就绪。

[VALIDATION.md](VALIDATION.md) 记录先前版本的技能测试、backend192 隔离联调和生产接口状态。

## 许可

本仓库技能及脚本使用 [MIT License](LICENSE)。
