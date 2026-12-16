# DEBOS_OPTS can be overridden with:
#     make DEBOS_OPTS=... all
# USE_CONTAINER can be set to yes/no/auto (default: auto)
#     make USE_CONTAINER=yes all    # Force container use
#     make USE_CONTAINER=no all     # Force native debos

# To build large images, the debos resource defaults are not sufficient. These
# provide defaults that work for us as universally as we can manage.
# The image recipe unpacks rootfs.tar into the scratch directory before copying
# it into the filesystem image, so the scratch space has to be larger than the
# biggest imagesize we build.
FAKEMACHINE_BACKEND = $(shell [ -c /dev/kvm ] && echo kvm || echo qemu)
FAKEMACHINE_OPTS ?= --fakemachine-backend $(FAKEMACHINE_BACKEND) --memory 1GiB

EXTRA_DEBOS_OPTS ?=
DEBOS_OPTS := $(FAKEMACHINE_OPTS) --scratchsize 12GiB $(EXTRA_DEBOS_OPTS)

# Container support: auto-detect if debos is available, otherwise use container
USE_CONTAINER ?= auto
CONTAINER_IMAGE ?= ghcr.io/go-debos/debos:latest

ifeq ($(USE_CONTAINER),auto)
	ifdef GITHUB_ACTIONS
		# Disable container in GitHub Actions
		USE_CONTAINER := no
	else
		# Local development: enable container if debos not installed
		USE_CONTAINER := $(shell command -v debos >/dev/null 2>&1 && echo no || echo yes)
		ifeq ($(USE_CONTAINER),yes)
$(info debos not found on host system, fallback to docker)
		endif
	endif
endif

ifeq ($(USE_CONTAINER),yes)
	# Only pass --device /dev/kvm if KVM is available on the host; also add
	# the device's owning group so the (non-root) container user may open it
	KVM_DEVICE := $(if $(wildcard /dev/kvm),--device /dev/kvm --group-add $(shell stat -c %g /dev/kvm))
	# Working directory as seen from inside the container
	DEBOS_WORKDIR := /recipes
	DEBOS_RUN := docker run --rm --interactive --tty \
		$(KVM_DEVICE) \
		--user $(shell id -u) --workdir $(DEBOS_WORKDIR) \
		--mount "type=bind,source=$(CURDIR),destination=$(DEBOS_WORKDIR)" \
		--security-opt label=disable \
		$(CONTAINER_IMAGE)
else
	# Working directory for native debos
	DEBOS_WORKDIR := $(CURDIR)
	DEBOS_RUN := debos
endif
DEBOS_CMD := $(DEBOS_RUN) $(DEBOS_OPTS)

# Use http_proxy from the environment, or apt's http_proxy if set, to speed up
# builds.
http_proxy ?= $(shell apt-config dump --format '%v%n' Acquire::http::Proxy)
export http_proxy

.PHONY: all
all: disk-ufs.img disk-sdcard.img

rootfs.tar dtbs.tar.gz: debos-recipes/qualcomm-linux-debian-rootfs.yaml
	$(DEBOS_CMD) $<

DISK_UFS_IMAGES := disk-ufs.img \
	disk-ufs.img1 \
	disk-ufs.img2

$(DISK_UFS_IMAGES): debos-recipes/qualcomm-linux-debian-image.yaml rootfs.tar
	$(DEBOS_CMD) $<

DISK_SDCARD_IMAGES := disk-sdcard.img \
	disk-sdcard.img1 \
	disk-sdcard.img2

$(DISK_SDCARD_IMAGES): debos-recipes/qualcomm-linux-debian-image.yaml rootfs.tar
	$(DEBOS_CMD) -t imagetype:sdcard $<

.PHONY: flash
# The flash recipe only downloads and unpacks files and runs host tools with
# chroot: false, so it doesn't need fakemachine's isolation; running it in
# fakemachine is very slow as all file access goes through 9p. Run it on the
# host (or directly in the container) instead; this means DEBOS_OPTS and
# FAKEMACHINE_OPTS don't apply, but EXTRA_DEBOS_OPTS does.
flash: debos-recipes/qualcomm-linux-debian-flash.yaml dtbs.tar.gz
	$(DEBOS_RUN) --disable-fakemachine $(EXTRA_DEBOS_OPTS) $<

# PYTEST_OPTS can be used to pass extra options to pytest, e.g.:
#     make PYTEST_OPTS=--verbose test
PYTEST_OPTS ?=

# The installer boots the kernel from KERNEL_DEB, a linux-image .deb, and
# installs SUITE, e.g.:
#     make installer KERNEL_DEB=linux-image-custom.deb SUITE=forky
# INSTALLER_OPTS are passed to the installer build script, e.g.:
#     make installer KERNEL_DEB=... INSTALLER_OPTS="--kernel-name qcom-next"
# live-build has to run as root, so the installer targets use sudo unless make
# already runs as root.
KERNEL_DEB ?=
SUITE ?= trixie
INSTALLER_OPTS ?=
INSTALLER_SUDO := $(if $(filter 0,$(shell id -u)),,sudo)

.PHONY: installer
installer:
	@if [ -z "$(KERNEL_DEB)" ]; then \
		echo "Set KERNEL_DEB to the kernel's linux-image .deb" >&2; \
		exit 1; \
	fi
	$(INSTALLER_SUDO) installer/build-installer.sh --suite $(SUITE) $(INSTALLER_OPTS) $(KERNEL_DEB)

.PHONY: clean-installer
clean-installer:
	$(INSTALLER_SUDO) rm -rf installer/build

# run all the tests
.PHONY: test
test: test-qemu test-unit

# boot disk-ufs.img in QEMU and test it
.PHONY: test-qemu
test-qemu: disk-ufs.img
	py.test-3 $(PYTEST_OPTS) ci/qemu_test.py

# unit tests of the scripts; these don't need an image
.PHONY: test-unit
test-unit:
	py.test-3 $(PYTEST_OPTS) --ignore=ci/qemu_test.py ci/

.PHONY: clean
clean:
	rm -f $(DISK_UFS_IMAGES)
	rm -f $(DISK_SDCARD_IMAGES)
	rm -f rootfs.tar
	rm -f dtbs.tar.gz
	rm -f dtb-multidtb.bin
	rm -f dtb-combineddtb.bin

.PHONY: clean-debos
clean-debos:
	rm -rf .debos-*
