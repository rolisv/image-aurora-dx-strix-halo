# kickstart-test-harness Specification

## Purpose

Provides a two-tier local VM validation flow: a fast headless Fedora 45 netinst + `mkksiso` + QEMU inner loop for Kickstart iteration, and a final Quickemu smoke test for the custom BIB `anaconda-iso` installer image.

## Requirements

### Requirement: Cached and verified Fedora 45 netinst ISO
The headless test harness SHALL cache the stock Fedora 45 Everything netinst ISO under gitignored `output/test/` and verify its integrity against the matching Fedora checksum file before building a test ISO.

#### Scenario: First run downloads and verifies ISO
- **WHEN** `output/test/Fedora-Everything-netinst-x86_64-45-1.4.iso` is not present
- **THEN** the harness downloads the ISO and `Fedora-Everything-45-1.4-x86_64-CHECKSUM` into `output/test/` and verifies the checksum before proceeding

#### Scenario: Checksum mismatch aborts run
- **WHEN** the cached or downloaded netinst ISO fails checksum verification
- **THEN** the harness exits non-zero and does not invoke `mkksiso` or QEMU

### Requirement: Portable `mkksiso` ISO injection
The headless test harness SHALL inject the rendered netinst Kickstart and serial console arguments into a test ISO using `mkksiso`, using the host binary when available or falling back to a rootless Fedora 46 minimal Podman tool image based on `quay.io/fedora/fedora-minimal:46` with `lorax-mkksiso` (Lorax >= 46.2 native `mkfs.fat`/`mtools` rootless EFI updates, without loop devices or custom `mkefiboot` wrappers).

#### Scenario: Host lacks `mkksiso`
- **WHEN** `mkksiso` is not present on `PATH`
- **THEN** the harness builds or reuses a cached rootless Podman image based on `quay.io/fedora/fedora-minimal:46` with `lorax-mkksiso` installed (pulling `lorax-mkefiboot`, `lorax-pylorax`, `xorriso`, `mtools`, `dosfstools`, and `isomd5sum`) and executes `mkksiso --ks output/kickstart/netinst.ks --cmdline "console=ttyS0,115200n8 inst.text"` inside it without root, loop devices, or an `mkefiboot` wrapper script to produce `output/test/aurora-ks-test.iso`

#### Scenario: Host provides `mkksiso`
- **WHEN** `mkksiso` is available on `PATH`
- **THEN** the harness runs host `mkksiso` directly with the same Kickstart and cmdline arguments

### Requirement: Headless QEMU unattended install loop
The headless test harness SHALL render and validate `output/kickstart/netinst.ks`, create a fresh sparse 64G qcow2 scratch disk and per-run writable copy of `OVMF_VARS.4m.fd`, and boot `output/test/aurora-ks-test.iso` under headless `qemu-system-x86_64` with KVM, OVMF, user-mode networking, serial logging, `-no-reboot`, and a bounded timeout.

#### Scenario: Successful unattended netinst run
- **WHEN** Anaconda completes the install and executes `reboot --eject` within the configured timeout with no fatal errors or tracebacks in `output/test/serial.log`
- **THEN** QEMU exits cleanly, the scratch disk contains the installed system, and the harness reports success

#### Scenario: Timeout, non-zero exit, or Anaconda failure
- **WHEN** the VM exceeds the configured timeout, QEMU exits non-zero, or `output/test/serial.log` contains a Python traceback or fatal installer error
- **THEN** the harness exits non-zero and prints the tail of `output/test/serial.log`

### Requirement: Custom BIB ISO Quickemu smoke test
The repository workflow SHALL provide a documented, gitignored Quickemu configuration template targeting `output/bootiso/install.iso` with UEFI, KVM, 4 vCPUs, 8G RAM, a 64G scratch disk, and TPM/Secure Boot disabled so the custom BIB installer ISO can be smoke-tested end to end.

#### Scenario: Unattended install from custom BIB ISO
- **WHEN** `just build-iso` has produced `output/bootiso/install.iso` and Quickemu is launched against `output/quickemu/aurora-install.conf` with a fresh scratch disk
- **THEN** the embedded Kickstart drives the install automatically without manual GRUB editing

#### Scenario: Post-install boot verification
- **WHEN** the `iso=` line is removed or commented out after installation and the VM boots from the installed disk
- **THEN** the operator can verify `bootc status` shows `ghcr.io/rolisv/aurora-dx-strix-halo:latest`, `/proc/cmdline` contains the Strix Halo kargs (`iommu=pt`, `ttm.pages_limit=12582912`), `99-amdxdna.conf` limits and `snapper-home-init.service` are present, networking works, and desktop login succeeds
