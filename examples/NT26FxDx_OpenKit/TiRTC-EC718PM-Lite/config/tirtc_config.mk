# SPDX-FileCopyrightText: 2026 Shenzhen Tange Intelligent Technology Co., Ltd. <https://tange.ai>
# SPDX-License-Identifier: MIT

##############################################################################
# TiRTC application build configuration
##############################################################################
APP_VERSION = lite_release
BUILD_MODE ?= demo
DEMO_NAME ?= tirtc_app

BUILD_COMP_THIRDPART_EN = y
BUILD_THPART_CJSON_ENABLE = y
BUILD_THPART_MBEDTLS_ENABLE = y
BUILD_THPART_LIB1_ENABLE = n
BUILD_THPART_WEBSOCKET_ENABLE = n
BUILD_THPART_OPUS_ENABLE = y

# Board services used by the TiRTC application.
HWDEMO_KEY_EN          ?= y
HWDEMO_LCD_SSD1306_EN  ?= y
HWDEMO_NET_TIME_EN     ?= y
HWDEMO_BINDING_EN      ?= y

# TiRTC runtime and product features.
HWDEMO_TIRTC_EN        ?= y
TIRTC_SMOKE_RUNTIME_EN ?= n
HWDEMO_AI_CHAT_EN      ?= y
HWDEMO_WECHAT_EN       ?= y
HWDEMO_DEV_CHAT_EN     ?= y
HWDEMO_LIVE_TALK_EN    ?= y
HWDEMO_GROUP_ROOM_EN   ?= y
TIRTC_GROUP_BACK_HOLD_MS ?= 2000

# Shared by every call type.  This must be configured before TiRtcInit().
TIRTC_MAX_SEND_BUFFER_BYTES ?= 131072

# Set SDK and transport log levels to 3; disable verbose statistics.
# Application liot_trace logs (AI-CALL, WX, DEV, etc.) are unchanged.
TIRTC_LIBRARY_LOG_LEVEL   ?= 3
TIRTC_TRANSPORT_LOG_LEVEL ?= 3
TIRTC_TRANSPORT_STATS_EN  ?= 0

# Packet threshold for the non-AEC fallback only. The default AEC AI path
# buffers 80 ms of decoded PCM, with a 120-ms owner-loop wait budget.
TIRTC_AI_PREBUFFER_PACKETS ?= 1

ifneq ($(TIRTC_BASE_LAYOUT_SUFFIX),)
CODE_REGION_ADJUST := $(TIRTC_BASE_CODE_ADJUST)
endif
# Lite-only AEC. Keep n for the tested ordinary PCM fallback.
TIRTC_AUDIO_AEC_EN ?= y
# SDK AEC delay parameter; start from the official demo, tune on the board.
TIRTC_AUDIO_AEC_DELAY ?= 10
