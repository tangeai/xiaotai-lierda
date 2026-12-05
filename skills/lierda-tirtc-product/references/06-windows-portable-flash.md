# Windows 原厂 CLI 应用区下载

NT26F6D0／F6D_D 和 NT26F9D0／F9D_D 的 1.7.0 应用区有各自的四镜像布局。**优先使用 [PM 自动流程](12-pm-device-workflow.md) 和 [HM 自动流程](11-f9-device-workflow.md)**，它们会核对底包、追踪下载口并验证启动版本。以下以 PM Lite 为例说明低层计划，PM Pro 使用独立的分区配置。其他模组先按[构建与烧录](03-build-flash.md)核对分区及工具；只读串口采集可单独使用。

## 准备原厂工具和目标档案

从客户的原厂交付渠道取得 FlashToolCLI 4.1.21 及其配套产品资源、适用的 USB 驱动。运营者在本地保管这些文件。公开技能中的 `assets/vendor/manifest.json` 提供版本和校验值。准备阶段从含 `FlashToolCLI.exe`、`fcelf.exe`、`PrMgrCfg.json`、`logging.conf` 和 `product_sets/` 的原厂目录读取清单列出的运行文件，逐个校验并复制到新的任务目录。也可使用与清单整包 SHA256 完全匹配的既有离线 ZIP。如果工具发行版不同，选择匹配的原厂流程，保留校验。

使用 Windows 和 Python 3.10 或以上版本。选择已安装 pyserial 的 Python，或提供原版 pyserial 3.5 wheel 的本地目录。下例从技能根目录运行，变量指向操作者自己的目录；工作目录须在工程和技能目录之外，路径使用短英文字符。

```powershell
$taskDir = Read-Host "外部任务目录的绝对路径"
$cliDir = Read-Host "包含 FlashToolCLI.exe 的原厂目录"
$wheelDir = Read-Host "包含 pyserial wheel 的目录（仅需离线安装时填写）"
python scripts/setup_windows.py --wheel-dir "$wheelDir" --verify-only
python scripts/setup_windows.py --wheel-dir "$wheelDir" --venv "$taskDir/python-env"
```

已有 pyserial 时可以跳过 wheel 和安装步骤。新建环境后，后续命令用该环境输出的 Python 路径执行。端口能正常枚举时可沿用现有驱动。

```powershell
python scripts/flash_windows.py ports
```

默认清单用于查看端口和 VID/PID。仅在客户本机需要核对 USB 位置或序列号时运行 `python scripts/flash_windows.py ports --show-usb-identity`。用于目标核验的完整清单、写入计划和执行记录均保留在本地。

将 `assets/board-profile.template.json` 复制到本次任务目录，按实物填写。板卡和布局与 `assets/flash-layouts/f6d_d-sdk-1.7.0.json` 匹配时可使用其中的分区依据。每次核对以下项目。

| 档案项 | 如何取值 |
| --- | --- |
| `board_id`、`target.modem`、`target.modempkg` | 本次板卡别名、实际模组、正在使用的底包 |
| `target.partition_evidence`、`flash.expected_images`、`flash.application` | 分区依据、标准包四个镜像的 LNA 地址和容量、前三个底包镜像的独立摘要、应用物理地址和擦除容量 |
| `flash.port`、`flash.target_identity`、`flash.identity_evidence` | 当前板已核实的下载口、USB 身份及枚举证据。仅做离线展开可暂缺下载口，真机操作前应填齐并重新生成计划 |

## 离线展开

```powershell
python scripts/flash_windows.py prepare --tool-dir "$cliDir" --package "$taskDir/firmware.binpkg" --profile "$taskDir/board-profile.json" --work-dir "$taskDir/flash-001"
```

已有清单匹配的离线 ZIP 时，将 `--tool-dir "$cliDir"` 替换为 `--tool-archive <本地归档路径>`。脚本只在本机运行原厂 `pkg2img`，要求容器含 BL、AP、CP 和一个应用镜像。PM Pro 要在档案的 `target.variant` 设为 `pro`，并用 `assets/flash-layouts/f6d_d-pro-sdk-1.7.0.json` 的应用区与镜像容量。它复核镜像摘要、目标产品、`pkgflx0` 的物理范围，以及原厂重新生成配置后选中的端口，产出 `plan.json`。离线检查成功表示可以审查这份计划。

## 目标与执行

先核对计划中的应用物理地址、容量、操作范围和目标身份。

```powershell
python scripts/flash_windows.py run --plan "$taskDir/flash-001/plan.json"
```

用户对本次设备和操作已明确授权后，在任务目录生成授权记录。字段逐项取自本次计划，`plan_sha256` 取计划内的规范 JSON 摘要。

```json
{
  "operation": "flash_application",
  "user_request": "<本次已授权的操作范围>",
  "plan_sha256": "<计划内摘要>",
  "board_id": "<目标板别名>",
  "port": "<下载口>",
  "target_identity": {"usb_location": "<计划内位置>", "usb_vid": 6097, "usb_pid": 1}
}
```

该封装的自动进下载仅适用于已核实的该型号 USB 配置。核对 AT 接口 VID `0x3505` 和唯一物理位置。自动入口先读取该位置的 `Lierda At Port` 的 `AT+CGMR`，核对底包与 SDK。确认后以 115200 波特率发送一次 `AT+ECRST=delay,599` 和 CRLF，等待同位置且与计划一致的 QDLoader 下载口（VID `0x17D1`，PID `0x0001`）。下载口已就绪则直接按计划处理。先预览，再按实际授权执行。

```powershell
python scripts/auto_enter_flash.py --plan "$taskDir/flash-001/plan.json" --authorization "$taskDir/authorization.json" --output-dir "$taskDir/entry-preview"
python scripts/auto_enter_flash.py --plan "$taskDir/flash-001/plan.json" --authorization "$taskDir/authorization.json" --output-dir "$taskDir/entry-run" --execute
```

输出目录应取已准备计划目录的全新兄弟目录。也可在已核实的下载状态执行 `flash_windows.py run --plan … --authorization … --execute`。原厂阶段依次为 `probe` → 读回底包与应用头 → `flasherase <应用物理地址> <应用容量> --stor_type ap_flash` → `burnbatch --imglist pkgflx0` → 读回新应用校验 SHA-256 → `sysreset`。每阶段检查退出码和成功标记。端口变化、身份有歧义或阶段超时，保留现场并重新核对。开始擦写后失败时应核查 Flash 状态及恢复方法。

## 验收

重新枚举并打开应用日志口，核对板卡、固件、复位原因和业务功能。CLI 结束只支持记录 `flashed_not_verified`。原厂输出、本机目录、端口身份及授权记录留在该客户的本地任务目录，公开说明使用抽查后的脱敏结论。
