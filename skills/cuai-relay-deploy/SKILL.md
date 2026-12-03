---
name: cuai-relay-deploy
description: 部署 CUAI 下游中转站，完成本人账户授权，自动创建获授权号池的 Key，并持续同步模型上下架和采购价，保留本站销售系数。用户要求 CUAI 下游一键建站、同步号池价格或修复接入时使用。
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

## CUAI 开户、授权与持续同步

读取 [references/sync-api.md](references/sync-api.md)。首次注册可以填写用户提供的邮箱及基本资料，邮箱验证码、图形验证码及双因素验证交由本人完成。不得识别或代填图形验证码，也不从其他账号提取会话。

首次通过该用户自己的短期登录会话创建独立、可撤销的同步授权：

```sh
python3 <skill-dir>/scripts/sync.py authorize --target /absolute/path/cuai-relay --session-file /private/session.json
python3 <skill-dir>/scripts/sync.py once --target /absolute/path/cuai-relay
```

之后使用保存在目标主机的同步凭据，不再依赖网页登录态。授权包含读取本人目录与价卡、管理本安装生成的号池 Key；只读授权不能创建 Key。`全部号池` 指该采购账号当前获授权、可见且协议受发行包支持的号池。

首次同步通过后，在用户已要求长期自动同步、且 Linux 目标具备 systemd/root 权限时执行：

```sh
python3 <skill-dir>/scripts/sync.py install-service --target /absolute/path/cuai-relay --interval 60
```

这会启动每 60 秒同步一次的服务。只在源快照完整时更新：新池/模型导入，撤销及下架停用，采购价更新；本站销售系数 S、展示倍率 D、客户余额与历史账单保留。说明同步是轮询传播，不是与 CUAI 价格变更同步提交。

`sync.py` 要求 CUAI 与本站均部署本仓库 `server-patch/` 对应的 API。404 或版本不匹配时，明确报告哪一侧缺接口和所需版本，不假装普通模型 Key 能读整套采购价，不改用失效会话循环重试，也不要让下游泛泛转发询问给上游。旧版 `onboard.py` 只作为显式要求的一次性旧版配置工具。

## 验收与交付

分别报告：配置文件生成、容器启动、HTTP 健康、CUAI 登录、号池与 Key 建立、本站连接、真实模型请求。只完成其中一项时不概括为全部成功。

管理员密码位于本站 `.env`，访问 Key 位于私有配置文件。回报文件路径，不将秘密输出到日志或提交 Git。售卖系数、价格、订阅和充值由用户决定；不要为连接成功擅自赋权、充值或改价。

公网部署和当前发行包验证范围见 [references/deployment.md](references/deployment.md)。源码及主机持有者能修改地址与网络配置；本技能不改变第三方许可证，也不向其他工具植入隐藏指令。
