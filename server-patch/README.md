# CUAI Relay 补丁

## 2.2.0 公开能力消费者补丁

`relay-2.2.0-public-capabilities.patch` 基于正式运行包 2.2.0 内的后端源码，补齐公开能力快照中的 `persistent` 档位、最大输出 Token 交集，以及两条 Codex 目录生成路径的输出上限。它只处理能力目录，不等于新增型号的请求协议适配，也不把 `ultra` 改成 API 推理档位。

在解包根目录应用后，从 `backend` 运行：

```sh
go test -tags unit ./internal/service -run 'Test(CUAIRelayCapabilityConsumer|BuildCodexModelsManifestForGroup.*Metadata|CompleteAPIKeyCodexModelsManifestForClient)' -count=1
```

测试默认使用合成公开能力；设置 `CUAI_RELAY_TEST_EXTRA` 可传入同步器生成的账号 `extra` JSON，验证实际跨语言产物。这是旧 2.2.0 的源码补丁归档；当前配套的 2.3.0-cny1 已包含这些消费者修正。安装 Skill 不会将补丁自动应用或替换任何下游正在运行的服务，旧站仍需按人民币升级步骤换包。

## v1 历史补丁

本目录归档 `v1.1.0-rc3` 及此前预览使用的服务端补丁。旧补丁的 v1 目录包含采购价。`v1.1.0-rc4` Skill 使用 v2 公开目录、按选中池签发 Key 和逐笔实扣接口。上线维护者请按 [当前主站配置](../skills/cuai-relay-deploy/references/cuai-main.md) 核验 v2 后端。
