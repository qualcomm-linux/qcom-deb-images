# CI follow-ups

Failures that the ci-fixes branch (draft PR #893) and lava-test-plans#147 work around instead of fixing, kept as notes to turn into issues. This file lives only in a HACK commit on `wip/obbardc/ci-fixes` and is never merged.

Each item says where the issue belongs, what fails, the evidence, the workaround in place, and what undoes it. The test runs are qualcomm-linux/qcom-deb-images Actions runs. The job numbers are LAVA jobs on lava.infra.foundries.io.

Before #893 is merged:
- Drop the three HACK commits at the top of `wip/obbardc/ci-fixes`: the PR-build skip, the nightly-builds push trigger, and this file.
- Re-pin lava-test-plans to master once #147 is merged.

Status key: **needs issue**: not reported anywhere yet. **tracked**: an issue already exists. Add a link here once it is filed.

---

## 1. qcs9100-ride-r3: qcom-next forky image resets in a loop during early boot

- **Status:** needs issue. Probably qualcomm-linux/kernel, maybe qcom-deb-images (forky initrd).
- **Symptom:** after flashing, the board silently resets back into XBL 2–5 s after the kernel starts, before the root filesystem is mounted. It does this 16 times until the login times out. There is no panic or oops on the console. The last lines before a reset vary: systemd in the initrd waiting for the root device, or PCIe/GPU probe messages.
- **Kernel:** `7.4.0-rc4+qcom-next-20261201-g7a535f841376`.
- **Evidence:**
  - Run 48304387519, forky boot test, job 694085 on lemans-01: Incomplete.
  - Retry job 696041 on lemans-hyd-01: Incomplete, same pattern.
  - The trixie image of the same build booted on lemans-hyd-01 (job 694107), and lemans-01 passed its next health check. So this is not one bad board but something in the forky image (initrd or userspace) or how this kernel interacts with it.
- **Compare:** monaco-evk had a similar silent reset into XBL in run 46145352752 (job 630353).
- **Workaround:** ci-fixes does not add qcs9100-ride-r3 to `.github/lava-boards.yml`, so no kernel tests it. The commit that added it, c6da0c2f "ci: lava-boards: boot test qcs9100-ride-r3 on qcom-next", is in `backup/ci-fixes-pre-ltp-147-20261209`.
- **Undo:** re-add the board to qcom-next boot once the forky image boots. A first step is to boot the forky image with the trixie initrd, or vice versa, to tell kernel from image.

## 2. monaco-arduino-monza: ath11k PCIe AER error at boot breaks WiFi on some boots

- **Status:** needs issue (qualcomm-linux/kernel, arduino kernel). Related: qcom-deb-images#692, where monaco-evk's WiFi_Firmware_Driver also passes or fails by chance and is excluded in lava-test-plans.
- **Symptom:** a PCIe AER error during boot leaves the QCA2066 WiFi device (ath11k) and the xHCI controller on the same bus unrecoverable, and WiFi_Firmware_Driver fails on the probe error:
  ```
  pcieport 0000:00:00.0: AER: Multiple Uncorrectable (Non-Fatal) Error messages received, first one from 0000:00:00.0
  ath11k_pci 0000:03:00.0: AER: can't recover (no error_detected callback)
  xhci_hcd 0000:04:00.0: AER: can't recover (no error_detected callback)
  pcieport 0000:00:00.0: AER: device recovery failed
  ```
- **Evidence:**
  - Failed in run 48304387519: job 694368 (trixie, ventunoq-01) and job 694411 (forky).
  - Failed in run 48356994379: job 696705 (forky, ventunoq-matthart-production-01).
  - Passed in run 48356994379: job 696652 (trixie, ventunoq-01). The PHY was self-managed and the test passed even though regulatory.db was rejected.
- **Workaround:** lava-test-plans#147, commit 5c46304 "project: qcom-deb-images: disable WiFi_Firmware_Driver on monza".
- **Undo:** remove the exclusion once the AER error no longer occurs at boot. The xHCI controller is hit too, so USB on monza may be affected the same way.

## 3. mahua-crd: the QCC2072 radio on mahua-crd-02 has no board data

- **Status:** needs issue (linux-firmware/firmware-atheros board data, or the lab: the mahua-crd boards carry different radios).
- **Symptom:** on mahua-crd-02, ath12k cannot load the board data for its QCC2072 radio, and WiFi_Firmware_Driver fails:
  ```
  ath12k_wifi7_pci 0004:01:00.0: chip_id 0x21 chip_family 0x4 board_id 0xd soc_id 0x40292100
  ath12k_wifi7_pci 0004:01:00.0: failed to fetch board data for bus=pci,vendor=17cb,device=1112,subsystem-vendor=17cb,subsystem-device=1110,qmi-chip-id=33,qmi-board-id=13 from ...
  ath12k_wifi7_pci 0004:01:00.0: failed to fetch board.bin from QCC2072/hw1.0
  ath12k_wifi7_pci 0004:01:00.0: qmi failed to load board data file:-2
  ```
  `board-2.bin` has no entry for board-id 13, and there is no fallback `board.bin`. The radio also runs older WLAN firmware (built 2024-09-11).
- **Depends on the board, not the suite:** mahua-crd-03 has a different radio (chip_id 0x2, board_id 0x10f, firmware built 2026-03-06) and passes.
- **Evidence:**
  - mahua-crd-02 failed: job 694956 (trixie, run 48304387519) and job 697001 (forky, run 48356994379).
  - mahua-crd-03 passed: job 695079 (forky, run 48304387519).
  - An earlier note here blamed the trixie firmware. That was wrong.
- **Workaround:** lava-test-plans#147 commit ecd7362 "project: qcom-deb-images: disable WiFi_Firmware_Driver on mahua-crd". ci-fixes no longer has a mahua known-failures entry.
- **Undo:** remove the exclusion once the QCC2072 board-id 13 has board data, or once the lab's mahua-crd boards all carry the same radio.

## 4. regulatory.db is rejected by every non-Debian kernel

- **Status:** tracked, fix in qualcomm-linux/qcom-deb-images#863.
- **Symptom:** `cfg80211: loaded regulatory.db is malformed or signature is missing/invalid` on every board running a non-Debian kernel. wireless-regdb selects the copy signed by Debian, which only Debian kernels trust.
- **Since testkit-2026.12.06:** WiFi_Firmware_Driver still logs this but passes once the driver is ready. It passed on glymur-crd, eliza-cqs-evk-emmc, purwa-iot-evk and mahua-crd-03 in run 48304387519. So it no longer needs a known failure, and ci-fixes no longer lists it.
- **Undo:** nothing to undo; merge #863.

## 5. glymur-crd: fastrpc_test panics the kernel and hangs the job

- **Status:** needs issue (qualcomm-linux/kernel; mainline and qcom-next).
- **Symptom:** the signed ADSP run of fastrpc_test panics after
  ```
  qcom,fastrpc-cb 6800000.remoteproc:glink-edge:fastrpc:compute-cb@5: unmmap	pt 0x5000000ff400000 ERROR
  ```
  This is followed by a NULL pointer dereference or an SP/PC alignment fault. The test shell then hits its timeout and every later test in the job is lost.
- **Kernels and suites:**
  - Mainline on both suites.
  - qcom-next on forky.
  - qcom-next on trixie: the ADSP run passed and the CDSP run failed on an mmap error.
- **Evidence:**
  - Run 45679976070.
  - Run 48304387519: Incomplete jobs 694682, 694644, 694669 and 694751, 6 failures per mainline/linux-next leg.
- **Workaround:** lava-test-plans#147 commit fd936c5 "disable fastrpc_test on glymur-crd and monza".
- **Undo:** remove the exclusion once fastrpc_test no longer panics glymur.

## 6. fastrpc_test fails by chance on rb1, rb3gen2, imola, qcs9100 and monza, and hangs qcs615

- **Status:** needs issue (probably qualcomm-linux/kernel; fastrpc compute context bank mapping).
- **Symptom:** since testkit-2026.11.15, fastrpc_test fails on any FastRPC error in dmesg. On some boots the compute context banks log mmap/unmap errors, even when the test program succeeded:
  ```
  platform a300000.remoteproc:glink-edge:fastrpc:compute-cb@2: unmmap	pt 0x2ff400000 ERROR
  platform ab00000.remoteproc:glink-edge:fastrpc:compute-cb@4: mem mmap error, fd 15, vaddr ff81d7fa4000, size 4096
  ```
- **Evidence:** in runs 44951088081, 45215781520 and 45261771961:

  | Board | Failed |
  |---|---|
  | qrb2210-rb1 | 3 of 6 linux-next jobs |
  | qcs6490-rb3gen2 | 1 of about 8 jobs each with qcom-next, linux-next and mainline |
  | qrb2210-arduino-imola | 1 of 6 jobs |
  | qcs9100-ride-r3 | 1 of 7 jobs |

  The same images passed on the other boots.
- **Other failures on the same test:**
  - monaco-arduino-monza (arduino, trixie): the unsigned CDSP run could not create a FastRPC session (`0x80000416`). The same image passed on forky.
  - qcs6490-rb3gen2 (linux-next trixie, job 694676 on rb3g2-01, run 48304387519): fastrpc_test_cdsp failed to load the unsigned PD `libhap_example.so` with `0x80000600`. This is different from the CDSP start `-110` timeout seen on rb3g2-matthart-production-01.
- **qcs615-ride hang (qcom-next, trixie):**
  - In job 696991 (run 48356994379), the signed ADSP run (`fastrpc_test -d 0 -U 0`) left CPU 5 stuck in the kernel: `rcu: INFO: rcu_preempt self-detected stall on CPU`. The stall repeated until the 1200 s test timeout, and every later test was lost.
  - The console printed no stack.
  - With qcom-next it passed in the other three jobs of runs 48304387519 and 48356994379.
  - With the stock Debian kernel, both domains fail every time (qcom-deb-images#696).
- **Workaround:** lava-test-plans#147 commits 4dc11e6 "disable fastrpc_test on more boards", fd936c5 and 3b55be1 "disable fastrpc_test on qcs615-ride". ci-fixes commit "ci: known-failures: drop entries for tests disabled in lava-test-plans" removes the imola fastrpc_test entry.
- **Effect on ci-fixes:** excluding the test on qcs615-ride removed its debian fastrpc_test known failures. It also dropped the ci-fixes commit "ci: known-failures: list fastrpc_test failures per DSP domain", which only touched qcs615.
- **Undo:** remove the exclusions once fastrpc_test passes reliably. When qcs615-ride is re-enabled, re-add its debian `fastrpc_test_adsp`/`fastrpc_test_cdsp` known failures (qcom-deb-images#696).

## 7. qcs6490-rb3gen2: modem firmware fails to load on some boots

- **Status:** needs issue (qcom-deb-images or firmware packaging; the file is there on other boots).
- **Symptom:** since testkit-2026.11.15, DSP_AudioPD fails on any remoteproc error in dmesg, and on some boots:
  ```
  remoteproc remoteproc0: Direct firmware load for qcom/qcs6490/modem.mbn failed with error -2
  remoteproc remoteproc0: Boot failed: -2
  ```
- **Evidence:**
  - In runs 44951088081, 45215781520 and 45261771961, it failed in 4 of 6 qcom-next, 2 of 6 linux-next and 1 of 6 mainline jobs, on four boards.
  - Run 48304387519: jobs 694676, 694753 and 694681.
- **Workaround:** lava-test-plans#147 commit abc3360 "disable DSP_AudioPD on qcs6490-rb3gen2".
- **Undo:** remove the exclusion once modem.mbn loads on every boot. Error -2 (ENOENT) while the file exists suggests an ordering problem: remoteproc probes before the filesystem holding the firmware is available.

## 8. qrb2210 boards: modem watchdog crash while starting

- **Status:** needs issue (modem firmware / qualcomm-linux/kernel).
- **Symptom:** on qrb2210-rb1 and qrb2210-arduino-imola, the modem crashes while starting on some boots, and DSP_AudioPD fails:
  ```
  qcom_q6v5_pas 6080000.remoteproc: fatal error received: dog_hal_common.c:173:DOG detects stalled initialization, triage with IMAGE OWNER
  remoteproc remoteproc0: crash detected in modem: type fatal error
  ```
- **Evidence:**
  - In runs 44951088081, 45215781520 and 45261771961: 4 of 6 jobs on imola, 3 of 6 linux-next and 1 of 6 qcom-next jobs on rb1.
  - Run 48304387519: job 694370 (imola).
- **Workaround:** lava-test-plans#147 commit 3aaf7f8 "disable DSP_AudioPD on qrb2210 boards".
- **Undo:** remove the exclusion once the modem starts reliably.

## 9. hamoa-iot-evk: qcom-next kernel faults in spi_geni_probe and the boot stalls

- **Status:** tracked, qualcomm-linux/kernel#1584.
- **Symptom:** with qcom-next 7.4.0-rc3, udev-worker takes a synchronous fault in `spi_geni_probe` and the kernel is tainted with a machine check. The root filesystem mounts only after about two minutes, and the ESP is never found. systemd drops to the emergency shell and the login times out after 30 minutes. purwa-iot-evk, from the same SoC family, boots the same kernel.
- **Evidence:** jobs 626111 and 626131 (both suites).
- **Workaround:** hamoa-iot-evk is not in `.github/lava-boards.yml`. The add and drop commits a595419b and eb4eb0dd are in `backup/ci-fixes-pre-ltp-147-20261209`.
- **Undo:** add it to qcom-next boot once a qcom-next kernel boots on it.

## 10. qrb2210-rb1: mainline flash assets do not work

- **Status:** needs issue (mainline daily build / flash assets).
- **Symptom:** in push run 44701459331, qdl stopped with `program_load rawprogram0.xml failed` before talking to the device. This happened on two rb1 boards, for both trixie and forky (jobs 592823 and 592831). The mainline daily workflow never tested rb1.
- **Workaround:** ci-fixes commit "ci: lava-boards: test only rb3gen2 and glymur-crd on mainline" leaves rb1 out of mainline.
- **Undo:** add rb1 to mainline once its flash assets work there.

## 11. monaco-evk: UFS probe fails on about 1 boot in 16 without the kernel-topics fixes

- **Status:** tracked, qualcomm-linux/kernel#758. Fixes are in qualcomm-linux/kernel-topics#1951 and #1977, which are still FROMLIST.
- **Symptom:** ufshcd aborts its first command and the probe fails with `NOP OUT failed -5`, so the root filesystem never appears.
- **Evidence:** in November 2026, 7 of 150 arduino jobs and 8 of 93 linux-next jobs on monaco-evk.
- **Workaround:** ci-fixes commits "ci: lava-boards: stop testing monaco-evk on arduino" and "ci: lava-boards: note why monaco-evk is not tested upstream".
- **Undo:**
  - Arduino: add it back once the arduino branch carries the fixes.
  - linux-next and mainline: add it back once the fixes are merged upstream.

## 12. Boards dropped from kernel flavours, to restore later

- **linux-next:** now tests only qcs6490-rb3gen2, qrb2210-rb1 and glymur-crd. The monaco, imola and shikra boards were dropped. shikra-iqs-evk is now tested by no kernel, and its known failure (fastrpc_test, qcom-deb-images#671) was removed with it.
- **debian:** lemans-evk was dropped. Its known failures went with it, including the two qcom-next entries (cdsp_remoteproc, fastrpc_test). qrb2210-rb1 and glymur-crd were tried, but neither boots the Debian kernel.
- **BT_ON_OFF:** moved into the pre-merge-bt plan by lava-test-plans#117, which this project excludes. Re-add pre-merge-bt and its known failures (qcom-deb-images#645, #670, #719) once the boards have the Bluetooth lab fixture.

## 13. mahua-crd: iris GDSC warning at boot races the LAVA login

- **Status:** tracked, qualcomm-linux/kernel#1587. Add the jobs below to it as data points, and note that it hits more than one board.
- **Symptom:** `video_cc_mvs1_gdsc status stuck at 'off'` WARNING from qcom_iris during boot (udev `v4l_id` / wireplumber opening the video device). It floods the serial console while LAVA sends the login commands. The input is lost and the job times out at the prompt, so every pre-merge test shows as failed.
- **Evidence:**
  - Job 616401 (run 45718837304).
  - Job 696990 (mahua-crd-03, qcom-next trixie, run 48356994379): 21 results lost.
  - Job 697669 (mahua-crd-02, qcom-next trixie, run 48401221102): 18 results lost.
  - Job 698567 (mahua-crd-03, qcom-next trixie, run 48403315461 attempt 2): 18 results lost.
  - The warning is on every mahua boot with qcom-next; only some jobs lose the race.
- **Workaround:** none. It shows as an Incomplete pre-merge job.
- **Undo:** n/a. A fix in the kernel, or LAVA resending login commands, would remove it.

## 14. eliza-cqs-evk-emmc: hotplug and WiFi failed on one boot

- **Status:** watch. Raise an issue if it recurs.
- **Symptom:** in job 696986 (eliza-evk-hyd-04, qcom-next trixie, run 48356994379), two things failed on the same boot:
  - hotplug could not take any CPU offline (`CPUn offline failed with non-EBUSY error`, for CPU0 to CPU7).
  - WiFi_Firmware_Driver timed out: `ath12k_wifi7_pci 0000:01:00.0: failed to set mhi state: POWER_ON(2)` then `failed to start mhi: -110` at 97 s, with no wireless PHY.
- **Evidence:** both tests passed on forky in the same run and on both suites in run 48304387519.
- **Workaround:** none.

## 15. talos-lyra-evk: no DSP libraries, so fastrpc_test fails

- **Status:** tracked in Debian packaging: linux-msm/hexagon-dsp-binaries#99 added the board, and hexagon-dsp-binaries 0~20261124-1 ships it.
- **Symptom:** the ADSP and CDSP come up, but fastrpc_test fails on both domains:
  ```
  [FASTRPC-CAPABILITY] domain=ADSP state=online signed_pd=no unsigned_pd=no support=no support_reason=Missing DSP modules
  No DSP skeleton source found under /usr/share/qcom, skipping autolink.
  fastrpc_test FAIL - ADSP is not ready, selection=cli
  ```
  The package in the image ships only `qcs615/Qualcomm/QCS615-RIDE`. 0~20261124-1 adds `qcs615/Qualcomm/Talos-Lyra-EVK`, which reuses the QCS615-RIDE binaries.
- **Evidence:** run 48403315461 attempt 2 (qcom-next nightly 48405871718), both suites; job 698587 (talos-lyra-evk-hyd-03, forky).
- **Where the package stands (2026-12-10):** 0~20261124-1 is in unstable only. Migration to forky is blocked: too young (1 of 5 days) and a reproducibility regression on every architecture. trixie-backports has 0~20261019-1~bpo13+1.
- **Workaround:** ci-fixes commits "ci: known-failures: add talos-lyra-evk fastrpc failures (trixie)" and "(forky)", for qcom-next.
- **Undo:** drop the forky entries once 0~20261124-1 or later is in forky, and the trixie entries once it is in trixie-backports. A listed test that passes fails the run, so this cannot be left until later.

## 16. monaco-arduino-monza: NULL pointer dereference in q6apm_read

- **Status:** watch (qualcomm-linux/kernel, arduino kernel). Raise an issue if it recurs: `[arduino 7.3][Monaco Arduino Monza] NULL pointer dereference in q6apm_read`.
- **Symptom:** right after login, an Oops at `q6apm_read+0x68` (`event_handler` [q6apm_dai] ← `graph_callback` ← `apr_service_rxwq`) takes the shell prompt with it, and every pre-merge test shows as failed.
- **Kernel:** arduino `7.3.0-g0e30b464d554`.
- **Evidence:** job 697622 (ventunoq-matthart-production-01, arduino trixie, run 48403315461 attempt 1), 16 results lost. 1 of 8 monza jobs in runs 48401221102 and 48403315461; it did not recur in attempt 2.
- **Workaround:** none. It shows as an Incomplete pre-merge job.

## 17. qcs615-ride: RCU stall during boot on qcom-next

- **Status:** watch (qualcomm-linux/kernel, qcom-next). Raise an issue together with the fastrpc_test stall in item 6 (job 696991) if it recurs.
- **Symptom:** `rcu_preempt detected stalls` on CPU 7 at 31 s into boot. CPU 7 does not answer NMIs, around the time `1c08000.pcie` probes. The login then times out after 893 s. No test had run, so fastrpc is not involved here.
- **Kernel:** `7.4.0-rc4` (qcom-next-20261201).
- **Evidence:** job 697712 (qcs615-adp-air-03, qcom-next forky, run 48403315461 attempt 1). 1 of 12 qcs615-ride jobs in runs 48401221102 and 48403315461; it did not recur in attempt 2.
- **Workaround:** none. It shows as an Incomplete pre-merge job.

## 18. Lab and GitHub noise seen once

- **Status:** watch. Not worth an issue unless it repeats.
- **qcs615-ride power-off timeout:** job 698591 (qcs615-adp-air-01, run 48403315461 attempt 2) passed every test, but LAVA's finalize `power-off` timed out after 10 s. This turns the GitHub job red; the summary is not affected. Report it to the lab if it repeats.
- **Summary artifact download:** in the same attempt, qcom-next-forky "Publish summary" failed with `Failed to generate URL to download artifact` (GitHub), and the leg got no summary. Rerunning that job should be enough.
