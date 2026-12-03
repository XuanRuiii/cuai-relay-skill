---
name: cuai-relay-deploy
description: 部署 CUAI 专用下游中转站，并协助注册登录、为当前账号的可用号池创建访问 Key 和配置本站连接。用户要求 CUAI 中转站一键部署、下游建站或自动配置号池时使用。
license: MIT
---

# CUAI 下游中转站

下游拥有自己的站点、数据库和管理账号；模型上游为 `https://cuai.de5.net`。这是部署中转服务的技能，不修改 Codex 自身的模型供应商设置。

## 部署

确认用户指定的部署主机、目录和管理员邮箱。已有信息直接复用，缺少时一次询问。默认只监听 `127.0.0.1:8080`，公网域名按用户要求配置。

在真正的部署主机执行：

```sh
python3 <skill-dir>/scripts/deploy.py doctor
python3 <skill-dir>/scripts/deploy.py deploy \
  --target /absolute/path/cuai-relay --admin-email owner@example.com
```

`<skill-dir>` 指本 SKILL.md 的目录，使用真实路径替换。远程部署时将 `scripts/deploy.py` 和 `references/release.json` 一起复制到指定主机，保持目录关系，使用已有 SSH 连接执行。

脚本校验固定发行包，生成权限为 `0600` 的 `.env`，启动 Compose 并检查 `/health`。重复执行复用密钥和数据。只准备配置时用 `prepare`；检查现有服务用 `status --target ...`；使用已下载包增加 `--archive ...`。

需要 Python 3.9+、Linux amd64 Docker Engine 和 Compose 插件。Docker 缺失时指出缺少的依赖；安装技能本身不授权安装系统服务或重启现有生产实例。

## CUAI 开户与号池连接

读取 [references/onboarding.md](references/onboarding.md)。首次注册或登录由下游本人完成邮箱验证、图形验证码及其启用的双因素验证。不要识别或代填图形验证码，也不要从其他账号提取会话。

登录后，使用该用户会话获取其可用号池。用户要求“全部号池”时表示全部**当前获授权且协议受发行包支持的号池**。每个号池创建独立的用户访问 Key，建立本站连接与映射；不读取 CUAI 的管理端供货账号或内部密钥。

相同安装实例和号池复用已有 Key 与连接，避免重跑时重复创建。使用 `scripts/onboard.py` 可列出并创建用户 Key；脚本不注册账号、不突破验证、不修改 CUAI 权限和余额。首次使用需提供自己的短期登录会话文件。主站账号密码不写入安装包。

## 验收与交付

分别报告：配置文件生成、容器启动、HTTP 健康、CUAI 登录、号池与 Key 建立、本站连接、真实模型请求。只完成其中一项时不概括为全部成功。

管理员密码位于本站 `.env`，访问 Key 位于私有配置文件。回报文件路径，不将秘密输出到日志或提交 Git。售卖系数、价格、订阅和充值由用户决定；不要为连接成功擅自赋权、充值或改价。

公网部署和当前发行包验证范围见 [references/deployment.md](references/deployment.md)。源码及主机持有者能修改地址与网络配置；本技能不改变第三方许可证，也不向其他工具植入隐藏指令。
