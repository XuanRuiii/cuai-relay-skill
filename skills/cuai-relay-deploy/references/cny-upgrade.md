# 旧站人民币升级

适用于经审查的 CUAI Relay 2.2.0 → 2.3.0-cny1。新装空库直接使用人民币，不运行此迁移。维护方不能登录下游服务器；这些步骤由站主或站主授权的执行者在部署主机完成。

## 准备运行包

安装 Skill v1.5.0，用 `deploy.py prepare` 将绑定的运行包准备到一个新的临时目录。此步骤只下载、验证和解包，不启动新站；不要把新目录的 `.env` 或安装标记复制到旧站。

```sh
python3 <skill-dir>/scripts/deploy.py prepare \
  --target /opt/cuai-relay-cny-package \
  --admin-email owner@example.com
```

保存旧站安装目录、`.env`、`.cuai-install.json`、号池选择文件、`.cuai-*` 私有授权/会话/同步状态，以及原程序和 Compose 文件。保持文件私有。记录旧 `.cuai-install.json` 的 `project_name` 和 `release_sha256`；后续使用相同 Compose 项目名与原数据卷，避免另起空站。

## 排空、备份和迁移

站主明确确认 `conversion_rate`：一个旧 USD 账本单位对应多少个 CNY 单位。它取决于本站原充值与余额口径，工具没有默认汇率。7.3 是 CUAI 主站的旧口径，不能自动用于其他站点。

暂时关闭本站新请求、支付和后台写入入口，让在途请求、支付履约和批处理完成，再停本站应用与同步器。数据库与 Redis 保持运行。使用旧 Compose 项目和已有连接配置制作完整 PostgreSQL 备份，确认备份可读取，并保存备份标识。

新包根目录 `upgrade/README.md` 给出了三个 `psql` 入口及独立复核的完整命令。按该文档先运行 `01-prepare.psql`，再运行 `02-migrate.psql`，显式传入精确数据库名、已确认汇率和备份标识。Docker 安装可将整个 `upgrade` 目录复制进现有 PostgreSQL 容器，再在该目录运行 `psql`，以便相对 `\ir` 路径正确解析。保留现有数据库、用户名和密码配置。

每条命令必须退出 0，事务内逐表核验通过，并输出 `phase=converted`、`ledger_currency=CNY`、`ledger_epoch=cny-v1`。关键字段缺失、两步之间发生写入、汇率变化或重复迁移都会拒绝。先处理具体失败，不跳过核验或只改币种标记。

## 更换程序并恢复

将已验证新包的程序、源码、`Dockerfile`、`compose.yaml`、`egress` 及 `upgrade` 等发行文件更新到原安装目录。保留原 `.env`、`.cuai-*` 文件、号池选择和全部持久数据；不运行 `down -v`，不复制临时包的新私有配置，不改变 Compose 项目名。

用原项目名、原 `.env` 和更新后的 Compose 文件构建并启动 `relay`、`egress`。CNY 程序会在开始迁移和后台写入前拒绝未转换的非空 USD 库。确认：

- `/health` 正常，已登录 `/api/v2/relay/status` 返回 `cuai_only=true`、`ledger_currency=CNY`、`ledger_epoch=cny-v1`。
- 本站余额、额度、历史费用和原售价按冻结汇率保留价值；倍率、Token、模型映射和原人民币实付不变。
- 网页金额为人民币，普通/流式调用扣费、充值和重复支付回调正常；站主自主售价和启停保持。

验收后在原 `.cuai-install.json` 只更新 `release_sha256` 为 Skill 绑定的新包摘要，并保留原 `project_name`。然后使用新版脚本：

```sh
python3 <skill-dir>/scripts/sync.py once --target /opt/cuai-relay
python3 <skill-dir>/scripts/sync.py install-service --target /opt/cuai-relay
```

核对同步结果和服务 `active: true` 后恢复公开业务。主站尚未提供人民币接口时保持同步停止，不能把 USD 响应改标签导入。原授权可复用，管理员协议与 MFA 由站主本人完成。

主站人民币报价与实扣接口要求显式的单个 `currency=CNY` 参数。旧 USD 同步器不发送该参数，接口会返回 HTTP 426 并提示升级；不要忽略该错误或把人民币结果改标美元。同步停止会保留最后有效的本站配置，不会替站主迁移余额、调整手工价或升级运行中的程序。主站切换后，旧同步器不能继续接收号池、目录与价格更新。

迁移时，原 USD 手工售价按站主冻结汇率转换为 CNY，保留对应价值；销售、展示及采购倍率保持原值。后续 `manual` 仍保留本站售价，只有 `follow_cuai_reference` 才跟随 CUAI 人民币参考价。供应商原币报价和证据保持原币种，不能随本站账本切换改标 CNY。

## 回滚范围

只有转换后尚未启动应用或同步器、尚未产生任何新交易时，才按 `upgrade/README.md` 执行 `03-rollback.psql`，通过完整快照核验后恢复原 USD 程序。开放后已有新交易时不能直接换回 USD 程序或恢复旧备份；应保留新交易并处理具体故障。
