#!/bin/sh
# Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause

# generates a modified partitions.conf, a disk-type stamp,
# ptool-partitions.xml, ptool files and contents.xml for target platform and
# parameters

set -eux

# path to ptool tree
QCOM_PTOOL="$1"
# ptool subdir for a particular platform and storage, e.g.
# "qrb2210/emmc-16GB-arduino"
PLATFORM="$2"
# relative path to CDT, to use as filename in the generated files
CDT_FILENAME="$3"
# build id for generated contents.xml
BUILDID="$4"
# disk storage, emmc, nvme, spinor or ufs
DISK_TYPE="$5"
# dtb type: multidtb (shared ../dtb-multidtb-<soc>.bin at ARTIFACTDIR level)
# or combineddtb (local dtb-combineddtb.bin in flash dir); default is
# combineddtb
DTB_TYPE="${6:-combineddtb}"
# SoC id, used to pick the per-SoC ../dtb-multidtb-<soc>.bin; only required for
# the multidtb dtb type
SOC="${7:-}"

# PLATFORM is "<board>/<storage-id>"; boards migrated to the single
# platforms/<board>.yaml format no longer ship a per-storage
# partitions.conf, so detect that file and switch to --platform mode.
BOARD="${PLATFORM%%/*}"
STORAGE_ID="${PLATFORM#*/}"

PLATFORM_YAML="${QCOM_PTOOL}/platforms/${BOARD}.yaml"
if [ ! -e "$PLATFORM_YAML" ]; then
    board_name="${BOARD%-*}"
    if [ "$board_name" != "$BOARD" ] && [ -e "${QCOM_PTOOL}/platforms/${board_name}.yaml" ]; then
        PLATFORM_YAML="${QCOM_PTOOL}/platforms/${board_name}.yaml"
    fi
fi
echo "PLATFORM_YAML=${PLATFORM_YAML}"

case "$DISK_TYPE" in
  emmc|nvme)
    esp="../disk-sdcard.img1"
    rootfs="../disk-sdcard.img2"
    ;;
  ufs)
    esp="../disk-ufs.img1"
    rootfs="../disk-ufs.img2"
    ;;
  spinor)
    # spinor carries firmware only; no OS efi/rootfs partitions
    esp=""
    rootfs=""
    ;;
  *)
    echo "unsupported disk type $DISK_TYPE"
    exit 1
    ;;
esac

case "$DTB_TYPE" in
  multidtb)
    if [ -z "$SOC" ]; then
      echo "multidtb dtb type requires a SoC id (arg 7)"
      exit 1
    fi
    dtb="../dtb-multidtb-${SOC}.bin"
    ;;
  combineddtb)
    dtb="dtb-combineddtb.bin"
    ;;
  *)
    echo "unsupported dtb type $DTB_TYPE"
    exit 1
    ;;
esac

# build a map of partition names from partitions.conf to our names
#
# |--------|--------------|-------------------|-----------------|
# | data   | ptool name   | ptool filename    | debos filename  |
# |--------|--------------|-------------------|-----------------|
# | ESP    | (any)        | efi.bin           | disk-media.img1 |
# | rootfs | rootfs       | rootfs.img        | disk-media.img2 |
# | DTBs   | dtb_a, dtb_b,| dtb.bin           | dtb.bin         |
# |        | dtb,         |                   |                 |
# |        | dtb_BACKUP   |                   |                 |
# | CDTs   | cdt          | unset / per board | from download   |
# |--------|--------------|-------------------|-----------------|
#
# Most layouts name their DTB partitions dtb_a/dtb_b; iq-x7181-evk/spinor
# uses dtb/dtb_BACKUP since
# https://github.com/qualcomm-linux/qcom-ptool/pull/122
#
# The ESP is not mapped by partition name: it goes to whichever partition
# the layout fills with efi.bin, see below.
partition_map="cdt=$(basename "${CDT_FILENAME}")"
partition_map="${partition_map},dtb_a=${dtb}"
partition_map="${partition_map},dtb_b=${dtb}"
partition_map="${partition_map},dtb=${dtb}"
partition_map="${partition_map},dtb_BACKUP=${dtb}"
partition_map="${partition_map},rootfs=${rootfs}"

# qcom-ptool ships as the "qcom_ptool" Python package; run its scripts as
# modules with the tree root on PYTHONPATH so intra-package imports resolve
# without a pip install
export PYTHONPATH="${QCOM_PTOOL}${PYTHONPATH:+:${PYTHONPATH}}"

# map the ESP image to the partition the layout fills with efi.bin; that is
# efi on most boards, but boards booting through abl2esp flash abl2esp to
# efi, where UEFI loads ABL from, and the ESP to another partition (e.g.
# boot on maili-mtp)
map_esp() {
    xmlstarlet ed -L \
        -u '//partition[@filename="efi.bin"]/@filename' -v "${esp}" \
        "$1"
}

# generate ptool-partitions.xml: use platforms/<board>.yaml via --platform
# mode when it exists; otherwise fall
# back to the legacy per-storage partitions.conf
if [ -e "$PLATFORM_YAML" ]; then
    # --platform mode has no per-storage selection; it always writes every
    # storage the board declares to its own <outdir>/<config>/<storage-id>/
    # dir, so generate into a scratch dir and copy out just the one this
    # call needs.
    board_gen="$(mktemp -d)"
    trap 'rm -rf "${board_gen}"' EXIT
    python3 -m qcom_ptool.gen_partition \
        --platform "${PLATFORM_YAML}" \
        -C "${board_gen}" \
        -m "${partition_map}"
    # gen_contents reads the generated partitions.xml, so map it in place
    map_esp "${board_gen}/${BOARD}/${STORAGE_ID}/partitions.xml"
    cp "${board_gen}/${BOARD}/${STORAGE_ID}/partitions.xml" ptool-partitions.xml
else
    python3 -m qcom_ptool.gen_partition \
        -i "${QCOM_PTOOL}/platforms/${PLATFORM}/partitions.conf" \
        -o ptool-partitions.xml \
        -m "${partition_map}"
    map_esp ptool-partitions.xml
fi

# generate contents.xml: use platforms/<board>.yaml via --platform mode
# (reusing the $board_gen scratch dir from the partitions step above) when
# it carries YAML contents: metadata, otherwise fall back to the legacy
# contents.xml.in template.
if [ -e "$PLATFORM_YAML" ]; then
    python3 -m qcom_ptool.gen_contents \
        -o "${board_gen}" \
        -b "${BUILDID}" \
        "${PLATFORM_YAML}" || true
    contents_src="${board_gen}/${BOARD}/${STORAGE_ID}/contents.xml"
    if [ -e "$contents_src" ]; then
        cp "$contents_src" contents.xml
    fi
else
    # generate contents.xml from ptool-partitions.xml and contents.xml.in
    CONTENTS="${QCOM_PTOOL}/platforms/${PLATFORM}/contents.xml.in"
    if [ -e "$CONTENTS" ]; then
        python3 -m qcom_ptool.gen_contents -p ptool-partitions.xml \
            -t "$CONTENTS" \
            -b "$BUILDID" \
            -o contents.xml
    fi
fi

# generate flashing files from qcom-partitions.xml
python3 -m qcom_ptool.ptool -x ptool-partitions.xml
