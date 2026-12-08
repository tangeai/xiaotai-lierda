TIRTC_BASE_PROFILE ?= openkit
include $(TOP)/$(CUSTOM_DIR)/base_package_command.mk
TIRTC_BASE_MAKE_PLAN := $(BUILDDIR)/tirtc-base-profile.mk
TIRTC_BASE_READY := $(shell $(TIRTC_BASE_COMMAND) --make-output "$(TIRTC_BASE_MAKE_PLAN)" && printf ok)
ifneq ($(TIRTC_BASE_READY),ok)
$(error Cannot select the OpenKit bottom package or partition layout; see the profile error above)
endif
include $(TIRTC_BASE_MAKE_PLAN)
ifneq ($(TIRTC_BASE_LAYOUT_SUFFIX),$(TIRTC_LAYOUT_SUFFIX))
$(error Partition layout changed during build selection; rerun the build)
endif
override BASEPKG_MDM_DIR := $(TOP)/$(TIRTC_BASE_DIR)

ifeq ($(TIRTC_BASE_LEGACY_SOCKET_CB),n)
# The new PM base exports shared errno and has no legacy registration entry.
TIRTC_BASE_SOCKET_SOURCE := $(TOP)/$(CUSTOM_DIR)/base_package_socket_compat.c
LDFLAGS += -Wl,--wrap=Liot_SetAppSockErrnoCB
endif

# Isolated output directories prevent reusing a boot header or pack map
# generated for a different filesystem boundary.
$(BUILDDIR)/mem_map.txt $(BUILDDIR)/$(BINNAME).elf: $(TIRTC_BASE_MAKE_PLAN)
$(BUILDDIR)/components/kernel/core/main.o $(BUILDDIR)/components/kernel/core/main.pp: $(TIRTC_BASE_MAKE_PLAN)
