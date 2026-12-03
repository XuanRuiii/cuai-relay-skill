# CUAI Relay Sync 服务端补丁

`cuai-relay-sync.patch` 增加按采购账号授权的同步接口和下游报价导入接口。

补丁基线为已发布的 `cuai-relay-bound-2.0.0-comments1` 中的后端源码，即 backend191。对 CUAI 当前生产源码应用前，先核对当前版本并运行 `git apply --check`。生产版有其他新功能时，将本补丁合入当前版本，不能拿旧基线的整包程序覆盖这些功能。

```sh
cd /path/to/current/backend
git apply --check /path/to/cuai-relay-sync.patch
git apply /path/to/cuai-relay-sync.patch
go test -tags unit ./internal/handler ./internal/service ./internal/server ./internal/server/routes \
  -run '^Test(CUAIRelay|CUAIGroupPricing|KeyBilling|GatewayKeyBilling)' -count=1
```

新建迁移 `280_cuai_relay_authorizations.sql` 由项目现有迁移器执行，包含安装授权和安装所属 Key 的映射。若当前源码已有同号迁移，应在发布前解决编号冲突。

同一账号只允许一个同名的有效安装授权；撤销后可以重新使用该安装名生成新凭据。旧授权不会恢复，原模型 Key 仍由账号独立管理。

接口说明见技能目录的 `references/sync-api.md`。授权管理要求本人登录；长期同步使用专用 Token；本地价卡写入要求本站管理员身份。Key 创建复用已有 Ent 事务入口，Key 和映射一起提交或回滚。

发布需两端配套：CUAI 主站开放目录/Key 接口，下游升级到包含报价导入接口的发行版。源码和测试已交付不等于这两个环境已经上线。
