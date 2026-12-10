# 旧站迁移

当前接入使用 [授权与同步](sync-api.md) 的账号级自动发现。升级已有站点前，记录原号池与本站分组、连接、费率和停用状态的映射。已有 `enabled` 配置继续只同步原来选中的池，不因升级扩大范围。需要自动接入未来新池时，将配置改为 `{"mode":"all_authorized","excluded":[],"price_modes":{}}`，保留原 `price_modes` 内容。旧映射只含内部数字 ID 时需要先明确迁移，脚本会暂停以保留已有售价和流量状态。保留历史账单与已售客户配置。

旧版 `onboard.py` 入口已停用；自动建 Key 统一使用账号级 `sync.py connect` / `once` / `watch`。已有账号授权继续复用，内部授权编号无需人工处理。旧运行包来源复核与部署要求见 [部署说明](deployment.md)。

公开价格同步需要主站 `/api/v2/relay/reference-prices`，以及本站原生管理员 `GET/PATCH /api/v1/admin/relay/group-pricing` 和 `PATCH /api/v1/admin/relay/group-routing`。升级前核对运行包具备这些接口。新池默认 `manual`；已有映射保留原模式、价卡和倍率。站主明确选择 `follow_cuai_reference` 后，该池才开始跟随公开价格。旧同步版本如果曾自动停用某个池或连接，升级后由站主核对并手动重新启用。

更新后执行 `sync.py once` 验证同步结果，再执行 `sync.py install-service` 更新并重启同步服务。它只更新同步脚本，保留现有数据库、模型转发容器和私有凭据。无 systemd 的部署需更新原监督程序使用的脚本。

升级时仅自动更新本工具生成且归属同一安装目录的服务，支持旧服务缺少 `CUAI_LOCAL_URL`、Python 路径变化或同步间隔调整。自定义命令、未知附加配置及符号链接会在覆盖运行脚本前被拒绝，不能直接抹掉站主的修改。成功输出包括服务存活状态和运行脚本摘要。

新增/删除号池的逐项排查与失效授权恢复命令见 [授权与同步](sync-api.md#新上线或删除号池没有出现在本站)。Skill 升级、后台脚本升级和切换 `all_authorized` 是不同操作；不要把保留的 `enabled` 固定名单称作自动发现，也不要声称本机 Skill 更新已自动升级远程站点。
