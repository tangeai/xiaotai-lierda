# 利尔达 TiRTC 接入与调试技能

用于利尔达设备接入小钛和 TiRTC。可以从原理图开始适配，也可以从已有工程、固件和可复现现象入手排查。技能包含接入流程、公开源码索引、烧录与串口工具，以及功能验收模板。[技能入口](SKILL.md)

## 从仓库安装

1. 拉取本仓库的 `main`。已检出源码时，可在仓库中运行 `git pull --ff-only` 更新。
2. 将 `skills/lierda-tirtc-product` 整个目录复制到 Agent 的技能目录。以 Codex 为例，目标为用户目录下的 `.codex/skills/lierda-tirtc-product`，复制后应能找到其中的 `SKILL.md`、`references/` 和 `scripts/`。更新时将旧目录移出技能目录，再复制完整的新目录。
3. 打开你的固件工程，在新会话中调用 `$lierda-tirtc-product`。

首次获取源码的命令如下。

```sh
git clone --branch main --depth 1 https://github.com/tangeai/xiaotai-lierda.git
```

## 开发和排障怎么开始

| 我想做什么 | 先提供什么 | 从哪里开始 |
| --- | --- | --- |
| 接入新板或增加功能 | 模组完整型号、板版次、相关原理图页、实装差异、目标功能、SDK 与底包。已有工程时提供本地目录和构建入口 | 确认供电、引脚与外设。选参考产品，按业务流程实施并逐项验证。[硬件与 SDK](references/01-hardware-sdk.md) · [业务接入](references/02-tirtc-ui.md) |
| 构建或更新已有设备 | 板型、当前底包、目标固件以及允许写入的范围 | 核对分区和包结构，默认生成离线计划。实板更新后读回并核对运行版本。[构建与烧录](references/03-build-flash.md) · [公开参考工程](references/10-xiaotai-openkit.md) |
| 定位 AI、通话或画面问题 | 板上版本、复现步骤、预期、发生方向及同次复现的脱敏日志 | 从业务信令追到 SDK 回调、编解码、播放和刷屏，确定最早出现异常的阶段。[故障定位](references/08-source-diagnostics.md) · [音视频分段验证](references/09-av-call-validation.md) |

可以直接这样发起任务。

> 使用 $lierda-tirtc-product。原理图和工程在当前工作区，我要接入 AI 语音和设备互呼。先核对板型、底包和可复用模块，再完成构建和实板验收。

> 使用 $lierda-tirtc-product。微信视频接通后只有一端声音断续。按这次复现的串口日志，定位缺口在接收、解码还是播放，并给出最小修改和复测结果。

## 支持的烧录路径

| 板型 | 应用区自动更新 | 操作说明 |
| --- | --- | --- |
| EC718PM Lite | NT26F6D0／F6D_D 1.7.0，已初始化且分区匹配 | [PM 流程](references/12-pm-device-workflow.md) |
| EC718PM Pro | NT26F6D0／F6D_D 1.7.0，Pro 分区和外置资源已匹配。全量初始化或外置资源更新用配套固件流程 | [PM Pro 资源与应用](references/12-pm-device-workflow.md) |
| EC718HM Pro | NT26F9D0／F9D_D 1.7.0，已初始化且分区匹配 | [HM 流程](references/11-f9-device-workflow.md) |
| 其他利尔达板型 | 先核实实物、工具链、底包和分区，使用对应厂商工具 | [构建与烧录](references/03-build-flash.md) |

原厂 CLI 烧录需要 Windows、设备驱动、Python 3.10+、pyserial 和匹配的固件。按板型指南下载并校验厂商工具和公开参考固件，再按授权执行写入。较早的启动故障可用独立日志 UART 先开始采集，再重启复现。[Windows 下载工具](references/06-windows-portable-flash.md) · [串口和性能诊断](references/04-test-performance.md)

## 验收和证据

按板卡实际能力验收联网、绑定、AI、微信和设备通话、多人对讲及网页实时查看。语音、双向视频和网页视频分别记录结果。USB 串口可以提供回调、队列和刷屏证据，实际听感与画面还需在真实设备和对端确认。缺少对端、夹具或日志的用例保留未测状态。[全功能测试](references/07-full-test.md) · [验收模板](assets/test-matrix.template.md)

原始日志、抓包以及客户资料保留在本地任务目录。公开交流只共享查验过的脱敏证据。技能说明、模板和原创脚本采用 MIT 许可证。[许可](LICENSE)
