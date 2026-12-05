# TiRTC 接入、业务状态机与产品 UI

客户指定参考工程时，按该版本核对路径和符号。需要 EC71x 对照时可从[小钛公开工程](10-xiaotai-openkit.md)选板型，再把调用链映射到客户工程。客户自定义服务按其协议和适配代码核对。

<a id="lite-sync"></a>

## 0. 选择和复用参考实现

1. 选择与目标业务和底包匹配的参考源码快照。用 `git rev-parse HEAD` 或交付清单记录版本，另记未提交改动的范围。找不到对应源码时，先请客户提供相应模块或可公开读取的发布来源。
2. **按完整调用链做首版。** 在用户要求的功能范围内，从该快照同步网络／校时／绑定、平台信令、TiRTC runtime、AI、微信、设备互呼、实时对讲和多人房间的适用部分。结合代码和提交差异，一起移植协议校验、编解码、凭证预取与缓存失效、媒体预缓冲与抖动处理、队列上限与溢出、帧龄与背压、任务调度、会话代次、超时重连、清理和已合入的修复及其依赖。按模块记录复用、目标板适配或有依据的不适用；不要只复制界面、算法片段或协议常量，留下旧核心。
3. **保留目标板差异。** 适用的共享业务复用参考实现；Pro UI、触摸、相机、视频编解码与渲染等目标板能力通过适配层保留。同步缓冲策略和边界条件，容量、阈值与任务优先级按目标板内存和实测调校。只有经对应 SDK／底包核实的 HAL、引脚、分区和 ABI 才能使用。
4. **用真实对端验证互通。** 例如设备互呼如果 Lite 基线使用 Opus 上行与自适应播放，就同时同步双向媒体、解码、预缓冲和发送队列；仅接收 A-law 的旧实现不算兼容。逐业务核对编解码、采样率、stream 和收发方向；旧版本回退只有在双方支持或做了协商并实测后才能承诺。按 [全功能测试](07-full-test.md)验证目标板与该 SHA 构建的 Lite，交换主被叫，核对双向首声、连续播放及挂断后重进。有视频要求时另测支持视频的对端；多人房间为音频时只验证音频。

## 1. 源码阅读入口

EC71x OpenKit 的业务源码通常位于各产品子目录中。下文的相对文件和消息以 PM Lite 语音工程为例。在本次选定版本中先读 `sdk/include/tirtc/tiRTC.h`、`include/tirtc_runtime.h` 和 `src/core/tirtc_runtime.c`，再按功能读 `src/features/`。在其他系列或目录布局中，用接口名搜索实际调用者。按症状定位函数见[源码排查索引](08-source-diagnostics.md)。

## 2. 先分清四层

| 层 | 负责 | 不应承担 |
| --- | --- | --- |
| 板级/SDK 适配 | GPIO/I²C/I²S、Codec/PA、电源、4G、时间、RTOS/socket ABI | 云端角色、联系人、房间关系 |
| 平台服务 | 服务发现、绑定、MQTT、凭证、联系人、业务呼叫/房间 HTTP | 自动录音、解码和实际播放 |
| TiRTC runtime | SDK 启停、单连接仲裁、回调路由、受保护的发送/断开 | 代替业务完成 `start_session` 或 `join_room` |
| 业务与产品 | AI/WX/DEV/LIVE/ROOM 状态机、媒体任务、交互及 UI | 在 UI 回调中阻塞联网或销毁 SDK |

Lite 五个业务共用一个设备级 runtime，不各自 `TiRtcInit()`；当前 max connections 为 1。
一个业务会话同时持有 `owner + generation + connection`，板级音频另用 lease 保证唯一占有者。
SDK 在线、MQTT 在线、媒体连接成功、业务协商成功、喇叭实际出声是五个不同事件。

## 3. 网络、时间、身份与服务发现

实际入口为 `src/services/network_manager.c`，4G 网络由单一任务管理，避免业务重复激活同一 CID。

1. `liot_nw_register_cb()` 注册 NITZ 通知；`liot_nw_set_ctzu_switch(true)` 开启网络校时。
2. 当前样本调用 `liot_rtc_set_timezone()` 设置北京时间；新产品按目标时区处理，签名时间使用协议要求的绝对时间。
3. `liot_network_register_wait(SIM0, ...)` 等待注册；获取默认 APN 和当前数据承载状态。
4. 优先复用 CID1 默认 PDN：`liot_datacall_get_sim_profile_is_active()`、`liot_datacall_get_default_pdn_info()`。
5. 未建立承载时才调用 `liot_set_data_call_asyn_mode()`、`liot_start_data_call()`；以实际 IP/状态验证成功。
6. 兼容查询使用 `liot_get_data_call_info()`；不能仅凭一个 generic getter 的中间状态否定已可用的默认 PDN。
7. `liot_rtc_get_localtime()` 与 NITZ 结果验证时间，再允许签名鉴权和 SDK 启动；断网由网络任务恢复。

SIM 槽和数据连接标识取自目标模组及底包配置。沿用网络管理任务维护的承载，检查业务任务能否复用该连接。
不要把 `LTE registered` 当成 IP 可用，也不要把 `HTTP 200` 当成业务鉴权成功。

平台入口为 `src/services/device_binding.c` 与 `src/services/formal_mqtt.c`：

```text
网络和时间可用 → GET /services → 解析服务地址
无永久身份：device report → 临时 MQTT → auth_grant → 保存身份
有永久身份：鉴权/取 token → 正式 MQTT → 订阅 cmd + notify
身份可用 → TiRTC runtime 启动；各业务异步刷新 profile/联系人
```

从本机项目配置及服务发现响应核实环境。客户报告用环境别名和服务类型标记各阶段。
实际发现字段为 `device-srv`、`ai-srv`、`tirtc-srv`、`mqtt-srv`，可选 `voip-srv`、`call-srv`。
WX/DEV 对应服务缺失时应明确禁用或报错，不能悄悄回退到正式环境的硬编码地址。
MQTT 的 cmd/notify 是业务消息通道；保持 MQTT 连接不等于持续保持一个微信媒体连接。
绑定码、device identity、MQTT token、TiRTC secret、一次性媒体 token 用途不同，不互相替代。
HTTP singleton/关闭回收契约由平台层处理；不要为缩短等待强杀仍被回调引用的 HTTP client。

### 正式、预发和测试环境

切换入口应是平台服务发现基址，由本产品配置提供；不能只替换 AI host，保留另一环境的 MQTT/呼叫服务。
服务发现路径、配置入口及支持在线切换的能力取决于产品。切换前核对支持的命令或构建配置、身份归属与缓存失效。
新接入若需要切换，先实现本平台的配置、校验、存储和重启/重连流程，再写实际支持的命令。
重新发现并统一使用该环境的全部服务与 `tirtc-srv`，清理旧环境的短期凭证、联系人及在途业务结果。
正式与预发是否共享设备身份需平台明确确认；测试环境身份不通用时，不能靠改域名解决。
保留用户绑定资料，不擅自擦除 NVM；只有任务授权且确需重绑定时执行。
对外验证记录使用环境别名、发现的服务类型、SDK 入口选择方式、匿名设备标识和错误类别；原始响应留在客户本地。

## 4. TiRTC 生命周期与真正调用接口

头文件中，`TIRTCCALLBACKS` 指针须覆盖 SDK 整个运行期，适合静态存储。
`TiRtcStart()` 返回 0 只表示初步检查通过；以 `on_event(TIRTC_EVENT_SYS_STARTED)` 作为可用条件。

```text
取得身份与网络 → 配置日志
TiRtcSetOption(TIRTC_OPT_MAX_SEND_BUFFER, ...)  // 当前头要求在 Init 前
TiRtcInit()
TiRtcSetOption(设备密钥、CLIENT_ID、网络类型、最大连接数、endpoint 等)
TiRtcStart(device_id, &static_callbacks)
等 SYS_STARTED → 接受业务会话 → 无会话时保持 runtime 在线
```

每项 option 的调用时机、类型和长度按当前头文件核实，不根据旧平台示例猜测是否包含 NUL。
当前 Lite 在 `runtime_start()` 配置 4G/restricted network、ICCID、设备 secret、client id，按发现结果决定 endpoint。
未提供发现 endpoint 时可能使用 SDK 默认入口；必须通过日志解释实际模式，不能声称已经切到预发。

| 业务包装 | 真实 SDK 调用 | 完成条件 |
| --- | --- | --- |
| `demo_tirtc_connect` | `TiRtcConnect(remote_id, token, cb, user)` | 连接结果 callback 成功 |
| `demo_tirtc_whip_connect` | `TiRtcWhipConnect(service_desc, token, cb, user)` | WHIP 结果 callback 成功 |
| `demo_tirtc_send_command` | `TiRtcSendCommand` | 提交结果与对应业务应答分别判断 |
| `demo_tirtc_send_audio` | `TiRtcSendAudioStream` | 按 API 返回值计数，不代表对端已播放 |
| `demo_tirtc_subscribe_audio` | `TiRtcSubscribeAudio` | 订阅提交及后续媒体验证 |
| `demo_tirtc_get_send_buffer_used` | `TiRtcGetSendBufferUsed` | 发送占用字节，不是接收缓冲容量 |
| `demo_tirtc_disconnect` | runtime 任务稍后调 `TiRtcDisconnect` | 连接退出与相关用户释放均满足 |

`TiRtcConnect` 的 remote_id 是设备标识；`TiRtcWhipConnect` 的 service_desc 是平台服务描述符，不是把设备 ID 换个函数名传入。
当前头文件说明 P2P token 为一次性；连接参数缓存是否可用及 TTL 由 SDK/平台决定，遇缓存过期必须重新取 token。
连接结果 `TIRTCCONNECTCALLBACK` 是 Connect/WHIP 参数，不属于 `TIRTCCALLBACKS` 表。
`TiRtcDisconnect()` 是异步操作；提交后业务即禁止使用旧句柄，不在返回后继续发送。
`on_disconnected` 后 SDK 释放句柄；需要精确同步回收时登记事件，不能自行 `free(hconn)`。
`on_conn_error` 表示收发已失效，但仍需安排断开清理，不能只改 UI 为首页。

### 回调与线程边界

全局回调包含 `on_event`、`on_conn_accepted`、`on_conn_error`、`on_disconnected`、`on_audio`、`on_command` 及媒体订阅回调。
`on_audio/on_command` 的数据在回调返回后失效；复制帧头与有界 payload，禁止保存原始临时指针。
回调只登记事件/复制入队，不能阻塞 HTTP、编码/解码、I²S 等待、LCD 刷新、Stop/Uninit 或等待其他任务退出。
队列满时计数并返回；若策略是丢旧保新，应按会话/媒体时间线明确丢弃，不能静默覆盖半帧。
连接 user context 的字符串及代次必须活到异步结果确定；取消后晚到成功也要回收其连接。
受保护的发送需先取得 active 引用，再调用 SDK，最后释放；断开先从 active 摘除并登记 closing，等待发送用户归零。
不要在持全局临界区时调用可能阻塞的 SDK/Codec/I/O；临界区只保护短小状态转换。

### 退出与重新进入

先关闭新录音/发送门控，发送适用的业务结束动作，再停采播、排空/丢弃该代队列并调 managed disconnect。
自然结束可短暂排空尾音，用户强制挂断按交互立即停止；`round_end` 不等于清空播放队列。
释放音频 lease、连接及回调上下文分别跟踪；业务返回首页不证明所有资源已释放。
新业务可登记进入意图，后台完成资源交接后自动继续，不要求用户因 WAIT AUDIO 再按一次键。
全局停 SDK 前确认无 active/pending/closing/references，再 `TiRtcStop()`、等 `SYS_STOPPED`，需要时 `TiRtcUninit()`。
没有公开 connect-cancel/join 保证时，不用超时后强制置空指针绕过晚到 callback。
版本专用的清理路径只在目标 SDK 的生命周期契约经核实后复用。

## 5. 各功能的准确业务流程

以下是 Lite 样本的协议，不表示 Pro/S3/P4 的所有 codec、stream 和 UI 完全相同。

### 5.1 AI：凭证、WHIP、协商、音频

入口 `src/features/ai_chat.c`；平台 HTTP 获取 AI access（源码日志为 `/v1/ai/token`），并非 `TiRtcServiceRequest()`。
可消费 HOME 预取的短期单次凭证；绑定/角色改变、过期或取消后不能错误重用。
顺序：申请 AI owner → 取凭证 → WHIP → 连接成功 → 准备音频/Opus → 发送 `start_session` → 匹配应答 → 订阅 stream1 → 双向媒体。
当前源码把音频硬件、解码器和播放预热放在已有建连稳定窗口内，避免首包到达后才初始化喇叭。
查看本板驱动就绪信号与实测时间，决定并行准备窗口。

```json
{"jsonrpc":"2.0","id":"<当前请求id>","method":"start_session","params":{"device_id":"<设备身份>","role_id":"<平台角色>","input_audio":{"codec":"opus","sample_rate":16000,"channels":1},"output_audio":{"codec":"opus","sample_rate":16000,"channels":1}}}
```

该 JSON 通过完整命令字 `0x2100` 调 `TiRtcSendCommand`；响应须匹配 id 并校验 session/音频描述。
`round_start`、`round_end`、`interrupt`、`end_session`、`device_action` 是 JSON 业务方法，不是独立 SDK API。
自然结束要覆盖缓冲和硬件尾音。若客户选用半双工，当前回复有效播放期间暂停麦克风上行，自然播完恢复；用户打断仅取消当前轮并在同一会话恢复收音。验证新一轮开始后到达的旧通知。
AI 发起微信/设备呼叫属于业务转接：回复相同请求 id，等待 AI 资源退出，再由原 WX/DEV 状态机拨号。
不能收到任意同名通知就改状态；同时核对当前连接、代次、JSON-RPC 类型与 id。

### 5.2 微信 WX：MQTT 来电与 WHIP

入口 `src/features/wechat_call.c`，联系人/profile/外呼分别使用 `/v1/voip/device/contacts`、`profile`、`call`。
外呼：HTTP 请求 → DIALING（屏幕 CALLING）→ 等业务房间凭证 → WHIP CONNECTING → WAIT_START → 服务端 `0x2000` → 开媒体。
呼入：正式 MQTT `call_incoming/channel=wx` → RINGING → 用户接听 → WHIP → 同样等 `0x2000` → 双向音频。
两种角色都是设备主动 WHIP；本地接听不是设备给服务端发送 `0x2000`。
开始后 `TiRtcSubscribeAudio(...,0)`，上行由采集编码队列交给独立发送任务。
已连接挂断可发 `0x2001` 再断开；无媒体连接的拒接/忙/关闭信令使用 `TiRtcServiceRequest("/v1/wxvoip/reject", ...)`。
实际 reject JSON 包含 `wx_app_id`、`wx_model_id`、`wx_session_token`、`wx_room_id`、`wx_payload`、`hangup_reason`；资料来自当前呼叫，不硬编码。
MQTT `call_cancel` 必须在 CALLING、CONNECTING、WAIT_START、IN_CALL 都可被业务处理，不只在响铃状态判断。
HTTP 外呼返回、MQTT 建房、微信拒接可能交错；cancel 要关联呼叫/房间/代次，不能误杀下一通。
拒接后设备仍走后续流程时，先查正式 MQTT 是否收到取消、HTTP 是否已返回及 room_id 是否可关联；不能直接认定 SDK 没处理挂断。
平台没有下发结束通知与应用收到后过滤/遗漏是不同根因，分别提供消息与状态证据。

### 5.3 设备互呼 DEV：业务主被叫与 P2P 方向

入口 `src/features/device_call.c`；请求接口 `/v1/call/request`，联系人 `/v1/call/device/contacts`，恢复核对 `/v1/call/room`。
关键：业务主叫等待入站 P2P；业务被叫接听后主动 `TiRtcConnect()` 连回主叫。业务方向与底层 Connect 方向相反。
主叫预登记期待的对端/房间/代次，`on_conn_accepted` 只交给符合条件的会话；不能接收任何入站就开麦。
被叫获得授权后主动连接，成功后用完整 `0x2000` 发送 room_id 确认；两端满足各自确认条件才开媒体。
`TiRtcSubscribeAudio(...,10)`，独立采集/编码/发送与接收/解码/播放，避免 SDK 发送等待拖住录音取帧。
挂断使用 `0x2001`（条件满足时）、本地清理与后台房间动作共同完成。
`/v1/call/reject`、`cancel`、`hangup` 由 HTTP room-action worker 执行，不使用 WX reject 的服务接口。
两台同硬件同固件仍可能因主被叫任务路径不同而单方向丢帧，必须交换角色并逐方向比较计数。
不得用“对端喇叭有问题”替代发送端入队失败/过期丢帧的证据；先查采集、发送调用耗时与任务调度。

### 5.4 LIVE：网页实时查看/语音

Lite 入口 `src/features/platform_intercom.c`；接受授权的入站连接并由 runtime 仲裁，不是设备调用 `TiRtcWhipAccept()`。
订阅音频 stream10/14，发 `REQ_AUDIO 0x1106` 请求对端开麦；设备上行 stream10。
当前 LIVE 接收 `0x1106/0x1108` 控制上行，`0x1104` 结束；需正确区分此业务的响应位及高位代次。
Lite 未实现视频上行，不能因为功能名称“实时音视频”就在无摄像头设备显示视频入口。
具备视频能力的目标板另有相机采集/编码、关键帧请求、码率回调、帧缓冲与 UI 显示契约，按实际实现开启。

### 5.5 多人 ROOM：分配、租约与媒体加入

Lite 入口 `src/features/group_intercom.c`；网页创建/加入分配，板端长按进入，不能误写为 Lite 本地创建房间。
GET `/v1/call/group/device/assignment` → 校验 room_id、六位 room_code、assignment_version、desired_state。
POST `/v1/call/group/device/connect-token`，提交 room_id/assignment_version/本地 session_id，得到 peer_id/token/heartbeat/lease。
取得 runtime 与音频 lease → WHIP → callback 成功 → 订阅 stream1 → 完整 `0x2200` 发送 `join_room`。
join 请求 params 含 room_id、device_id、input_audio/output_audio（均 `g711a/8000/1`），且有数值请求 id。
匹配 join 响应、媒体 session_id 和格式后才开放收听/切麦；WHIP 成功本身不代表已入房。
加入后 `get_room_snapshot`、`set_mic_state(off)`；POST `/v1/call/group/device/presence` 报 joined 并按租约续期。
`set_mic_state` 表达本机 on/off，不是独占抢麦；房间混音/成员管理属于房间服务协议。
Lite 默认关麦、KEY1 切麦且保持收听；离开页面停止媒体但保留分配，明确退出关系与临时暂停应区分。
分配通知 `room_assignment_changed` 只触发后台同步，不能在 MQTT 回调中直接开音频。
保留一次长按意图穿过后台 HTTP/资源释放；缓存合法 assignment、合并在途查询，变更通知/重连后重新核对。
必须区分旧 HTTP 结果、旧租约、本地 session_id 和媒体 session_id；过期事件不能覆盖新房间。
Mic off/on 清完整帧及半帧，并推进门控代次，避免静音期间旧语音在开麦后补发。
Presence 期限按请求开始时间保守计算，失败重试不应无限延长租约；超期关闭旧媒体。

## 6. 音频契约、缓冲与资源

本地 HAL 统一 16kHz/16-bit signed PCM/单声道，不表示网络层全部 PCM，也不表示各业务协议相同。

| Lite 功能 | 设备上行 | 下行支持 | stream |
| --- | --- | --- | --- |
| AI | Opus，16k，mono；上行 20ms/目标 24kbps | Opus，16k，mono | 1 |
| WX | G.711 A-law，8k，mono；20ms/160B | A-law，8k/16k，mono | 0 |
| DEV | Opus，16k，mono；20ms/目标 24kbps | Opus16k；兼容 A-law8k/16k | 10 |
| LIVE | A-law，8k，mono；20ms/160B | A-law，8k/16k，mono | TX10，RX10/14 |
| ROOM | A-law，8k，mono；20ms/160B | A-law，8k，mono | 1 |

DEV 接收旧 A-law 不等于会向旧设备自动改发 A-law；跨版本互通必须确认两端接收能力或增加协商。
`TIRTC_AUDIOSAMPLE_8K16B1C` 描述关联 PCM 规格；G.711 网络 payload 是 8bit/sample，不是 16bit PCM。
Opus 下行包时长可变，网络数据报也可聚合/分片；不能以“UDP 包数×20ms”计算有效语音时长。
检查输入大小、最大解码 samples、实际 sample rate、声道和时间戳；codec 不符应计数拒绝，不能按另一格式强解。
共享 Opus 算法包装可行，单实例只在互斥 owner 下复用；会话切换需 reset，不能跨会话共享预测状态。
麦克风前端增益、软件增益、AGC、NS、AEC 与扬声器音量独立；不要靠扩大播放缓存修复收音偏小。
AEC 必须有正确的播放参考、时序、采样率和硬件通道；软件开关为 1 不证明实际参考信号可用。
连续采集应与业务发送解耦；时间戳优先描述实际采样时刻，异常停采恢复后不能永久沿用落后的虚拟节拍。
缓存按“毫秒/字节/帧槽/最大年龄”同时记录；预缓冲可改善抖动，但提高首声延迟并占内存。
SDK send buffer、应用 TX/RX、I²S DMA、lwIP UDP mailbox 是不同层；只加应用 RX 无法找回 SDK 输出前已跳过的帧。
保留低频汇总：capture drop、tx enqueue/expired/send fail、SDK busy、rx reject/queue drop、decode fail、play underrun。
首声测量拆成按键→凭证→WHIP→协商→SDK 首帧→应用解码→播放提交；UART 不能证明用户实际听到时间。
吞字定位从抓包/UDP 接收→SDK callback→应用队列→解码→驱动逐层对齐；缺少 SDK 内部源码时结论止于可证实边界。

## 7. 选择适合板卡的 UI

可参考 S3、P4 或带屏 OpenKit 产品工程的页面语义。先确认所选示例真正实现业务协商、接收、解码与播放。若回调仅计数，则只适合对照收包路径。芯片平台的任务模型、编解码支持、内存和硬件驱动要按目标板适配。

| 新板能力 | 推荐产品呈现 | 必须先确认 |
| --- | --- | --- |
| 无屏 | LED/提示音表达联网、绑定、来电、通话、失败；可用按键接听/退出 | LED/按键电平、提示音是否抢音频、无屏绑定渠道 |
| 小 OLED | 状态、绑定码/二维码、联系人、CALLING/连接/通话、房间/关麦 | 分辨率、字体容量、I²C 地址、刷新对音频时序影响 |
| 彩屏无触摸 | 首页/菜单/联系人/通话/设置，以按键焦点导航 | 实际面板方向、可读字号、长短按冲突和返回规则 |
| 彩屏触控 | 参考 Pro/S3/P4：首页表情、联系人、来电、通话、房间、网络设置、诊断 | 触摸芯片/坐标、LVGL内存、UI资源存储、页面刷新预算 |
| 带摄像头 | 只在授权视频会话显示相应入口/画面 | sensor/编码支持、帧缓冲、带宽、关键帧及音视频并行资源 |

UI 只发 action，后台异步 publish 状态；action 返回接受不等于建连/保存/入房完成。
只在 GUI 任务操作 LVGL；网络/SDK/录音线程发布有界副本，不传可变联系人数组的裸指针。
拨号保存稳定联系人 ID/类型，不能以可能刷新的列表索引作为最终拨号对象。
页面跳转不制造第二套媒体状态机；来电抢占、退出返回、失败重试都跟随后台真实状态。
房间 PTT 必须在松手、失焦、页面删除、会话变化、关麦或手势续期超时后停发；重新显示按钮不能恢复旧手势。
有视频的型号分别记录传感器格式、媒体帧分辨率、显示分辨率和缓冲容量。语音产品核对对外声明与 UI 只呈现实际支持的能力。
远端画面只保留最新帧可控制延迟，但统计“发布/消费/实际LCD帧”要分开，不能拿 flush 区域次数当视频帧率。
未绑定与临时断网分开显示；不因网络失败清身份，不把等待资源画成已接通，也不隐藏可恢复错误。

## 8. 低功耗扩展与验收边界

若需求为“休眠时仅保证微信呼入”，可按已获 SDK/模组支持确认的方案：无通话→关闭媒体→TiRtcStop→保留MQTT→模组低功耗。
MQTT 来电唤醒→恢复网络/时钟条件→TiRtcStart→等 SYS_STARTED→用户接听意图继续→WHIP→0x2000→音频。
挂断先完成会话/资源释放，按产品规定的延时再睡；唤醒期间的拒接、取消、晚到通知也须处理。
TiRTC 头存在 `on_sleep_wakeup_info` 不等于整板已实现低功耗；MQTT保活/网络下行唤醒/PSM/eDRX需利尔达与运营网络共同确认。
保持 MQTT 后，分别用电源仪测量待机电流，用真实对端验证目标业务的来电可达性。
交付至少验证冷启动、两端交换主被叫、拒接/取消各阶段、退出立即重入、来电抢占、断网重连及自然结束尾音。
每个结果标明实机/主机/静态审核，保留固件哈希、会话日志和逐方向计数；“编译通过”不能写成音质和唤醒达标。
