# 小钛 OpenKit 公开参考工程

本页核对的是应用提交 `9ddeec328c6fc3eb23ee4c1d8435511429525881`。下面的产品目录均在 `examples/NT26FxDx_OpenKit/` 下。客户使用其他版本时，在其提交中重查产品入口和配置。客户定制的引脚、外设和业务仍以该板的原理图、构建及实测为准。[上游产品说明](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/README.md)

## 按板型选源码

| 产品目录 | 模组与底包 | 这份正式应用可对照的能力 | 核对构建时看什么 |
| --- | --- | --- | --- |
| `TiRTC-EC718PM-Lite` | NT26F6D0 / F6D_D | 128×64 OLED、三按键、AI、微信和设备语音、多人房间 | `APP_VARIANT=lite`，业务入口在 `src/features/` |
| `TiRTC-EC718PM-Pro` | NT26F6D0 / F6D_D | 320×240 触屏、AI 字幕、语音通话和对讲 | `APP_VARIANT=pro`，`config` 关闭相机。目录中保留了视频源码，正式构建选入的文件见 `tirtc_app.mk` |
| `TiRTC-EC718HM-Pro` | NT26F9D0 / F9D_D | 320×240 触屏、GC032A、微信与设备音视频、网页实时查看和多人语音 | `APP_VARIANT=pro` 加 `BOARD_PROFILE=nt26f9d0_prodisplay`，`config` 启用相机，`tirtc_app.mk` 选入视频实现 |

两个 Pro 共用 `APP_VARIANT=pro`。先看产品的 `build_app.bat` 给出的模组、底包和板型参数，再沿 OpenKit Makefile 找到实际包含的产品配置。排查“Pro 有摄像头却只能语音”时，先比对设备运行的固件及其构建目标。[OpenKit Makefile](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/Makefile) · [PM Pro 构建规则](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718PM-Pro/tirtc_app.mk) · [HM Pro 构建规则](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/tirtc_app.mk)

## 源码改了，怎样确认编进了固件

应用和原厂 SDK 是两个工作目录。三款都配 OpenKit `Release_V0107`（1.7.0），准备脚本核验 SDK 提交 `59f1250c4b8caad4bbf4f74167b7b39c79097f8c`。此快照的 PM 两款随附 TiRTC 2.6.0 mini，HM Pro 单独配套 EC71x ARM GCC 的 2.5.0 mini。已有对应 HM 开发包时，准备命令支持 `--tirtc-sdk-dir` 指向解压目录。[准备脚本](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/tools/setup_sdk.py) · [PM 配套库说明](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718PM-Lite/sdk/README.md) · [HM 构建说明](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/docs/构建与固件.md)

以 HM Pro 为例，在应用仓库根目录执行。若 SDK 位于其他路径，调整第一行。

```powershell
$sdk = '..\CAT1.bis_OpenCPU-sdk'
python tools/setup_sdk.py --product hm-pro --sdk-dir $sdk
if ($LASTEXITCODE -ne 0) { throw 'HM Pro 源码准备失败' }
python tools/setup_sdk.py --product hm-pro --sdk-dir $sdk --check
if ($LASTEXITCODE -ne 0) { throw 'HM Pro 构建输入校验失败' }
Set-Location -LiteralPath $sdk
.\examples\NT26FxDx_OpenKit\TiRTC-EC718HM-Pro\build.bat
```

PM 两款用 `--product pm` 同步和校验，再在 SDK 中运行所选 PM 产品的 `build.bat`。脚本按应用仓库 Git 索引枚举路径，再读取工作区文件。新增或删除的源文件需在应用仓库按路径暂存后重新同步。若脚本报告 SDK 副本有手工修改，先对比并保留差异。定位“构建成功、板上还是旧逻辑”时，依次比对应用工作区、SDK 副本、本次 SDK 输出包的 SHA256、板上启动版本。发布目录的历史清单用于对应的预编译包。[同步实现](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/tools/setup_sdk.py) · [编译与输出说明](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/README.md)

## 从固件包追到运行结果

| 板型或现象 | 针对该快照的处理 |
| --- | --- |
| PM Lite | 在 `firmware/lite/` 选匹配的 `_lite.binpkg` 和校验清单，按 Lite 板型说明核对启动。 |
| PM Pro 首次安装、刷完没有正常界面 | 用利尔达原厂工具时，备份后对同版资源安装包和正式应用包依次做全量下载。第一包在板上校验外置 Flash 上的七项资源，补写缺失或不匹配的文件，再读回整套资源。串口出现 `INSTALL_OK files=7` 后才刷应用包。正式应用启动后核对 `LOAD_OK`。`build_assets.bat` 和 `build_app.bat` 可分别构建这两包。单个 `_pro.binpkg` 合并包则要求工具支持该板的外置镜像写入，写前确认覆盖范围。 |
| HM Pro 安装、从旧底包迁移 | `boards/f9d_d/config.mk` 选用内置 UI 资源，选 `firmware/hm-pro/` 的 `_hm_pro.binpkg`。已有匹配 F9D_D 1.7.0 和原生分区时可仅更新 APP。若工具识别为 1.7.1，按 HM 迁移文档核对备份与清除范围；空白板或布局未知时查原厂初始化流程。本技能的 [F9 自动流程](11-f9-device-workflow.md) 可获取并校验该快照的公开 HM Pro 正式包，按独立的 F9 分区执行读回核验。 |

PM Pro 原厂两包按**同一发布版本**配对，两包的编译时间可以不同。若下载工具已报成功但设备仍在安装器界面，先读安装器的板端结果。若正式应用报资源缺失，再查配套版本和外置 Flash 的读取结果。[PM Pro 包与启动日志](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/firmware/pro/README.md) · [资源安装器](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718PM-Pro/resource_store/asset_installer.c) · [HM 板级配置](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/boards/f9d_d/config.mk) · [HM Pro 安装与迁移](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/firmware/hm-pro/README.md)
