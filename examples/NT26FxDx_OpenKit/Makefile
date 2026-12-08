CUSTOM_DIR := examples/$(PROJECT)

# Product integration is kept in the individual product directories. With no
# APP_VARIANT, the rest of this file remains the upstream OpenKit build.
ifneq ($(strip $(APP_VARIANT)),)
ifeq ($(BOARD_PROFILE),nt26f9d0_prodisplay)
ifneq ($(filter-out openkit,$(strip $(TIRTC_BASE_PROFILE))),)
$(error EC718HM Pro uses its native F9D_D bottom package)
endif
ifneq ($(APP_VARIANT):$(MODEM):$(MODEMPKG),pro:NT26F9D0:F9D_D)
$(error EC718HM Pro requires APP_VARIANT=pro MODEM=NT26F9D0 MODEMPKG=F9D_D)
endif
include $(TOP)/$(CUSTOM_DIR)/base_package.mk
TIRTC_DIR := $(CUSTOM_DIR)/TiRTC-EC718HM-Pro
CFLAGS_INC += -I $(TOP)/$(CUSTOM_DIR)/inc
include $(TOP)/$(TIRTC_DIR)/config
include $(TOP)/$(TIRTC_DIR)/tirtc_app.mk
else
ifeq ($(filter $(APP_VARIANT),lite pro),)
$(error Unsupported APP_VARIANT "$(APP_VARIANT)"; use lite or pro)
endif
ifneq ($(MODEMPKG),F6D_D)
$(error For Lite or PM Pro, set MODEM=NT26F6D0 MODEMPKG=F6D_D explicitly; use the product build command)
endif
ifneq ($(strip $(TIRTC_PARTITION_LAYOUT)),)
ifneq ($(MODEM),NT26F6D0)
$(error A custom PM partition layout requires MODEM=NT26F6D0 MODEMPKG=F6D_D)
endif
endif
include $(TOP)/$(CUSTOM_DIR)/base_package.mk
CFLAGS_INC += -I $(TOP)/$(CUSTOM_DIR)/inc
ifeq ($(APP_VARIANT),pro)
TIRTC_DIR := $(CUSTOM_DIR)/TiRTC-EC718PM-Pro
IOINI := $(TOP)/$(CUSTOM_DIR)/iodriver.ini
include $(TOP)/$(TIRTC_DIR)/config
include $(TOP)/$(TIRTC_DIR)/tirtc_app.mk
else
include $(TOP)/$(CUSTOM_DIR)/TiRTC-EC718PM-Lite/config/tirtc_config.mk
include $(TOP)/$(CUSTOM_DIR)/TiRTC-EC718PM-Lite/tirtc_app.mk
endif
endif # BOARD_PROFILE
else

IOINI  := $(TOP)/$(CUSTOM_DIR)/iodriver.ini

# Load project config (BUILD_MODE, HW_XXX_READY flags)
include $(TOP)/$(CUSTOM_DIR)/config

# Common include paths
CFLAGS_INC += -I $(TOP)/$(CUSTOM_DIR)/inc
CFLAGS_INC += -I $(TOP)/$(CUSTOM_DIR)/demo/inc

ifeq ($(BUILD_MODE), demo)

DEMO_NAME ?= hardware

ifeq ($(DEMO_NAME), hardware)

CUSTOM_SRC := $(CUSTOM_DIR)/demo/src
CUSTOM_COBJSTEMP := $(CUSTOM_SRC)/0demo_main.o

BUILD_DRIVER_LCD_EN ?= y
BUILD_DRIVER_WS2812B_EN ?= y
BUILD_DRIVER_CAMERA_EN ?= y
BUILD_DRIVER_TP_EN ?= y

ifeq ($(HWDEMO_KEY_EN), y)
CUSTOM_COBJSTEMP += $(CUSTOM_SRC)/demo_key.o
CFLAGS_DEFS += -DHWDEMO_KEY_EN
endif

ifeq ($(HWDEMO_LCD_EN), y)
CUSTOM_COBJSTEMP += $(CUSTOM_SRC)/demo_lcd.o
CFLAGS_DEFS += -DHWDEMO_LCD_EN
endif

ifeq ($(HWDEMO_CAMERA_EN), y)
CUSTOM_COBJSTEMP += $(CUSTOM_SRC)/demo_camera.o
CFLAGS_DEFS += -DHWDEMO_CAMERA_EN
endif

ifeq ($(HWDEMO_LCD_SSD1306_EN), y)
CUSTOM_COBJSTEMP += $(CUSTOM_SRC)/demo_lcd_ssd1306.o
CFLAGS_DEFS += -DHWDEMO_LCD_SSD1306_EN
endif

ifeq ($(HWDEMO_TP_EN), y)
CUSTOM_COBJSTEMP += $(CUSTOM_SRC)/demo_tp.o
CFLAGS_DEFS += -DHWDEMO_TP_EN
endif

ifeq ($(HWDEMO_SOUND_EN), y)
CUSTOM_COBJSTEMP += $(CUSTOM_SRC)/demo_sound.o
CFLAGS_DEFS += -DHWDEMO_SOUND_EN
endif

ifeq ($(HWDEMO_WS2812B_EN), y)
CUSTOM_COBJSTEMP += $(CUSTOM_SRC)/demo_ws2812b.o
CFLAGS_DEFS += -DHWDEMO_WS2812B_EN
endif

else ifeq ($(DEMO_NAME), demo_zhongyi_ai)

CUSTOM_SRC := $(CUSTOM_DIR)/demo/src/demo_zhongyi_ai/src
CUSTOM_INC := $(CUSTOM_DIR)/demo/src/demo_zhongyi_ai/inc
CFLAGS_INC += -I $(TOP)/$(CUSTOM_INC)
CUSTOM_COBJSTEMP := $(patsubst $(TOP)/%.c,%.o,$(wildcard $(TOP)/$(CUSTOM_SRC)/*.c))
PP_FILES += $(wildcard $(TOP)/$(CUSTOM_SRC)/*.c)

else ifeq ($(DEMO_NAME), demo_3a)

include $(TOP)/$(CUSTOM_DIR)/demo/src/demo_3a/Makefile

else ifeq ($(DEMO_NAME), demo_watch)

include $(TOP)/$(CUSTOM_DIR)/demo/src/demo_watch/Makefile

else
$(error Unsupported DEMO_NAME "$(DEMO_NAME)"; use "hardware", "demo_zhongyi_ai", "demo_3a", or "demo_watch")
endif

else

CUSTOM_SRC := $(CUSTOM_DIR)/app/src
CUSTOM_COBJSTEMP := $(CUSTOM_SRC)/user_main.o

endif

CUSTOM_COBJS := $(addprefix $(BUILDDIR)/, $(CUSTOM_COBJSTEMP))

ifeq ($(TOOLCHAIN),GCC)
libusr-y += lib_NT26FxDx_OpenKit.a

$(BUILDDIR)/lib/libusr/lib_NT26FxDx_OpenKit.a: $(CUSTOM_COBJS)
	@mkdir -p $(dir $@)
	$(ECHO) AR $@
	$(Q)$(AR) -cr $@ $^
endif

endif # APP_VARIANT
