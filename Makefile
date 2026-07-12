.PHONY: help install test test-integration validate doctor build-debian-arm64 build-ubuntu-riscv64 image clean

PYTHON ?= python3
CONFIG ?= devices/demo-arm64/device.yaml
ROOTFS_DISTRIBUTION ?=
ROOTFS_PROFILE ?=
ROOTFS_DISTRIBUTION_ARG := $(if $(ROOTFS_DISTRIBUTION),--rootfs-distribution $(ROOTFS_DISTRIBUTION),)
ROOTFS_PROFILE_ARG := $(if $(ROOTFS_PROFILE),--rootfs-profile $(ROOTFS_PROFILE),)
ROOTFS_ARGS := $(ROOTFS_DISTRIBUTION_ARG) $(ROOTFS_PROFILE_ARG)

help:
	@echo "make install                 Install the CLI in .venv"
	@echo "make test                    Run the test suite"
	@echo "make test-integration ROOTFS=prebuilt/debian/trixie/arm64/...tar.zst"
	@echo "make validate CONFIG=...     Validate a configuration"
	@echo "make doctor CONFIG=...       Check host capabilities"
	@echo "make build-debian-arm64      Build the Debian example"
	@echo "make build-ubuntu-riscv64    Build the Ubuntu example"
	@echo "make image ROOTFS=...        Convert an archive to sparse ext4"

install:
	$(PYTHON) -m venv .venv
	.venv/bin/pip install -e .

test:
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests -v

test-integration:
	test -n "$(ROOTFS)"
	ROOTFS_INTEGRATION_BASE="$(abspath $(ROOTFS))" PYTHONPATH=src \
		$(PYTHON) -m unittest tests.test_device_install_integration -v

validate:
	PYTHONPATH=src $(PYTHON) -m builder validate -c $(CONFIG) $(ROOTFS_ARGS)

doctor:
	PYTHONPATH=src $(PYTHON) -m builder doctor -c $(CONFIG) $(ROOTFS_ARGS)

build-debian-arm64:
	PYTHONPATH=src $(PYTHON) -m builder -v build -c devices/demo-arm64/device.yaml --rootfs-distribution debian $(ROOTFS_PROFILE_ARG)

build-ubuntu-riscv64:
	PYTHONPATH=src $(PYTHON) -m builder -v build -c devices/demo-riscv64/device.yaml --rootfs-distribution ubuntu $(ROOTFS_PROFILE_ARG)

image:
	PYTHONPATH=src $(PYTHON) -m builder -v image -c $(CONFIG) $(ROOTFS_ARGS) --rootfs $(ROOTFS)

clean:
	rm -rf .work out build
