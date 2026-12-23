# 部署说明

## 新站一键接入

正式版绑定 CUAI 专用运行包 `cuai-relay-2.3.0-cny1-linux-amd64.zip`，通过 CUAI v2 接口授权和同步。

在有 Python 3.9+、Linux amd64 Docker Engine 和 Compose 的部署主机运行以下命令。将 `<skill-dir>` 换成 Skill 的安装目录。

```sh
python3 <skill-dir>/scripts/deploy.py setup \
  --target /opt/cuai-relay --admin-email owner@example.com
```

入口从 GitHub 下载固定版本运行包，核验 Skill 中固定的 SHA-256，再启动 Docker Compose 并检查本站健康。本站凭据保存在权限为 `0600` 的 `/opt/cuai-relay/.env`。管理员在本站 `/native/admin/dashboard` 确认协议，并在 CUAI 网页注册或登录，亲自完成验证码与 MFA。脚本通过终端私下读取本人的短期会话，也可用 `--session-file` 指定权限为 `0600` 的会话文件。终端输入默认是浏览器会话，原生会话可用 `--session-kind native`。 [会话格式](sync-api.md)

首次接入若在等待管理员操作或主站接口，处理后重复运行同一条 `setup`。原 `.env`、Compose 项目和账号授权会复用，不需要手填授权编号。新站默认持续发现账号下全部授权池，站主确认后自动建 Key 并配置下游连接。新池等待站主在本站定价和启用。

`setup` 默认安装间隔 10 秒的 systemd 轮询服务，每轮完成后等待 10 秒再检查，传播还包含接口和本站写回耗时。需要在具备 root 权限、运行 systemd 的 Linux 主机执行。已有其他监督程序时加 `--no-auto-sync`，并由该程序持续运行 `sync.py watch --target /opt/cuai-relay`；单独执行 `once` 不会持续同步。用户要求全量自动跟随时，已有站点先运行新版 `sync.py follow-all --target /opt/cuai-relay`，再从同一新版 Skill 目录运行 `sync.py install-service --target /opt/cuai-relay`，将新脚本复制到现有同步服务并重启该服务，模型转发服务不重启。从旧 `.cuai-sync-runtime` 副本运行更新命令只会复制旧文件，不会下载 GitHub 新版。

## 仅部署或使用本地运行包

`doctor` 检查 Docker 环境。`prepare` 只准备文件。`deploy` 启动本站并检查健康。已有经审查的 ZIP 时，维护者可显式提供本地包与独立取得的预期 SHA-256，适用于 `prepare`、`deploy` 或 `setup`。

```sh
python3 <skill-dir>/scripts/deploy.py deploy \
  --target /opt/cuai-relay --admin-email owner@example.com \
  --archive /private/cuai-relay-2.3.0-cny1-linux-amd64.zip --sha256 EXPECTED_SHA256
```

哈希校验确认 ZIP 字节与预期值一致。换包升级、迁移和重置需要单独执行。`status` 检查当前项目。

旧 2.2.0 站点升级必须先完成[人民币账本迁移](cny-upgrade.md)，保留原 Compose 项目、数据卷和私有配置。重复 `setup` 不会自动换包或迁移。

## 本站管理

默认入口为部署主机的 `127.0.0.1:8080`。远程临时管理可用 SSH 转发。

```sh
ssh -L 8080:127.0.0.1:8080 user@server
```

公网域名使用发行包 `deploy/Caddyfile.example` 配置主机 HTTPS 反向代理，替换域名并匹配实际端口。检查已有配置，只修改本站对应部分，不开放数据库、Redis 或出口代理端口。

构建需要镜像仓库和 Alpine 软件源。预编译程序运行于 Linux amd64。外部支付、验证码服务、对象存储及其他供应商的 OAuth 不在默认容器出口范围内。上线前验证建库、站点健康和 `/api/v2/relay/status`，以本站管理员身份确认 CUAI 专用运行模式，并验收账号创建和网络转发对其他模型目的地的拒绝。

手工部署的本站也可以直接同步。将 `--target` 指向包含私有 `.env` 的安装目录，配置 `ADMIN_EMAIL`、`ADMIN_PASSWORD` 和 `BIND_HOST`、`PORT`。提供 `CUAI_LOCAL_URL` 时可以省略后两项。管理登录地址使用 HTTPS，或使用本机回环 HTTP。本站管理员启用 MFA 后，先由本人运行 `sync.py local-login` 完成二次验证，或用 `--local-session-file` 导入本人 `0600` 原生会话文件。后台同步随后使用可轮换的原生会话。具体配置见 [授权与同步](sync-api.md)。

## 发布方制品审查

发布方检查源码、内嵌前端、二进制、运维文件和运行时固定出口。旧完整包带有供应商地址线索，部署入口会拒绝已识别的旧包。发布方在私有环境用供应商主机名清单检查待发布的实际 ZIP，脚本只输出命中文件数。

```sh
python3 <skill-dir>/scripts/audit_archive.py \
  --archive /private/cuai-relay-2.3.0-cny1-linux-amd64.zip --private-host-file /private/supplier-hosts.txt
```

清单每行一个已知主机名。内嵌压缩数据先独立解包检查。通过验收后，将发布标签、ZIP 文件名和独立核对的 SHA-256 固定到 Skill。
