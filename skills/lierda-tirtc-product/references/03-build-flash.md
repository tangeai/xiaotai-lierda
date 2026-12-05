# 构建、烧录与启动闭环

适用：新板首次构建、应用升级、资源安装、SDK／底包迁移和可复现故障包。先确认板级档案，不能只根据一个.binpkg文件名决定下载方式。

## 1. 开始前保存什么

记录源码根目录、`git status --short`、当前commit／分支、SDK固定commit、工具链版本、底包ELF／BIN／库摘要、TiRTC和TGTRP实际构建版本。未提交的用户修改要保留；实验分支／工作树和备份放在用户指定或工程外目录。

将技能中的 `assets/board-profile.template.json` 复制到客户的独立任务目录，建立板级档案。至少填入：board_id／revision、模组／底包、已验证分区、SDK／TiRTC身份、构建argv及输出、下载工具与目标身份、实际擦除范围。未知字段保持null，逐项核实，不把“不知道是否擦除”解释为“保留”。

```powershell
$skillDir = Read-Host "已安装技能目录的绝对路径"
$taskDir = Read-Host "客户任务目录的绝对路径（位于技能目录外）"
Set-Location -LiteralPath $taskDir
$boardctl = Join-Path $skillDir "scripts/boardctl.py"
python "$boardctl" snapshot --profile board-profile.json --output evidence/before.json
```

快照的详细内容保存在客户本地任务目录，控制台只显示摘要。对外引用前另行生成脱敏结果。

`artifacts` 使用本机实际绝对路径，包含底包、TiRTC库、分区与准备烧录的包。snapshot只做记录，不证明文件兼容；`git_status=null`表示未取得Git证据。

## 2. 可重复构建

1. 读原厂Makefile与产品入口，确定`PROJECT`、variant、`MODEM`、`MODEMPKG`、输出目录和工具链。SDK名称相同不代表ABI相同。
2. Windows短英文工作路径；在正确SDK根目录执行。`make.exe不是命令`先检查自带工具和PATH，不修改业务代码解决环境问题。
3. 新板／不同功能组合使用不同的绝对`BUILDDIR`。清理前解析最终目录并确认仅覆盖本次输出；不要默认`cleanall`或删除整个SDK。
4. 将命令拆为argv数组写入`build.argv`；优先自带原生make可执行文件。`build.cwd`为SDK根目录，`path_prefix`可加入本次SDK的msys工具目录。
5. 先检查计划，再执行已授权的构建：

```powershell
python "$boardctl" run build --profile board-profile.json --output evidence/build-plan
python "$boardctl" run build --profile board-profile.json --output evidence/build-run --execute
```

每个输出目录必须是新的。`built_not_validated`只表示命令达到退出／标记条件，还必须完成以下包及功能检查。构建脚本生成`.elf/.map/.bin/.binpkg/comdb.txt`的位置以本次规则为准。

### 必须分清的编译边界

`make all`通常是清应用输出后重编公开代码，再打包预编译底包，不代表重编整个芯片固件。检查函数的提供者、链接跳板、预编译库和最终镜像；只改头文件不一定改机器码。

要验证 UDP 接收邮箱的槽位数，先确认创建邮箱的函数链接到哪份镜像，再对比该镜像的构建配置及摘要。如果实现位于预编译底包，需向原厂取得与目标分区、接口库匹配的构建，验证实际容量和设备行为后再交付。

SDK替换时先比较全套公开头、库、目标ABI、外部依赖和实际BuildInfo。若头文件相同，保持其字节不变；只改必要库及版本摘要，不附带调整音频、日志或自动测试入口。新SDK影响所有使用者，要对已启用业务做相应回归。

## 3. 检查固件与配套资源

```powershell
python "$boardctl" inspect-package firmware.binpkg --output evidence/package.json
```

检查器只支持已核对的利尔达SHA256 binpkg容器：签名、计数、镜像位置／长度／容量、内容摘要和尾部边界。它不会从文件名推断型号，也不会自动认为相同地址属于相同Flash空间。

还需按目标板实际分区核对：各镜像目标地址／容量、BL／AP／CP／应用／资源来源、程序大小、静态RAM、运行时堆与栈预算。缺少目标分区时，只能写“容器校验通过／目标兼容性未核实”。未知包格式应使用匹配的原厂工具，不能套用偏移强行解析。

检查ELF和map：实际链接了哪个SDK／底包接口库、全部请求功能是否真的编入、构建版本字符串、是否混入诊断自动入口。调试符号出现在ELF不等于对应代码进入Flash；资源打包也不等于设备实际可读。

### 按产品核对 UI 资源位置

使用小钛参考工程时，PM Pro 的外置资源安装器与 HM Pro 的内置资源对应不同写入流程，见[分板型安装及板端完成标记](10-xiaotai-openkit.md)。其他板先从构建配置确认资源位于应用还是外置 Flash，再核对工具的实际写入范围。

## 4. 发现真实下载接口

交付文档在已有烧录章节优先列出该产品正式支持的网页烧录入口，使用实际产品标识打开对应页面并核对固件清单。保留原厂工具作为备用。离线自动化可使用客户提供的原厂软件，见[Windows 应用区下载](06-windows-portable-flash.md)。其他板型先查对应的原厂工具及分区。

- 先枚举USB端口及VID／PID／serial_number／location，区分应用日志口、底层EPAT口、AT口与下载口。
- 按板卡文档核对日志口、控制口和下载口。串口号每次按实际枚举填写。
- 用实际安装的原厂CLI `--help`／版本信息或GUI指导核实参数。未核实前，不发明`--app-only`、分区地址或自动进BOOT命令。
- 原厂工具若只提供GUI，使用当前可用的计算机操作工具；执行前读取相应工具技能。没有可用GUI工具时，给用户明确的点选／BOOT步骤，继续完成其他校验。
- 端口打开失败优先检查被终端／采集器占用、枚举变化、驱动和下载模式。`com open fail`不能直接归为固件包错误。

原厂帮助、执行文件hash、明确的argv、端口与板卡对应证据保存到本次记录。高层设备ID、应用日志口与下载模式USB端口之间需要可追溯的映射；两块相同板不能仅靠同一VID/PID区分。

## 5. 烧录计划与执行

Windows应用下载可用 `scripts/flash_windows.py prepare/run` 完成完整分阶段流程，具体参数与授权记录见[便携原厂CLI](06-windows-portable-flash.md)。下述 `boardctl.py run flash` 仍用于其他已审核的原生工具单条命令。两者的授权JSON结构不同，应分别按对应工具的计划填写，不混用。

### 标准包不等于全量下载

已核对的FlashToolCLI 4.1.21先执行 `pkg2img`，即使后续只下载应用，也要求包内有bootloader等基础镜像。缺BL的单应用包会在PC展开阶段报 `pkgimg bootloader not exist / pkg2img ret=0x00000002`；包容器检查通过不能证明下载工具兼容。

按原厂构建生成含原BL/AP/CP与应用的标准binpkg，验证底包镜像摘要未变，再执行应用下载。已核对的原厂应用脚本仅擦除指定应用范围并 `burnbatch --imglist pkgflx0`；GUI中的 `full_download.bat` 是另一条全量流程，不能混用。F6D_D的LNA `0x00AA6000`与AP Flash物理地址 `0x002A6000` 不同，擦除地址须与实际分区和工具生成配置交叉核对。

`boardctl.py run flash` 默认只生成计划。填完这些字段后才能执行：

- `tool_path/tool_sha256/tool_help_evidence`：实际CLI、摘要及参数依据。
- `package_path/package_sha256/expected_images`：实际包、摘要、与目标分区匹配的镜像地址／容量数组。
- `port/target_identity/identity_evidence`：下载口及USB serial或物理location，必要时加VID/PID；已有应用设备ID与此USB的关联证据。
- `mode`取`application/full/resource`，`erases_user_data`必须是已核实的布尔值；这只是计划说明，工具不会猜测CLI参数实际含义。
- `success_regex`：该工具真实完成标记。退出码0而没有核实完成含义时不能当作成功。

```powershell
python "$boardctl" run flash --profile board-profile.json --output evidence/flash-plan
```

工具输出`command_sha256`。在用户已经授权该具体设备与操作的前提下，AI可将已有用户请求整理为本次authorization.json；**该文件只是审计记录，不构成新授权**，不能用它扩大用户允许的擦除／烧录范围。

```json
{
  "operation": "flash",
  "board_id": "本次板卡ID",
  "command_sha256": "计划实际输出的摘要",
  "port": "本次真实下载口",
  "target_identity": {"usb_serial_number": "枚举值或改用usb_location"},
  "mode": "application",
  "tool_sha256": "实际工具摘要",
  "package_sha256": "实际包摘要",
  "data_erasure_authorized": false,
  "user_request": "记录本次用户已授权的具体烧录范围"
}
```

执行前关闭自己拥有的串口采集器并等待退出，确认工具和端口可用；不要强杀不明进程或关闭用户其他串口。工具会重新只读枚举USB身份，但不能替代实板与身份映射证据。

```powershell
python "$boardctl" run flash --profile board-profile.json --output evidence/flash-run --execute --authorization authorization.json
```

默认无自动重复、无自动全量擦除、无自动更换端口。若用户尚未授权这次真实设备变更，先完成可审查计划并解释具体操作及数据影响，再请求所缺授权；已有授权不重复询问。

进BOOT需要物理按键时，说明具体BOOT／RESET动作，不把日常KEY0/1/2混称BOOT。自动下载切换失败后重新识别模式，不连续盲试。首次失败先保留日志和设备状态；进一步重试必须有新的诊断依据，不能把app-only失败升级成擦除全片。

超时会尝试终止本次启动的工具及其子进程。此时Flash内容和设备状态未知，须核实进程、端口及下载模式并按原厂恢复流程处理；不能报告为“未写入”或“已回退”。

## 6. 烧录后验证

1. 重新枚举端口，确认板卡USB关联，打开正确应用日志口；需要时同时记录底层口。不要沿用烧录前COM号假定设备相同。
2. 核对固件版本、TiRTC／TGTRP BuildInfo、复位原因及网络／时间／绑定／MQTT事件。启动未完成时，不能把后续失败归为业务接口错误。
3. 主动执行一个最小功能，再做目标矩阵：AI出声／双向音频、通话双方取消和挂断、退出后重入。逐项记录真实结果。
4. `flashed_not_verified`不是产品通过。CLI完成、串口启动、网络上线、业务接通、实际听感分别记录。
5. 电池／USB／外部电源路径、天线、SIM、网络条件、角色／开场白、双板主被叫方向写入测试记录。

烧录与功能失败时保留当前包及上一已验证包的摘要、原始输出和恢复步骤，避免随手重编后失去对应关系。用镜像摘要识别同名构建产物。

## 核对构建依据

在客户提供的 SDK 发行包查分区清单、原厂构建入口和下载工具文档，在产品源码查资源安装逻辑与包类型。将版本和镜像摘要写入该客户的本地档案。变更模组、底包、分区或烧录工具时重新核对。
