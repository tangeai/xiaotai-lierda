# 利尔达 TiRTC 接入与调试技能

V1.0.0 面向使用利尔达模组接入小钛和 TiRTC 的开发者。技能为 Agent 提供按原理图适配、参考源码定位、构建、应用区下载、串口诊断和业务验收的流程。将完整的 `lierda-tirtc-product` 目录安装到所用 Agent 的技能目录，在客户工程任务中调用 `$lierda-tirtc-product`。[技能入口](SKILL.md)

## 从原理图接入

准备模组完整型号、板版次、相关原理图页、需求、SDK 和底包。已有工程或固件时补版本和构建入口。按实装选择板级配置，再逐项接入联网、绑定、AI 语音、设备和微信通话、多人对讲或实时查看。先明确输入、协议和媒体方向，再核对业务动作、接通、异常退出与重新进入。[硬件与 SDK](references/01-hardware-sdk.md) · [业务接入](references/02-tirtc-ui.md) · [构建示例](references/10-xiaotai-openkit.md)

## 烧录、读日志和定位

| 平台 | 工作流 |
| --- | --- |
| EC718PM Lite 和 PM Pro | 依据 F6D_D 1.7.0 和具体产品分区执行应用区更新。PM Pro 全量初始化和外置资源安装走发布方配套流程。[PM 流程](references/12-pm-device-workflow.md) |
| EC718HM Pro | 依据 F9D_D 1.7.0 核对应用区、写入、读回与运行版本。[HM 流程](references/11-f9-device-workflow.md) |
| 同系列其他板卡 | 先独立核对引脚、工具链、底包和分区。按已验证的 SDK 与厂商工具接入。[构建与烧录](references/03-build-flash.md) |

实际原厂 CLI 烧录需要 Windows、驱动、Python 3.10+、pyserial 及匹配的固件。默认部署命令先在电脑上检查包，真机操作使用已授权的范围。用对应应用日志查启动、网络、绑定、AI、媒体和资源。有真实对端和测试入口时做端到端验收，缺板卡、夹具或证据的用例保留未测状态。[故障定位](references/08-source-diagnostics.md) · [功能测试](references/07-full-test.md)

固件与厂商工具在本地任务目录从上游获取并校验。只共享查验过的脱敏证据。技能说明、模板和原创脚本使用 MIT 许可证。[许可](LICENSE)
