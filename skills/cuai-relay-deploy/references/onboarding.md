# 旧站迁移

当前接入使用 [授权与同步](sync-api.md) 的显式选择。升级已有站点前，记录原号池与本站分组、连接、费率和停用状态的映射。在新目录中逐一对应稳定的 `svc_` 公开号池 ID，再把站主选中的池配置到 v2。旧映射只含内部数字 ID 时需要先明确迁移，脚本会暂停以保留已有售价和流量状态。保留历史账单与已售客户配置。

旧版 `onboard.py` 全量建 Key 的入口已停用。旧运行包来源复核与部署要求见 [部署说明](deployment.md)。

公开价格同步需要主站 `/api/v2/relay/reference-prices`，以及本站原生管理员 `GET/PATCH /api/v1/admin/relay/group-pricing` 和 `PATCH /api/v1/admin/relay/group-routing`。升级前核对运行包具备这些接口。已有映射默认 `manual`，升级会保留本站价卡和倍率。站主明确选择 `follow_cuai_reference` 后，该池才开始跟随公开价格。旧同步版本如果曾自动停用某个池或连接，升级后由站主核对并手动重新启用。
