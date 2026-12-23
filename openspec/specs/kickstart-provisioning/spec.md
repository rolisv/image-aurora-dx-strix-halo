# kickstart-provisioning Specification

## Purpose

Defines the canonical, secret-free Anaconda Kickstart for `aurora-dx-strix-halo` and its deterministic rendering and validation into both netinst and `bootc-image-builder` (BIB) `anaconda-iso` installer artifacts.

## Requirements

### Requirement: Canonical secret-free Kickstart
The repository SHALL provide a canonical Anaconda Kickstart file at `kickstart/aurora-dx-strix-halo.ks` that performs an unattended text-mode single-disk GPT/BTRFS installation with DHCP networking, locked root, and `reboot --eject`, without containing credentials, extra kernel arguments, or a `bootc`/`ostreecontainer` install command.

#### Scenario: Canonical file structure
- **WHEN** `kickstart/aurora-dx-strix-halo.ks` is inspected
- **THEN** it includes `text --non-interactive`, `lang`, `keyboard`, `timezone America/New_York --utc`, `network --bootproto=dhcp --device=link --activate --onboot=on`, `zerombr`, `clearpart --all --initlabel --disklabel=gpt`, `autopart --type=btrfs`, `rootpw --lock`, and `reboot --eject`, and omits any X server / `xconfig` directives (KDE Plasma is Wayland-only)

#### Scenario: No secrets, kargs, or install source in canonical file
- **WHEN** `kickstart/aurora-dx-strix-halo.ks` is inspected
- **THEN** it contains no hardcoded usernames, real password hashes, or credentials, no `bootloader --append` kernel arguments (Strix Halo kargs come from the image's `system_files/usr/lib/bootc/kargs.d/20-strix-halo.toml`), no X server / `xconfig` directives, and no `bootc` or `ostreecontainer` install command

### Requirement: Netinst Kickstart rendering
The rendering tool SHALL generate a gitignored netinst Kickstart at `output/kickstart/netinst.ks` from the canonical file by appending a `bootc` install command targeting `ghcr.io/rolisv/aurora-dx-strix-halo:latest`, supporting an optional untracked local overlay for non-hardcoded user credentials, and appending a `%post` running `systemctl set-default graphical.target` (without X server directives).

#### Scenario: Default netinst render
- **WHEN** the renderer runs without a local overlay
- **THEN** it writes `output/kickstart/netinst.ks` containing the canonical Kickstart body followed by `bootc --source-imgref=registry:ghcr.io/rolisv/aurora-dx-strix-halo:latest --target-imgref=ghcr.io/rolisv/aurora-dx-strix-halo:latest` and `%post` running `systemctl set-default graphical.target` and conditionally creating `/etc/plasma-setup-done` when a regular user (`1000 <= UID < 65534`) exists

#### Scenario: Netinst render with untracked local overlay
- **WHEN** the renderer runs with a local overlay file supplied
- **THEN** the overlay contents are placed before `%post` in `output/kickstart/netinst.ks`, gitignored `output/kickstart/iso.local.toml` (mode `0600`) is also rendered with the overlay, and the tracked canonical file and `disk_config/iso.toml` remain free of usernames and credentials

### Requirement: Non-hardcoded local user overlay generation
The repository SHALL provide a helper (`scripts/create-ks-user-overlay.py`) that generates a gitignored, mode-`0600` Kickstart user overlay (`output/kickstart/local-user.ks`) with supplementary groups defaulting to `wheel,render` from environment variables (`KS_USER`, `KS_GROUPS`, `KS_PASSWORD` or `KS_PASSWORD_HASH`) or interactive hidden prompts, hashing plaintext passwords via `mkpasswd` (yescrypt) or `openssl` (SHA-512) over stdin.

#### Scenario: Non-interactive overlay generation via env vars
- **WHEN** `scripts/create-ks-user-overlay.py` runs with `KS_USER` and `KS_PASSWORD` (or `KS_PASSWORD_HASH`) set
- **THEN** it writes `output/kickstart/local-user.ks` with mode `0600` containing `user --name=<user> --groups=wheel,render --iscrypted --password='<hash>'` without passing plaintext passwords on argv or modifying tracked files

### Requirement: BIB installer configuration rendering
The rendering tool SHALL generate the tracked BIB configuration at `disk_config/iso.toml` from the canonical Kickstart without adding a `bootc` install command or credentials, preserving the KDE installer module settings from `disk_config/iso-kde.toml` and adding a `%post` running `systemctl set-default graphical.target` and `bootc switch` to `ghcr.io/rolisv/aurora-dx-strix-halo:latest`.

#### Scenario: Active ISO configuration replaces template reference
- **WHEN** `disk_config/iso.toml` is rendered
- **THEN** it enables the KDE Anaconda module set, disables `org.fedoraproject.Anaconda.Modules.Subscription`, embeds the canonical Kickstart under `[customizations.installer.kickstart].contents`, includes a `%post` running `systemctl set-default graphical.target`, conditionally creating `/etc/plasma-setup-done` when a regular user (`1000 <= UID < 65534`) exists, and running `bootc switch --mutate-in-place --transport registry ghcr.io/rolisv/aurora-dx-strix-halo:latest`, contains no X server / `xconfig` directives, and contains no reference to `ghcr.io/ublue-os/image-template:latest`

#### Scenario: No duplicate install command for BIB
- **WHEN** `disk_config/iso.toml` is rendered
- **THEN** its embedded Kickstart omits any `bootc` or `ostreecontainer` install command so BIB can inject the offline payload command itself

### Requirement: Kickstart validation and drift detection
The repository SHALL support automated validation of both rendered Kickstarts against Fedora 45 syntax rules, TOML parsing of `disk_config/iso.toml`, and drift detection ensuring the tracked `disk_config/iso.toml` matches fresh renderer output.

#### Scenario: Valid rendered outputs
- **WHEN** validation is run after rendering
- **THEN** `ksvalidator -v F45` exits zero for both `output/kickstart/netinst.ks` and the Kickstart extracted from `disk_config/iso.toml`, `disk_config/iso.toml` parses as valid TOML, and the drift check passes

#### Scenario: Stale tracked `disk_config/iso.toml`
- **WHEN** `kickstart/aurora-dx-strix-halo.ks` or the renderer changes without regenerating `disk_config/iso.toml`
- **THEN** the drift check exits non-zero and reports the mismatch
