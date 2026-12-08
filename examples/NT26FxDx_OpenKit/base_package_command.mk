# Shared by the outer build-directory selection and the product makefiles.
TIRTC_BASE_PYTHON := $(if $(TIRTC_PYTHON),$(TIRTC_PYTHON),$(if $(filter linux,$(BUILD_ENV)),python3,$(if $(PYTHON),$(PYTHON),python)))
TIRTC_BASE_PRODUCT := $(if $(filter nt26f9d0_prodisplay,$(BOARD_PROFILE)),hm-pro,$(APP_VARIANT))
TIRTC_BASE_LAYOUT_OPTION := $(if $(strip $(TIRTC_PARTITION_LAYOUT)),--partition-layout '$(subst ','"'"',$(TIRTC_PARTITION_LAYOUT))')
TIRTC_BASE_COMMAND = "$(TIRTC_BASE_PYTHON)" -B "$(TOP)/examples/NT26FxDx_OpenKit/base_package.py" "$(TOP)" "$(TIRTC_BASE_PROFILE)" "$(TIRTC_BASE_PRODUCT)" $(TIRTC_BASE_LAYOUT_OPTION)
