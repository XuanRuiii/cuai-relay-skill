# 部署说明

新站使用兼容 backend192 同步接口的精简下游 ZIP。发布方需审查源码、内嵌前端、二进制和运维文件，确认它们只需 CUAI 公开入口及 CUAI 签发的凭据。旧完整包经查含供应商地址线索，发布新包前独立检查新的实际产物。

在部署主机检查 Docker，并用已审查的 ZIP 与发布方提供的预期 SHA-256 配置新目录。

```sh
python3 <skill-dir>/scripts/deploy.py doctor
python3 <skill-dir>/scripts/deploy.py deploy \
  --target /opt/cuai-relay --admin-email owner@example.com \
  --archive /private/cuai-relay-backend192.zip --sha256 EXPECTED_SHA256
```

首次部署显式传入 `--archive` 和 `--sha256`。哈希校验确认 ZIP 字节与发布方提供的值一致。只准备配置时用 `prepare`，后台健康后检查同步接口。

默认入口为部署主机的 `127.0.0.1:8080`。远程临时管理可以使用：

```sh
ssh -L 8080:127.0.0.1:8080 user@server
```

公网域名使用发行包 `deploy/Caddyfile.example` 配置主机 HTTPS 反向代理，替换域名并匹配实际端口。检查已有配置，只修改本站对应部分，不开放数据库、Redis 或出口代理端口。

发行包中的预编译程序及 Docker Engine 运行平台为 Linux amd64。CUAI backend192 是应用源码版本。构建需要镜像仓库和 Alpine 软件源。外部支付、验证码服务、对象存储及其他供应商 OAuth 不在默认容器出口范围内。

首次启动后在目标主机验证建库、站点健康和模型转发。转发目的地始终为 CUAI 公开网关。

重复执行保留原 `.env` 和同一 Compose 项目。`status` 只检查当前项目。换包升级、迁移和重置不通过重复运行部署命令执行。

手工部署的本站也可以直接同步。将 `--target` 指向包含私有 `.env` 的安装目录，配置 `ADMIN_EMAIL`、`ADMIN_PASSWORD` 和 `BIND_HOST`、`PORT`。提供 `CUAI_LOCAL_URL` 时可以省略后两项。管理登录地址使用 HTTPS，或使用本机回环 HTTP。本站管理员的无人值守登录若要求 MFA，当前脚本会明确报错。启用定制控制台密码登录时，本站另需配置实际的浏览器来源。
