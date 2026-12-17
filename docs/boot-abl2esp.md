# Booting through abl2esp

During development it may not be possible or practical for a board to boot
an EFI OS loader, such as systemd-boot, directly from its UEFI/ABL, for
example because a UEFI/ABL that supports it isn't available yet. On those
boards, one option is to boot through
[abl2esp](https://github.com/qualcomm/abl2esp) instead. This document
describes what abl2esp is, why it is needed, what it changes in the images
and why it must not be used on production devices.

## What it is

abl2esp is a small UEFI application, written in Rust, intended as a minimal
replacement for Qualcomm's UEFI/ABL (Android Bootloader) during early
development, while a UEFI/ABL that can boot an EFI OS loader isn't ready
yet.

It connects all UEFI drivers, signals ReadyToBoot and EndOfDxe, then loads
and starts the first `\EFI\BOOT\BOOTAA64.EFI` it finds on any FAT
filesystem.

It does nothing else that UEFI/ABL does: there is no A/B slot handling, no
fastboot, no verified boot and no DTB or kernel command line handling.

## Why some boards need it

The UEFI/ABL on most boards this project supports, such as Hamoa, boots the
ESP directly. The current Maili and Hawi UEFI/ABL is configured for the
Android boot flow instead: it always loads an ABL image from the partition
with the ESP type GUID (`C12A7328-F81F-11D2-BA4B-00A0C93EC93B`).

To boot an EFI OS loader such as systemd-boot, that partition carries
abl2esp, and abl2esp chainloads systemd-boot from the ESP.

## What it changes in the images

The [qcom-ptool](https://github.com/qualcomm-linux/qcom-ptool) layouts for
these boards (e.g. `platforms/flavors/maili-ufs.yaml`) swap the usual
partitions:

| Partition | Type GUID    | Content                         |
|-----------|--------------|---------------------------------|
| `efi`     | ESP          | abl2esp (`abl2esp-v7.elf`)      |
| `boot`    | Android boot | ESP (`efi.bin`)                 |

`scripts/gen-ptool.sh` maps the ESP image to whichever partition the layout
fills with `efi.bin`, rather than always to `efi`, so abl2esp stays in `efi`.

The UEFI/ABL does not provide a DTB either, so the disk image needs the
board's DTB for systemd-boot to load it, e.g.:

```
EXTRA_DEBOS_OPTS="-t dtb:qcom/maili-mtp.dtb" make disk-ufs.img
```

## Release binaries

The flash recipe downloads abl2esp from the upstream
[v1.0 release](https://github.com/qualcomm/abl2esp/releases/tag/v1.0), which
ships `abl2esp-v5.elf`, `abl2esp-v6.elf` and `abl2esp-v7.elf`. The suffix is
the MBN signature format, not the abl2esp version: all three contain the
same program, signed for different generations of platforms. Maili and Hawi
use `v7`, like meta-qcom's `ABL_SIGNATURE_VERSION`.

The release binaries are built and signed outside the upstream repository,
so they can't be reproduced from the `v1.0` tag.

## Security

abl2esp is signed with test keys. It only runs on devices without secure
boot; a device with secure boot fused rejects it and doesn't boot.

On the devices where it runs, it boots the first `\EFI\BOOT\BOOTAA64.EFI` it
finds on any FAT filesystem, without any verification. Depending on the
order in which the UEFI/ABL enumerates storage, that may be a USB stick or
SD card rather than the internal ESP. Anyone with physical access to the
board can therefore boot their own code, as they already could by flashing
it through EDL.

abl2esp is a developer convenience. Do not use it on production devices.

## It is temporary

abl2esp is mainly there so that teams can bring up their areas on these
boards before the QLI boot flow is ready. Once the UEFI/ABL supports the QLI
boot flow, the ESP moves back to `efi`, the `boot` partition goes away and
abl2esp is no longer needed: these boards will then boot like the others.
