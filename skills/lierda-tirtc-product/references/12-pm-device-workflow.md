# EC718PM Lite 与 PM Pro 应用区下载和诊断

先核对实际板型。两款都用 NT26F6D0、F6D_D 1.7.0 底包，文件系统位置不同。下面的自动流程用于已运行且布局相符的板。首次整片初始化、底包迁移或 PM Pro 外置资源安装按板型流程处理，并核实写入范围以及是否会清除绑定或设置。[公开产品与工具配置](10-xiaotai-openkit.md)

| 板型 | 现有布局已匹配时的自动更新 | 首次安装或资源变化 |
| --- | --- | --- |
| EC718PM Lite | `deploy --product lite` 接收带底包的四镜像固件。应用区 `0x002A6000` 至 `0x00371000`，不含结束地址。 | 使用 [上游 Lite 说明](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718PM-Lite/README.md) 与对应的原厂底包和分区。 |
| EC718PM Pro 语音版 | `deploy --product pro` 接收正式四镜像 `_pro_app.binpkg`。应用区 `0x002A6000` 至 `0x003BC000`，不含结束地址。已有匹配的外置资源才做应用区更新。 | 用小钛网页烧录官方完整五镜像包，或按原厂两步安装使用同版资源安装器和正式应用。先看到 `[assets14] INSTALL_OK`，再烧正式应用，启动后检查 `[assets14] LOAD_OK`。[官方安装流程](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/firmware/pro/README.md) |

## 下载与执行

以下在 Windows 从技能目录运行。需要 Python 3.10+、pyserial 3.5 和设备驱动。工作目录用新建的短英文路径，与源码和技能目录分开。已有 4.1.21 或 4.1.23 的原厂 CLI 时，可直接设置 `$cli`。连接多块板时，从 `flash_windows.py ports --show-usb-identity` 在本机选目标物理位置，再对所有操作加 `--usb-location`，端口号随模式变化。

```powershell
$task = 'C:/dev/pm-job'
python -B scripts/pm_board.py tools --work-dir "$task/vendor"
$cli = "$task/vendor/cli"
python -B scripts/pm_board.py identify --work-dir "$task/identify"
python -B scripts/pm_board.py fetch --product lite --work-dir "$task/firmware"
$pkg = "$task/firmware/2026_11_21_16_05_10_lite.binpkg"
python -B scripts/pm_board.py deploy --product lite --package "$pkg" --tool-dir "$cli" --work-dir "$task/plan"
```

`tools` 核对厂商下载内容，可用 `--archive` 读取匹配的官方 ZIP。离线已有同版参考固件时，给 `fetch` 加 `--from-package`。下载当前公开 PM Pro 完整包用 `fetch --product pro`，从[官方安装流程](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/firmware/pro/README.md)进入网页烧录。要用 CLI 更新已初始化的 Pro，按[官方构建说明](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718PM-Pro/docs/构建与固件.md)取得同版的四镜像正式应用包，将命令改为 `--product pro`，`$pkg` 指向该包。自动应用区流程拒绝完整五镜像包及已识别的资源安装程序。

默认 `deploy` 仅校验包和原厂工具生成的离线计划。用户已明确授权更新该设备的应用区后，以原授权说明设置 `$request`，再执行对应命令。

```powershell
python -B scripts/pm_board.py deploy --product lite --package "$pkg" --tool-dir "$cli" --work-dir "$task/apply" --execute --user-request "$request"
```

执行时在同一个 AT 端口读取 `AT+CGMR`，确认 F6D_D 1.7.0 后发出一次复位，等待同一 USB 位置的 QDLoader。进入下载后读取并校验 BL/AP/CP 和板上 `app0` 文件系统信息。逐一匹配后才擦写应用区。写完读回应用 SHA-256，再重启、核对应用版本和采日志。任何一步无法定位目标或验明确切布局时停止，按 `result.json` 标注阶段查原因。设备已处于下载模式时，先恢复正常运行，或用[低层计划](06-windows-portable-flash.md)按原厂资料核对目标设备。

## 读日志与定位

```powershell
python -B scripts/pm_board.py logs --work-dir "$task/log-01" --channel at --seconds 60
```

先看 `capture/summary.json` 的计数与下一步检查，再定位 `capture/board.log` 中对应时间段。检查本板实际日志路由并选 `at`、`uart` 或 `log`。厂商二进制日志需原厂解析器。默认下载结束后再打开日志口，可能错过上电初期。若要查开机故障或资源加载，先在独立应用日志 UART 开始采集，再按已授权的方式重启。没有看到标记时记录为未观测到。

- **Lite** 从 `[BOOT]`、`[OLED]` 和 `[AI-LATENCY]` 找启动、OLED 以及 AI 首个音频提交。要拆 AI 的凭证、连接和首声，使用 [Lite 的会话分析规则](../assets/lite-log-patterns.example.json)。
- **PM Pro** 从 `[BOOT45]` 和 `[assets14]` 区分正式应用启动、资源安装与资源读取。安装器和正式应用可能报告相同的 `appVpro_release`。只有观察到正确的安装或加载事件，才能确认对应资源阶段。应用成功读回及版本一致只确认已刷入且启动的是指定映像。
- 对接网络、绑定和音频时，以同一次复现的脱敏应用日志为准。对照[源码诊断索引](08-source-diagnostics.md)检查活动项目及回调。公开交流只使用脱敏的事件与计数，原始串口和设备身份留在任务目录。

Lite 和 Pro 的安全范围来自固定公开源和固件头。[Lite 固件校验清单](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/firmware/lite/SHA256SUMS.txt) · [PM Pro 固件校验清单](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/firmware/pro/SHA256SUMS.txt) · [PM Pro 分区生成逻辑](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718PM-Pro/resource_store/package_factory.py)
