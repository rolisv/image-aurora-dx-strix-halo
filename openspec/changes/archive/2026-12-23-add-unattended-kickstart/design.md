# Design

## Context

See `proposal.md` for motivation and scope. Current repository state observed during planning:

- Official Aurora ISOs (`aurora-*-x86_64.iso` from `dl.getaurora.dev`) are live ISOs built with Titanoboa; Anaconda's `liveinst` explicitly rejects `inst.ks` on live media and falls back to interactive mode. Only an **installer ISO** (stock Fedora 45 Everything netinst or BIB `anaconda-iso`) can consume a Kickstart.
- `image-template.env` defines `IMAGE_NAME=aurora-dx-strix-halo`, `REPO_ORGANIZATION="rolisv"`, `DEFAULT_TAG="latest"`, and `BIB_IMAGE="quay.io/centos-bootc/bootc-image-builder:latest"`.
- `disk_config/iso.toml` does not exist yet even though `Justfile` (`build-iso`, `rebuild-iso`, `run-vm-iso`) and `.github/workflows/build-disk.yml` reference it. `disk_config/iso-kde.toml` and `disk_config/iso-gnome.toml` still point at `ghcr.io/ublue-os/image-template:latest`.
- `mise.toml` declares `"pypi:pykickstart" = "3"` (currently 3.78 on `PATH` via mise shim, with `F45` supported) and `python = "3.15"`, `jq`, `just`, `shellcheck`, `shfmt`, `uv`. There is no `.venv/` directory in the repository.
- On the current Arch/CachyOS dev host, `qemu-system-x86_64`, `quickemu`, `/usr/share/edk2/x64/OVMF_CODE.4m.fd`, and `/usr/share/edk2/x64/OVMF_VARS.4m.fd` are installed; `mkksiso` is not.
- `output` is already listed in `.gitignore`.
- Baked image configuration already present under `system_files/`:
  - `system_files/usr/lib/bootc/kargs.d/20-strix-halo.toml`: `iommu=pt`, `ttm.pages_limit=12582912` (`x86_64`)
  - `system_files/etc/security/limits.d/99-amdxdna.conf`: `* soft/hard memlock unlimited`
  - `system_files/usr/lib/systemd/system/snapper-home-init.service`: initializes `/var/home` snapper config once

## Goals / Non-Goals

**Goals:**
- Single source of truth (`kickstart/aurora-dx-strix-halo.ks`) feeding both netinst and BIB `anaconda-iso` installs with zero duplicated Kickstart logic.
- Fast inner iteration loop (minutes, no rootful Podman or BIB ISO rebuild) with deterministic logs and exit status.
- End-to-end validation of the actual BIB `output/bootiso/install.iso` in Quickemu before bare-metal testing.
- Zero committed credentials or secret hashes.

**Non-Goals:**
- Changing CI workflows or fixing pre-existing `build-disk.yml` discrepancies.
- Replacing `disk_config/iso-kde.toml` or `disk_config/iso-gnome.toml` (only creating the active `disk_config/iso.toml` referenced by `Justfile` and `build-disk.yml`).
- Custom partitioning, LUKS encryption, or bare-metal `%pre` disk guards (deferred to bare-metal follow-up).

## Decisions

### 1. Canonical Kickstart without `bootc` install command or kargs
- **Choice**: Store shared unattended directives in `kickstart/aurora-dx-strix-halo.ks` and exclude both `bootc`/`ostreecontainer` install commands and `bootloader --append` kernel arguments.
- **Rationale**: BIB injects its own offline payload install command for `anaconda-iso`, whereas netinst requires `bootc --source-imgref=registry:... --target-imgref=...`. Strix Halo kargs are already baked into the image via `system_files/usr/lib/bootc/kargs.d/20-strix-halo.toml`, so duplicating them in Kickstart would create drift.
- **Alternatives considered**: Maintaining two separate Kickstart files (rejected due to drift risk).

### 2. Python renderer producing `netinst.ks`, `disk_config/iso.toml`, and optional `iso.local.toml`
- **Choice**: Implement `scripts/render-kickstart.py` (stdlib-only Python, using `tomllib` for TOML verification) that reads `kickstart/aurora-dx-strix-halo.ks` and writes:
  - `output/kickstart/netinst.ks`: canonical body + `bootc --source-imgref=registry:ghcr.io/rolisv/aurora-dx-strix-halo:latest --target-imgref=ghcr.io/rolisv/aurora-dx-strix-halo:latest` + optional untracked local overlay + `%post` `systemctl set-default graphical.target` (no X server / `xconfig` directives — KDE Plasma is Wayland-only).
  - `disk_config/iso.toml`: mirrors `disk_config/iso-kde.toml`'s `[customizations.installer.modules]` block (KDE modules enabled, `Subscription` disabled), embeds the canonical Kickstart body under `[customizations.installer.kickstart].contents`, and appends `%post` with `systemctl set-default graphical.target` and `bootc switch --mutate-in-place --transport registry ghcr.io/rolisv/aurora-dx-strix-halo:latest`. Always secret-free.
  - `output/kickstart/iso.local.toml` (gitignored, mode `0600`): written only when `--overlay` is supplied, embedding the untracked local overlay before `%post` so local BIB ISO builds can create a non-hardcoded user without dirtying tracked `disk_config/iso.toml`.
  - Support a `--check` mode (or comparison step) so `just validate-ks` fails if tracked `disk_config/iso.toml` drifts from the canonical source.
- **Rationale**: `tomllib` is built into Python 3.15 (declared in `mise.toml`), keeping the renderer dependency-free and making string escaping for TOML triple-quoted literals reliable and checkable.
- **Alternatives considered**: Shell script with `envsubst`/heredocs (harder to validate TOML round-trips cleanly).

### 3. Use `ksvalidator` from `PATH` (mise), not `.venv/bin/ksvalidator`
- **Choice**: Call `ksvalidator -v F45` from `PATH` (provided by `mise.toml`'s `"pypi:pykickstart" = "3"`).
- **Rationale**: The repo's `.venv/` directory no longer exists after commit `58b1122` moved tool dependencies into `mise.toml`, where `pykickstart` 3.78 is installed globally for the project and supports `F45`.
- **Alternatives considered**: Recreating `.venv/` (unnecessary duplication with `mise.toml`).

### 4. Two-tier test architecture: headless plain QEMU + Quickemu
- **Choice**:
  - **Tier 1 (inner loop)**: `scripts/test-kickstart.sh` caches `output/test/Fedora-Everything-netinst-x86_64-45-1.4.iso` (verified against `Fedora-Everything-45-1.4-x86_64-CHECKSUM`), injects `output/kickstart/netinst.ks` and `console=ttyS0,115200n8 inst.text` with `mkksiso` into `output/test/aurora-ks-test.iso`, creates a fresh sparse 64G qcow2 disk and per-run `OVMF_VARS.4m.fd` copy, and boots headless `qemu-system-x86_64` (`-machine q35,accel=kvm -cpu host -smp 4 -m 8G`, OVMF pflash, virtio-blk disk, CD-ROM ISO, user-mode network, `-display none -serial file:output/test/serial.log -no-reboot`) with a 20–30 minute timeout.
  - **Tier 2 (final smoke test)**: After Tier 1 passes, build `output/bootiso/install.iso` via `just build-iso` / `just rebuild-iso` (rootful Podman) and boot it via Quickemu using gitignored `output/quickemu/aurora-install.conf` (UEFI, KVM, 4 vCPUs, 8G RAM, 64G disk, `tpm="off"`, `secureboot="off"`).
- **Rationale**: Quickemu has no flag to append kernel arguments (forcing manual GRUB edits for external `inst.ks=`), and BIB ISO rebuilds are slow. Plain QEMU + netinst + `mkksiso` enables fast, fully automated, headless iteration with serial logs and deterministic exit via `reboot --eject` + `-no-reboot`.
- **Why Tier 2 still requires `sudo` / rootful Podman**: Unlike Tier 1's userspace `mkksiso` flow, BIB's `iso`/`anaconda-iso` manifest (`bootiso-tree` → `org.osbuild.mkfs.fat` and `org.osbuild.copy`) uses `org.osbuild.loopback` + kernel `org.osbuild.fat` mounts for `images/efiboot.img`, `build` runs `org.osbuild.selinux` (`setfiles`), and `org.osbuild.skopeo` reads from `/var/lib/containers/storage`. Upstream experimental `--in-vm` does not solve this for `iso`/`anaconda-iso`: `bootc-image-builder` rejects `--in-vm` (`cgwalters-forge/tracker#105`), `image-builder build --in-vm` only wraps an `image` pipeline (not `build`, and `anaconda-iso` has no `image` pipeline), and non-root `virtiofsd` cannot set unknown SELinux labels (`osbuild/image-builder#2425`; `osbuild-add-selinux-labels` from `osbuild#2552` still requires root once per host).
- **Alternatives considered**: Quickemu for both tiers (rejected because external `inst.ks=` requires manual GRUB interaction and BIB rebuilds slow down iteration).

### 5. Rootless Fedora 46 minimal Podman tool image for `mkksiso`
- **Choice**: When `mkksiso` is missing from `PATH`, build/cache a small rootless Podman image from `quay.io/fedora/fedora-minimal:46` installing `lorax-mkksiso` (decoupled from the target Fedora 45 netinst `FEDORA_RELEASE`), and run `mkksiso` directly inside it with no custom `mkefiboot` wrapper script, mounting the repo/output directory. Use host `mkksiso` directly if available.
- **Rationale**: Arch/CachyOS lacks `mkksiso` natively. Fedora 45's `lorax-45.4-1.fc45` still requires root/loop devices to rebuild embedded EFI boot images (PR #1536 only backported the fix to `rhel10-branch`), whereas upstream `weldr/lorax` PR #1535 (shipped in `lorax` 46.2-1; `46.4-1.fc46` in Fedora 46/Rawhide) rebuilds them natively in userspace with `mkfs.fat` and `mtools` and removes the unconditional root check. `lorax` 46.3-1 also split out `lorax-mkksiso` with `mtools`, `dosfstools`, `xorriso`, and `isomd5sum` declared as RPM dependencies via `lorax-pylorax`. Using `quay.io/fedora/fedora-minimal:46` (~60 MB compressed base layer) keeps the tool image lean and removes the need for a custom `mkefiboot-rootless` workaround. Note: this only removes root requirements for `mkksiso` (Tier 1); `bootc-image-builder` (Tier 2) still requires rootful Podman.

### 6. Overlay pattern for non-hardcoded user credentials and Wayland graphical target
- **Choice**: Keep `lang en_US.UTF-8`, `keyboard --vckeymap=us --xlayouts='us'`, `timezone America/New_York --utc`, and `rootpw --lock` in `kickstart/aurora-dx-strix-halo.ks`, with zero X server / `xconfig` directives (KDE Plasma is Wayland-only). In rendered `%post` blocks, emit `systemctl set-default graphical.target` (because Anaconda `text --non-interactive` otherwise sets `default.target` to `multi-user.target`, leaving `plasmalogin.service` inactive) and touch `/etc/plasma-setup-done` only when `/etc/passwd` contains a regular user (`1000 <= UID < 65534`), so `plasma-setup.service` (`ConditionPathExists=!/etc/plasma-setup-done`) is skipped when a user is pre-created via Kickstart/overlay while still running on userless secret-free installs. Generate untracked local user credentials (`user --name=... --groups=wheel,render --iscrypted --password='...'`, mode `0600`) via `scripts/create-ks-user-overlay.py` (accepting `KS_USER`, `KS_GROUPS`, `KS_PASSWORD` / `KS_PASSWORD_HASH` env vars or interactive hidden prompt, hashing with `mkpasswd --method=yescrypt --stdin` or `openssl passwd -6 -stdin`, with an optional secret-free `.env.kickstart.schema` for `varlock run -p .env.kickstart.schema -- just ks-user-overlay` and gitignored `.env.kickstart.local`). Because Fedora Atomic / Aurora keeps groups such as `render` in `/usr/lib/group` (`nss-altfiles`) rather than `/etc/group` (causing `shadow-utils` `useradd` to fail with exit code 6 during Anaconda install), `scripts/render-kickstart.py` keeps only `wheel` on the Kickstart `user --groups=` line and defers other groups to `%post` (copying missing entries from `getent group <g>` into `/etc/group` before running `usermod -aG`). Apply the overlay only to gitignored `output/kickstart/netinst.ks` and `output/kickstart/iso.local.toml`.
- **Rationale**: Prevents accidental commits of usernames, password hashes, or SSH keys while supporting non-interactive user creation for both Tier 1 netinst and Tier 2 BIB `install.iso` builds and booting cleanly into Wayland `plasmalogin.service`.

### 7. Pre-existing repository discrepancies surfaced (not modified here)
- `Justfile` lines 368, 380, and 434 pass `type="iso"` to `_build-bib` (`--type iso`), whereas `.github/workflows/build-disk.yml` uses `types: anaconda-iso`. Verify during the Tier 2 `just build-iso` task whether the configured `BIB_IMAGE` accepts `--type iso` or requires `anaconda-iso`.
- `.github/workflows/build-disk.yml:27` sets `IMAGE_NAME: ${{ github.event.repository.name }}` (`image-aurora-dx-strix-halo`) instead of `aurora-dx-strix-halo` from `image-template.env` (also noted in `README.md:55`). Out of scope for this change; tracked separately before relying on CI-built ISOs.

### 8. Temporary BIB `--force-repo` workaround for `osbuild/image-builder#2866`
- **Choice**: In `Justfile`'s `_build-bib`, when `type` is `iso` or `anaconda-iso`, read `VERSION_ID` from the target image's `/usr/lib/os-release` and pass `--force-repo` pointing at Fedora's `Everything` release and updates repos.
- **Rationale**: BIB 89+ looks up `anaconda-iso` build-time repos by `os-release` `ID` only (`aurora-45`) instead of `ID_LIKE` (`fedora-45`), causing ISO builds to fail until upstream PR #2904 ships.
- **Trade-off**: `--force-repo` disables GPG signature checks for build-time installer repos. Remove this workaround once the configured `BIB_IMAGE` includes PR #2904.

## Risks / Trade-offs

- **BIB `--force-repo` disables GPG checks** → Build-time installer repos during `just build-iso` / `just rebuild-iso` are not GPG-verified while working around `osbuild/image-builder#2866`. Mitigation: document explicitly in `Justfile`, `README.md`, and here; remove as soon as upstream PR #2904 ships.

- **Destructive disk wipe (`clearpart --all`)** → Safe inside disposable VM scratch disks, dangerous on bare metal with multiple drives. Mitigation: document clearly; add a `%pre` disk-selection/by-id guard before using on the Legion 7a.
- **Fedora 45 netinst URL/checksum drift** → Fedora mirrors may move old compose ISOs or point release `45-1.4` may differ. Mitigation: pin the ISO/checksum filenames as overridable variables in `scripts/test-kickstart.sh` and fail loudly on download or checksum mismatch.
- **GHCR pull latency/flakiness in Tier 1** → Pulling the full image over QEMU user-mode networking may take significant time or fail transiently. Mitigation: 20–30 minute configurable timeout and serial log tail on failure.
- **Shell scripts linted by `just lint` / `just format`** → `scripts/test-kickstart.sh` will be checked by `shellcheck` and `shfmt` via existing `Justfile` recipes. Mitigation: run `just lint` and `just check` during implementation.
- **VM validation blind spots** → VMs cannot test Strix Halo hardware (`amdgpu`/`amdxdna`/NPU, Wi-Fi, input, Secure Boot/MOK enrollment). Mitigation: final bare-metal test on the Lenovo Legion 7a Gen 11 remains mandatory after VM validation passes.
- **Fedora 46 Rawhide churn** → `quay.io/fedora/fedora-minimal:46` currently tracks Fedora Rawhide (`org.opencontainers.image.version=rawhide`), so upstream package changes could occasionally break tool-image builds or `mkksiso`. Mitigation: keep `MKKSISO_BASE_IMAGE` overridable via env var and pin by digest if instability occurs.
- **BIB `--type iso` vs `anaconda-iso`** → If `BIB_IMAGE` rejects `--type iso`, `just build-iso` will need adjustment (handled only if encountered during implementation verification).

## Open Questions

- Exact Fedora 45 Everything netinst compose version/mirror URL (`45-1.4` vs current live mirror filename) — confirm when implementing/running `scripts/test-kickstart.sh` (easily overridden via env var without affecting specs or design).
