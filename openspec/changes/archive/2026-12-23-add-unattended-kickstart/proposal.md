# Proposal

## Why

The repository currently has no unattended installation configuration for `ghcr.io/rolisv/aurora-dx-strix-halo:latest`: `disk_config/iso.toml` is missing even though `Justfile` and `.github/workflows/build-disk.yml` reference it, and the existing `iso-kde.toml` / `iso-gnome.toml` files still point at `ghcr.io/ublue-os/image-template:latest`. Because the official Aurora ISO is a live ISO built with Titanoboa whose `liveinst` rejects `inst.ks`, automated installs require an installer ISO driven by a Kickstart that works across both a fast local netinst loop and the repo's `bootc-image-builder` (BIB) `anaconda-iso` output.

## What Changes

- Add a canonical, secret-free Anaconda Kickstart at `kickstart/aurora-dx-strix-halo.ks` covering unattended text-mode installation (`text --non-interactive`, `lang en_US.UTF-8`, `keyboard --vckeymap=us --xlayouts='us'`, `timezone America/New_York --utc`, DHCP networking, GPT + single-disk BTRFS `autopart`, locked root with non-hardcoded local-overlay user creation, `reboot --eject`, and no extra kernel args because Strix Halo kargs are baked into the image via `system_files/usr/lib/bootc/kargs.d/20-strix-halo.toml`; no X server / `xconfig` directives because KDE Plasma is Wayland-only).
- Add a renderer (`scripts/render-kickstart.py`) and local user overlay helper (`scripts/create-ks-user-overlay.py`) that produce installer variants from the canonical file:
  - `output/kickstart/netinst.ks` (gitignored): appends the `bootc` install command targeting `ghcr.io/rolisv/aurora-dx-strix-halo:latest`, an optional untracked local user overlay, and `%post` `systemctl set-default graphical.target` (so text-mode installs boot to Wayland `plasmalogin.service` without any X server configuration).
  - `disk_config/iso.toml` (tracked, secret-free): BIB installer config based on `disk_config/iso-kde.toml` (KDE module enable list, Subscription disabled) embedding the canonical Kickstart without a `bootc` install command and adding a `%post` running `systemctl set-default graphical.target` and `bootc switch --mutate-in-place --transport registry ghcr.io/rolisv/aurora-dx-strix-halo:latest`, replacing the stale `image-template` reference for the active ISO config.
  - `output/kickstart/iso.local.toml` (gitignored, mode `0600`): generated alongside `netinst.ks` when `--overlay` is supplied so `just build-iso` can embed a local user (default groups `wheel,render`) and hashed password provided via env vars (`KS_USER`, `KS_GROUPS`, `KS_PASSWORD` / `KS_PASSWORD_HASH`) or interactive hidden prompt without hard-coding credentials in git.
- Add `ksvalidator -v F45` validation (using `ksvalidator` from `mise.toml`'s `pypi:pykickstart` tool on `PATH`), TOML syntax validation for `disk_config/iso.toml`, and optional `Justfile` recipes (`validate-ks`, `test-kickstart`, and a drift check verifying `disk_config/iso.toml` matches the rendered output).
- Add a headless plain-QEMU development harness (`scripts/test-kickstart.sh`) for the fast inner loop using a cached, checksum-verified stock Fedora 45 Everything netinst ISO, `mkksiso` (run via a rootless `quay.io/fedora/fedora-minimal:46` Podman tool image when unavailable on the host, using Lorax >= 46.2's native `mkfs.fat`/`mtools` rootless EFI update path), OVMF/KVM, fresh sparse 64G scratch disk, serial logging, timeout handling, and exit/log checks.
- Document and standardize the final Quickemu smoke-test config under gitignored `output/quickemu/aurora-install.conf` for unattended end-to-end validation of `output/bootiso/install.iso` produced by `just build-iso` / `just rebuild-iso`.

### Non-goals

- Custom BTRFS subvolume layout, LUKS encryption, or bare-metal `%pre` disk-selection guards (noted as follow-ups for Legion 7a bare-metal installs).
- Modifying `build-disk.yml`'s existing `IMAGE_NAME: ${{ github.event.repository.name }}` behavior (pre-existing discrepancy noted in `README.md` and surfaced in `design.md`).
- Validating Strix Halo hardware behavior (`amdgpu`/`amdxdna`/NPU, Wi-Fi, input, Secure Boot/MOK enrollment) inside a VM.

## Capabilities

### New Capabilities
- `kickstart-provisioning`: Canonical secret-free Anaconda Kickstart definition, rendering into netinst and BIB `anaconda-iso` (`disk_config/iso.toml`) variants, and automated validation/drift checks.
- `kickstart-test-harness`: Two-tier local VM verification workflow combining a headless Fedora 45 netinst + `mkksiso` + QEMU inner loop with a Quickemu smoke test of the custom BIB `install.iso`.

### Modified Capabilities
<!-- None; no existing OpenSpec capabilities exist yet. -->

## Impact

- **New files (tracked)**: `kickstart/aurora-dx-strix-halo.ks`, `scripts/render-kickstart.py`, `scripts/create-ks-user-overlay.py`, `scripts/test-kickstart.sh`, `scripts/test_kickstart_tools.py`, `.env.kickstart.schema`, generated `disk_config/iso.toml`.
- **Generated / gitignored artifacts**: `output/kickstart/netinst.ks`, `output/kickstart/local-user.ks`, `output/kickstart/iso.local.toml`, `output/test/` (cached Fedora 45 netinst ISO, checksum, test ISO, scratch disk, OVMF vars, serial log), `output/quickemu/aurora-install.conf`, `output/bootiso/install.iso`, `.env.kickstart.local`.
- **Modified files**: `Justfile` (`validate-ks` rendering into a temp dir + running `scripts/test_kickstart_tools.py`, `ks-user-overlay`, `test-kickstart`, optional `$config` override on `build-iso`/`rebuild-iso`, temporary `--force-repo` workaround for `osbuild/image-builder#2866` in `_build-bib`, and an incidental `SSH_ASKPASS` → `SUDO_ASKPASS` fix in `sudoif`), `.gitignore` (`.env.kickstart.local`), `README.md` (Kickstart & Quickemu workflow docs).
- **CI impact**: Adding `disk_config/iso.toml` enables the existing `.github/workflows/build-disk.yml` path trigger and `anaconda-iso` matrix entry without modifying the workflow (note the existing `IMAGE_NAME` mismatch in that workflow remains separate).
- **Tooling dependencies**: `pykickstart` (`ksvalidator -v F45`, already declared in `mise.toml`), rootless `podman` with `quay.io/fedora/fedora-minimal:46` (`lorax-mkksiso`, which pulls `lorax-mkefiboot`, `lorax-pylorax`, `xorriso`, `mtools`, `dosfstools`, and `isomd5sum`) for `mkksiso` fallback, `qemu-system-x86_64` with KVM and OVMF firmware, and `quickemu` (all present on the current dev host except `mkksiso`). Rootful `podman` is required for `just build-iso` / `just rebuild-iso`.
