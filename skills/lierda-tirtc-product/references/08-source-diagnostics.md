# 对照参考源码排查 TiRTC 接入问题

需要对照代码时，记录客户版本、产品目录和功能开关。小钛公开实现可按[已核对的提交与板型](10-xiaotai-openkit.md)查阅。只有抓包或日志时，先分析其观测点能说明什么，再列出定位下一层所缺的最少证据。在客户本地查实现，只在交付说明里引用相对路径、函数和验证结果。缺少对应源码时，先请客户提供相关模块或接口头文件；预编译库只能从公开接口、生产方说明和实测计数划定边界。

## 从哪里看代码

OpenKit 参考布局中，下面的 Lite 路径相对 `examples/NT26FxDx_OpenKit/TiRTC-EC718PM-Lite/`。Pro 路径相对相应产品目录。其他工程可用 `rg -n "ai_on_audio|TiRtcWhipConnect|TiRtcDisconnect" .` 找入口，再从活动构建目标追踪注册回调、调用方与释放位置。仅含文件名不能证明功能已编入该固件。

| 需要核对的功能 | Lite 参考位置 | Pro 参考位置 |
| --- | --- | --- |
| AI 启动、上下行、打断与退出 | `src/features/ai_chat.c` | `ai/tirtc_ai.c` |
| 微信和设备互呼 | `src/features/wechat_call.c`、`src/features/device_call.c` | `calls/tirtc_calls.c`、`calls/calls_audio.c` |
| 多人房间、网页对讲 | `src/features/group_intercom.c`、`src/features/platform_intercom.c` | `group/tirtc_group.c`、`remote/tirtc_remote.c` |
| 麦克风、AEC、功放与播放 | `src/media/audio_device.c`、`src/media/audio_aec.inc` | `media/audio_device.c`、`media/audio_aec.inc` |
| SDK 生命周期、平台通知、按键 | `src/core/tirtc_runtime.c`、`src/services/formal_mqtt.c`、`src/ui/key_input.c` | `runtime/tirtc_runtime.c`、`platform/formal_mqtt.c`、`keys/tirtc_keys.c` |

需要视频实现时，在该公开快照选 HM Pro，另查[音视频通话分段验证](09-av-call-validation.md)。

对照另一款设备时，确认其示例真的将收到的音频解码、送往声卡并出声。只累计回调次数的示例可用于验证接收接口，声学对照需要带实际录放的固件。

## AI 答应呼叫联系人，设备却没有拨号

1. 在同一主叫设备的通讯录手动呼叫同一目标。若手动呼叫也失败，先查联系人关系和原有呼叫流程。若手动成功，核对设备当前绑定的角色已启用并保存 `call_contact` 插件，退出并重新进入 AI，观察设备是否收到 `device_action`。[Lite 配置与手动验证](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718PM-Lite/docs/AI呼叫微信与设备配置详解.md)
2. 对收到的动作按同一 RPC 请求追踪。`target` 用完整备注或唯一 ID，跨微信和设备同名时用 `contact_type` 限定范围。Lite 与 PM Pro 的正式版支持语音。HM Pro 省略 `call_type` 时默认视频，要求语音时显式传 `audio`。Pro 两款的解析入口均为 `ai/ai_call_protocol.c` 的 `ai_call_parse`。[PM 解析实现](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718PM-Pro/ai/ai_call_protocol.c) · [HM 解析实现](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/ai/ai_call_protocol.c)
3. 分别记录联系人唯一匹配、`accepted` 应答发送、本地拨号提交、对端振铃与接听。`accepted` 表示设备受理。Lite 从 `src/features/ai_chat.c` 的 `ai_poll_call_lookup` 跟到 `src/ui/ui_controller.c` 的 `ui_process_ai_call`。Pro 在 `ai/tirtc_ai.c` 的 `call_lookup_step` 发回应答，再提交 `tirtc_calls_dial_contact`。复测同名、重复请求及查找中退出，核对取消后是否仍拨号、同一请求是否拨了两次。[Lite 转接](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718PM-Lite/src/ui/ui_controller.c) · [HM Pro 转接](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/ai/tirtc_ai.c)

## AI 首次出声、首尾完整性与打断

| 客户观察 | 源码入口与判定方法 | 最小回归 |
| --- | --- | --- |
| 启动或立即重进后等待较久 | 从 `ai_run_session` 追踪凭证、RTC 建连、会话确认、`ai_on_audio` 首帧及 `ai_play_downlink` 首次提交。相同请求中相邻时间作差，保留失败和超时轮次。分别核对后台请求竞争、连接清理和首帧等待。已有 `first_audio_submit` 时，另记首帧回调与实测首声，才可拆分接收和播放等待。 | 固定测试语句，分别统计冷启动、正常退出重进、异常退出重进。真实出声用外部录音对齐操作。 |
| 首句少字、起音很轻或有杂音 | 先按下节核对接收时间线和解码样本数。时间线完整时比较送往播放端的 PCM 与喇叭录音的起始波形。检查 `ai_prewarm_playback`、采样率、Codec 时钟、功放使能和解除静音顺序。用本地静音段后接已知语音，区分音源和硬件切换瞬态。 | 以相同音量测冷机首播、同一会话多次回复和已唤醒后的本地播放。 |
| 长回复播放队列繁忙 | `ai_play_downlink` 遇到暂时无空间，核对同一批 PCM 是否保留、重试是否有间隔、成功后是否只前移一次。Lite 的 `DEMO_AI_AUDIO_ERR_PLAY_BUSY` 在 `include/audio_device.h` 定义，计数单位是提交尝试。另统计最终丢弃样本、解码失败和播放端断供。 | 连续长句、播放中按键、正常结束，分别检查音频所有者释放、内存和队列峰值。 |
| 希望 AI 播报时关闭上行，随时可手动提问 | 先检查构建开关。在 Lite 对照 `ai_uplink_blocked`、`ai_process_key_interrupt` 与 `ai_finish_remote_audio`。自然播完时待播数据和硬件播放均结束再恢复上行。主动打断时停止当前轮次待播数据并恢复采集，在同一会话提问。检查迟到的旧指令与回调能否误清下一轮。按键按目标板实际映射。 | 自然播完立即问、播报中按一次并马上问、重复按、结束语自然播放、退出后重进。通过上行计数验证播报阶段的门控，通过现场录音验证尾音。 |

### HM Pro 的启动与半双工实现

- **入口多一声、首字模糊**。先查构建开关、应用音频回调和外部录音，区分本地应答提示、角色欢迎语与功放切换瞬态。当前 HM Pro 正式构建默认关闭本地「我在」提示，只有显式启用 `TIRTC_LOCAL_ACK_ENABLE` 才加载该路径。保留云端欢迎语与最先收到的有效媒体。检查 `prepare_audio` 与 `demo_ai_audio_prewarm_session`。F9 的 3A AEC 路径在连通流程中插入 3 × 40 ms 零 PCM，用来启动播放链路。复用前按目标板实测 Codec、I²S 和功放稳定时间，核对音频归属和扬声器开关，分别验证冷机首字、热启动及后续轮次。[正式构建开关](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/tirtc_app.mk#L180) · [音频预热](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/media/audio_device.c#L718)
- **点 AI 后等待久**。在 `claim_and_connect` 核对先提交异步 WHIP，再准备本地音频。将等凭证、等待 RTC 和会话确认、等首帧、PCM 入队拆开；并行阶段按各自时间戳分析。检查登录和音频所有权冲突。复用绑定授权时对照 `demo_binding_prefetch_ai_access` 和空闲调度，只消费有效且仍对应当前绑定、SIM 与路由的结果，过期或变化时回到普通请求。用相同请求分开统计冷启动、已有有效预取、结束后立即重入，并保留失败样本。[HM Pro AI 状态机](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/ai/tirtc_ai.c) · [鉴权预取](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/platform/device_binding.c) · [启动日志与计时](04-test-performance.md#hm-pro-ai-启动时间)
- **设备听到自己或播报被打断**。对照 `playback_blocks_capture` 和 `media_step`。播放开始时门控收音和上传，在收音前、取帧后及发送前检查状态。自然结束时综合协议话轮、应用队列和驱动播放进度；结束通知可能早于最后一帧，丢失通知时用有界静默恢复策略。以同一话轮的上行发送数和采音验证播报期间零上行、尾字完整，关闭麦克风时仍提示用户开启。[HM Pro AI 音频协议](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/ai/README.md)
- **独立键打断后不能继续提问**。HM 参考板用 KEY2，客户板按原理图核对引脚和短按路由。沿 `tirtc_keys_poll_ai_press`、`tirtc_ai_interrupt` 和 `process_key_interrupt` 追踪独立键，仅清当前 AI 回复的应用待播数据，允许已送声卡的数据排空，保留连接并恢复聆听。按连接代次和话轮过滤旧包与旧通知，避免上一轮迟到事件清掉下一轮。音量键、通话和房间有各自按键语义，分别回归。[独立键操作](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/docs/当前设备操作.md) · [AI 打断逻辑](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/ai/tirtc_ai.c)

## 下行缺口在哪一层

使用固定音源。对同一轮次、同一方向和同一音频流，分别记录以下三组数据。仅比较双方都能解释的计数单位。

1. **网络抓包点**。记录下行 UDP 包总数、可识别的音频包数、到达时间、短时间窗口峰值。解析协议有依据时再按序号统计唯一媒体帧，区分合包、重传、冗余、乱序和分片。无法解析载荷时报告包间隔及长度。收到数据的采集位置、捕获丢包计数、时钟精度决定结论边界。若工具提示无 PCAP 数据，先确认开启网络数据采集、选对诊断端口和本次原始记录，普通串口文本不能恢复完整包流。
2. **SDK 与应用交界**。在最早公开的音频回调记录连接代次、流、格式、媒体时间戳及内容长度，用协商帧长核对连续性，处理序号回绕、静音抑制及格式变化。跳帧事件只能说明播放水位跨过了某段；同一流的迟到 / 丢弃计数或逐帧证据才能进一步区分原因。高频串口打印自身可能漏行或影响调度，用内存累计、会话结束一次汇总。需要逐帧诊断时先核实当前 SDK 的开关与日志契约。
3. **应用到喇叭**。对照回调后帧池、入队、解码、样本重组、PCM 提交与实际出声。将接受的语音 PCM 样本按采样率和声道数换算时长，剔除预热静音、重复提交、主动打断和退出时丢弃。SDK 回调连续而队列丢弃可定位到应用；抓包连续但回调已有时间线缺口，应继续区分抓包点到 socket、读取调度及 SDK 重排。缺少 socket 或 SDK 内部计数时将原因列为待证实。

发现突发到达时，各做一次单变量对照，并记录首句、中间多轮和结束语。设备侧可由底包提供方核实 UDP 接收邮箱容量、分配失败和实际丢弃计数；只有参数确实编入当前网络栈，扩大槽位的试验才有效。socket 字节数、数据报槽位、SDK 缓冲和应用播放队列分别核查。若服务侧允许调节发送节奏，可在相同底包上比较固定音源的分批发送效果；端侧抓到的到达间隔也包含网络抖动。保留内存峰值及端到端时延，单纯扩大缓冲可能推迟首声。

## 通话、多人房间与待机来电

| 场景 | 先查的证据 | 对照与复测 |
| --- | --- | --- |
| 微信拒接、仍显示外呼或随即回拨忙 | 同一通话分别记录外呼发起、通知到达、取消匹配、房间凭证、RTC 建连和释放。对照 `wx_formal_mqtt_handler`、`wx_process_cancel` 和 `wx_process_timeouts`。拨号初期可能只有呼叫标识，建房后才有房间标识。若客户端只有超时记录，只能说明该观测点未见有效取消，需分别核对通知投递、接收、关联和清理。 | 双向发起，分别在振铃、建连、已接通阶段取消，立即回拨；验证迟到或重复取消只影响对应通话。 |
| 两板互呼一侧断续或接听后出声慢 | 对调主被叫，按 A→B、B→A 记账。检查发送侧 `dev_capture_task`、`dev_send_uplink_job` 的采集溢出、编码时间、入队失败、过期丢弃和 SDK 发送耗时；接收侧看 `dev_on_audio`、`src/media/dev_playout.c` 的起播门槛、实际缓冲时长与断供。用 `src/features/device_call_timing.inc` 区分呼叫总耗时与接听后首帧、首次提交；两板时钟独立。 | 两台分别作主叫，双方轮流说，再同时说。记录问题跟随板子、角色或方向，用同一说话距离与音量比较。 |
| 声音轻、噪声或啸叫 | 在音频路由配置核对麦克风选择、模拟增益、数字音量、扬声器增益、AEC 参考来源及播放采样率。对照 `Liot_AudioSetMicVolume` 的实际生效分支。在同一声源和距离下比较采集原始 PCM、处理后 PCM 和对端播放，分别记录信号强度、底噪和削顶。 | 同板同音量换业务，再换板保持同业务；一次只改一个参数。 |
| 长按进入房间慢、重复按、首轮听不到 | 在 `src/ui/ui_controller.c` 对照按键事件与业务入房意图，随后对齐房间分配查询、凭证、`room_start_session`、`room_send_join`、成员确认及首音。核对在途查询复用与缓存失效条件，分别计算当前房间、按号入房和新建房的耗时。 | 单次长按、松手重按、无房、房间变化、网络断开重连，以及两名成员轮换讲话。先区分按键事件缺失和后台请求仍在执行。 |
| 休眠时仍需接听来电 | 在客户目标工程核实 MQTT 通知与 TiRTC 是否具有独立生命周期，并确认模组支持相应唤醒。若两者可分离，空闲时先释放媒体与会话，再停用 RTC、保留通知连接；收到来电后启动 RTC、等待就绪并按协议接听，挂断确认释放后按产品延迟进入待机。应用调用可在运行时对照 `TiRtcStart`、`TiRtcStop`、`TiRtcWhipConnect` 和 `TiRtcDisconnect`。休眠策略需板级实现与实测。 | 熄屏后呼入、唤醒中取消、重复来电、网络掉线重连。电源分析仪测待机及唤醒电流，同时记录串口状态。 |

**HM Pro 设备互呼，订阅成功但接听后无声。** 在 `calls/tirtc_calls.c` 按同一通话和连接对齐事件。`can_subscribe_locked` 允许设备主叫在 `C_DIAL` 提前订阅。`process_confirmation` 等拨号 HTTP 成功并持有房间后才核对早到确认的 `room_id`。`activate` 后，`audio_received` 才在 `C_ACTIVE` 向 `calls_audio_receive` 转交当前连接的音频。先找出是哪一步没有发生，再查解码与播放。交换主被叫，覆盖早到确认、挂断后立即重拨。[HM Pro 通话状态机](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/calls/tirtc_calls.c)

**对端已经接听，主叫仍显示「取消」。** 把拨号回执、当前连接与房间的接听确认、`activate`、`TIRTC_CALL_CONNECTED` 和 UI 消费事件对齐。通话计时从激活后的单调时钟起，接通后应可控制麦克风和挂断。分别测早到确认、挂断后立即重拨、迟到结束通知及交替主叫。[HM Pro 通话状态机](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/calls/tirtc_calls.c)

**新旧设备互呼时一个方向没声音。** HM Pro 设备视频通话先用兼容的 Opus，本方向在当前有效连接收到匹配的能力确认后才发送 16 kHz A-law。用 `device_audio_capability.inc` 和 `calls_audio.c` 核对各方向实际编解码和采样率，验旧端继续用 Opus、其中一侧应答、交替主叫及重拨后状态清零。[设备音频能力协商](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/calls/device_audio_capability.inc)

**房间能进入但首音不完整或松手后仍占麦。** 在 `room_join_tick` 区分媒体建连、播放器预热、发送入房、应答和成员事件。声音短时缓冲、PTT 代次和松手控制按同一会话检查。维持房间音频模式，复测成员轮换讲话、离房后松手和断网后重入。[HM Pro 房间实现](https://github.com/tangeai/xiaotai-lierda/blob/9ddeec328c6fc3eb23ee4c1d8435511429525881/examples/NT26FxDx_OpenKit/TiRTC-EC718HM-Pro/group/tirtc_group.c)

每次对照只移植有证据的差异。给客户的结论应附目标版本、最早出现差异的观测点、一个最小改动和对应复测结果。涉及他人平台或闭源底包时，移交脱敏的相对时间、方向、计数定义和复现条件即可。
