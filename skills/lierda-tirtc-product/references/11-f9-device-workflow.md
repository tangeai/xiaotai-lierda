# NT26F9D0 从原理图接入、烧录到串口定位

客户可以从一份标注实装情况的原理图和一块 USB 可连接的板开始。先确认客户要开的功能；其余可从板上读或从公开源取得的材料由执行者准备。以下命令在 Windows 上从已安装的技能目录运行。使用 Python 3.10+，串口操作使用 pyserial 3.5，Windows 驱动见[利尔达烧录教程](https://opendocs.lierda.com/docs/CAT.1_Doc_Protal/zh_CN/tools/flash/flash-tool.html)。电脑已能枚举对应运行口和下载口时，沿用已装驱动。

## 先认板，再选固件

1. 追踪模组、USB、外设电源与有效电平、Codec 与功放使能、屏幕与触摸、摄像头时钟和复用脚，把图纸页码记入[硬件档案](01-hardware-sdk.md)。只有实装、板版次或连线确实无法确定时才向客户补问。客户指定的业务需要平台授权时，使用客户自己的绑定流程。
2. 在板正常运行时读版本。脚本选取唯一的利尔达 AT 口；连接多台利尔达设备时，用 `flash_windows.py ports --show-usb-identity` 在本机核对，给命令追加 `--usb-location` 和目标的物理位置。COM 号会随下载或重启变化。
3. 与公开 HM Pro 的电路及装配匹配时，可取得公开参考包验证启动。对自制板先按原理图适配引脚、电源和外设驱动，使用本次构建产物。相同的 NT26F9D0 型号不能证明外围接线一致。

```powershell
$task = 'C:/dev/f9-job'
python -B scripts/f9_board.py identify --work-dir "$task/id-01"
```

此流程适用于已装 **F9D_D / Release_V0107（1.7.0）原生底包**的 NT26F9D0。APP 物理范围从 `0x002C1000` 开始，结束于 `0x00575000`（不含），其后为文件系统。首次整片初始化、跨底包、1.7.1 或其他分区，需要针对该布局的备份、校准数据保护和恢复流程。按[上游 HM 安装说明](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/firmware/hm-pro/README.md)和原厂资料处理；自动应用更新在核验失败时停止。

## 准备公开源码、工具和固件

**改功能或适配自制板。** 在独立的短英文工作目录取得应用工程。新建检出可使用下列命令，已有客户工程先确认其版本、保存本地修改。随后按[HM 构建命令](10-xiaotai-openkit.md)用上游准备脚本获取配套 OpenKit、TiRTC 库，核对后运行 HM Pro 的 `build.bat`。修改板级代码后重新同步、校验、构建。把下面的 `$pkg` 指向这次构建的完整四镜像包，记录包的 SHA-256。

```powershell
git clone https://github.com/tangeai/xiaotai-lierda.git "$task/app"
git -C "$task/app" checkout --detach 9ddeec328c6fc3eb23ee4c1d8435511429525881
```

**使用匹配的参考板。** `fetch` 从固定公开提交取包，校验大小、SHA-256 和包结构后写入任务目录。离线时追加 `--from-package $offlinePkg`，变量指向客户已取得的同一原始包。自制应用包直接用于后续 `deploy --package`。[原始发布及校验清单](https://github.com/tangeai/xiaotai-lierda/tree/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/firmware/hm-pro) · [参考文件摘要与许可](../assets/firmware/NOTICE.md)

```powershell
python -B scripts/f9_board.py fetch --work-dir "$task/firmware"
$pkg = "$task/firmware/2026_12_04_15_45_09_hm_pro.binpkg"
```

**准备原厂 CLI。** `tools` 从利尔达下载官方归档，核对归档和 4.1.23 运行文件的大小与摘要，保存到任务目录。只需准备一次。已有原始归档可追加 `--archive <原厂ZIP路径>`；已有与本技能清单匹配的 4.1.21 或 4.1.23 CLI 目录，可直接赋给 `$cli`。若厂商替换 latest 归档，使用与固定清单匹配的原包或工具目录。[原厂工具入口](https://opendocs.lierda.com/docs/CAT.1_Doc_Protal/zh_CN/tools/flash/flash-tool.html)

```powershell
python -B scripts/f9_board.py tools --work-dir "$task/vendor"
$cli = "$task/vendor/cli"
```

## 应用区更新和启动核验

工作目录使用每次新建的短英文路径，放在技能、工具和源码目录之外。下面第一条只在电脑上用原厂 CLI 展开包、核验底包和分区。客户已授权更新这块板后，第二条执行同一检查并烧录。`--user-request` 取本次客户已经给出的实际指令；执行者可直接沿用已有授权。

```powershell
python -B scripts/f9_board.py deploy --package "$pkg" --tool-dir "$cli" --work-dir "$task/plan-01"
# $request 为当前任务中客户授权更新目标板应用区的原话
python -B scripts/f9_board.py deploy --package "$pkg" --tool-dir "$cli" --work-dir "$task/write-01" --execute --user-request "$request"
```

脚本在同一个 AT 连接读取底包版本并发出一次下载复位，等待同一 USB 位置的 QDLoader。进入下载模式后使用实际枚举的端口生成计划，读回 BL、AP、CP 并与官方底包逐一校验，同时检查已有 APP 的分区头。仅擦除应用区并写 `pkgflx0`，按新 APP 的实际字节数读回核对 SHA-256，随后重启、检查新 APP 的完整运行版本并采集应用日志。原厂工具用 64 KiB 模式时，若读回长度恰为请求长度按 64 KiB 向上对齐的值，仍逐字节核对镜像声明范围的 SHA-256。超出的块尾字节不计入已验证范围；其他尺寸或任何校验失败都会停止流程。已经处于下载模式的板缺少运行态 AT 证据，需要先恢复正常运行，或按[低层计划](06-windows-portable-flash.md)核实目标身份和底包后操作。

| 结果或证据（相对于本次目录） | 可以据此判断 |
| --- | --- |
| `result.json` 中 `offline_plan_verified` | 原厂 CLI 已按 F9 配置解析目标包；设备尚未进入本次烧录 |
| `entry.json` | 运行版本、是否发出复位、在对应 USB 位置观察到哪个下载接口 |
| `target-plan/execution/result.json` | 原厂探测、读回、擦除、写入或复位进行到哪一步。擦除后失败先检查应用区状态 |
| `running_version_verified_logs_captured` | 写后核对通过，板上返回预期运行版本并捕获串口字节。外设与业务继续按实装用例验收 |

## 只读日志和定位

设备已运行时可直接采集一次，默认 30 秒。公开 HM 参考应用可先选 AT 文本口；客户工程须按其日志路由选 `at`、`uart` 或 `log`。二进制诊断通道还需要对应的原厂解析器。

```powershell
python -B scripts/f9_board.py logs --work-dir "$task/log-01" --channel at --seconds 60
```

更新结束后开始的日志采集可能错过早期启动。要查开机故障，可先在已确认的独立应用 UART 录制，再重启复现。优先读 `capture/summary.json`，再回到同次 `capture/board.log` 与 `capture/capture.json` 核对采集时间、字节数和上下文。摘要仅统计可识别的应用标签；没有相应计数时，检查复现时间、日志路由和构建选项。针对联网和绑定，区分网络注册、获得 IP、业务连接、设备授权。针对音视频，区分 SDK 回调、音频队列和驱动提交、视频解码、UI 发布与 LCD 完成。驱动提交数不能证明扬声器实声，板端计数也不能推出对端发送总数。具体步骤见[源码定位](08-source-diagnostics.md)及[音视频分段验证](09-av-call-validation.md)。原始采集、身份和烧录记录均在客户自己的任务目录内保存。

参考固件可由上游取得。技能的原创脚本及说明按根目录 LICENSE 使用。固件内的 SDK、UI、字体和其他组件沿用[上游许可与第三方说明](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/THIRD_PARTY_NOTICES.md)。
