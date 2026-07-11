.PHONY: help install test test-integration validate doctor build-debian-arm64 build-ubuntu-riscv64 image clean

PYTHON ?= python3
CONFIG ?= configs/debian-arm64.yaml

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
	PYTHONPATH=src $(PYTHON) -m rootfs_builder validate -c $(CONFIG)

doctor:
	PYTHONPATH=src $(PYTHON) -m rootfs_builder doctor -c $(CONFIG)

build-debian-arm64:
	PYTHONPATH=src $(PYTHON) -m rootfs_builder -v build -c configs/debian-arm64.yaml

build-ubuntu-riscv64:
	PYTHONPATH=src $(PYTHON) -m rootfs_builder -v build -c configs/ubuntu-riscv64.yaml

image:
	PYTHONPATH=src $(PYTHON) -m rootfs_builder -v image -c $(CONFIG) --rootfs $(ROOTFS)

clean:
	rm -rf .work out build
