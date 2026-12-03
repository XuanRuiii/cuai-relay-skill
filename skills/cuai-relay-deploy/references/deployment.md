# 部署说明

新站使用来源和预期 SHA-256 已确认的 backend192 下游发行包。先在部署主机检查 Docker，再用该 ZIP 配置新目录：

```sh
python3 <skill-dir>/scripts/deploy.py doctor
python3 <skill-dir>/scripts/deploy.py deploy \
  --target /opt/cuai-relay --admin-email owner@example.com \
  --archive /private/cuai-relay-backend192.zip --sha256 EXPECTED_SHA256
```

获取预期 SHA-256 时使用发行方提供的可信校验值。旧发布记录 `release.json` 仅供明确要求的[旧版单次接入](onboarding.md)使用。只准备配置时用 `prepare`。后台健康后再检查同步接口。

默认入口为部署主机的 `127.0.0.1:8080`。远程临时管理可以使用：

```sh
ssh -L 8080:127.0.0.1:8080 user@server
```

公网域名使用发行包 `deploy/Caddyfile.example` 配置主机 HTTPS 反向代理，替换域名并匹配实际端口。检查已有配置，只修改本站对应部分，不开放数据库、Redis 或出口代理端口。

发行包中的预编译程序及 Docker Engine 运行平台为 Linux amd64。CUAI backend192 是应用源码版本。构建需要镜像仓库和 Alpine 软件源。外部支付、验证码服务、对象存储及其他供应商 OAuth 不在默认容器出口范围内。

原发行包保留编译、地址边界和局部启动的验证记录，未完成 Docker 首次建库与真实 CUAI 模型调用验证。技能的模拟测试不能替代目标主机的实际验收。

重复执行保留原 `.env` 和同一 Compose 项目。`status` 只检查当前项目。换包升级、迁移和重置不通过重复运行部署命令执行。

手工部署的本站也可以直接同步。将 `--target` 指向包含私有 `.env` 的安装目录，配置 `ADMIN_EMAIL`、`ADMIN_PASSWORD` 和 `BIND_HOST`、`PORT`。提供 `CUAI_LOCAL_URL` 时可以省略后两项。本站管理员的无人值守登录若要求 MFA，当前脚本会明确报错。启用定制控制台密码登录时，本站另需配置实际的浏览器来源。
