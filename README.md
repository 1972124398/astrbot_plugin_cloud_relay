# 云中继

云中继从同一个 HTTPS 服务收发跨设备事件。其他设备上的 Codex 可用 Codex Bridge 附带的汇报程序发来进度和结果。AstrBot 按主题把事件交给相应插件处理。

[云端中继程序](https://github.com/1972124398/astrbot-cloud-relay) · [Codex Bridge](https://github.com/1972124398/astrbot_plugin_codex_bridge)

## 首次接入

1. 在目标 AstrBot 4.29.4+ 的插件页从 ZIP 安装「云中继」，并将 Codex Bridge 更新到 2.8.0 或更高版本。
2. 在云服务器用下面的命令为同一个收件箱分别发放 AstrBot 收件凭据和远程 Codex 发布凭据。每台远程设备发放不同的发布凭据，使用自己的名称。

   ```bash
   cd /opt/astrbot-cloud-relay
   sudo .venv/bin/python server.py add-client astrbot-main astrbot-main --consume
   sudo .venv/bin/python server.py add-client codex-laptop astrbot-main --topic codex.report
   ```

3. 在「云中继」配置填写实际 HTTPS 入口，例如 `https://relay.example.com/cloud-relay`，在 `consumer_key` 填第一条发放命令的输出。Codex 使用路由 `codex.report astrbot_plugin_codex_bridge`。在 AstrBot 管理员私聊发送 `/codex_bind` 绑定接收会话。
4. 在远程 Codex 与 Codex App 相同的账户下安装 Codex Bridge 的 Python 依赖，按随包的 `docs/CLOUD_RELAY.md` 启动 `cloud_reporter.py`，该设备的凭据使用第二条发放命令的输出。先发送一条测试汇报，确认 AstrBot 收到了来自远程设备的后台事件。

同机 Codex 默认照常走本地。需要把同机汇报也复制到云端时，为它单独发放发布凭据，并在 Codex Bridge 配置 `cloud_relay_url` 与 `cloud_relay_key`。如果同一个 AstrBot 也消费该收件箱，把同机发布凭据的名称加入「云中继」的 `ignore_sources`，同机汇报只处理一次。

如需多个 AstrBot 独立收件，分别为它们建立收件箱并发放凭据。单个收件箱由一个 AstrBot 负责消费。

## 接入其他插件

路由列表每项填写 `主题 插件名 [AstrBot 会话]`。主题与发布凭据上允许的主题对应。DeepSeek Harness 的路由可以设为 `deepseek.report astrbot_plugin_deepseek_harness`，由对应插件实现 `receive_cloud_event`。

```python
async def receive_cloud_event(self, event, session):
    # 根据本插件的业务规则校验、去重并接收。
    return await self.accept_report(event["source"], event["event_id"], event["payload"], session)
```

返回真值后云中继会确认投递。返回假值、抛出异常、缺少路由或目标插件停用时，消息留在云端等待重试。处理方可用 `source` 与 `event_id` 幂等化实际业务动作。收件插件在本地保存投递回执，初次入队与回执落盘之间进程退出时仍可能重放。

其他插件也可以通过 AstrBot 插件注册表查找 `astrbot_plugin_cloud_relay`，调用实例的 `await publish_cloud_event(topic, event_id, payload)`。需在云中继配置独立的 `publisher_key`。外部设备也可以直接使用服务端的 HTTP 协议。

## 许可证

采用 [0BSD](LICENSE)。
