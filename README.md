# aurora-dx-strix-halo

Custom [bootc](https://github.com/bootc-dev/bootc) image based on `ghcr.io/ublue-os/aurora-dx:latest` for the AMD Strix Halo platform, specifically the **Lenovo Legion 7a Gen 11 (AMD Ryzen AI Max+ 392)** laptop. It is aimed at providing an atomic developer workspace with local AI inference.

Created from [ublue-os/image-template](https://github.com/ublue-os/image-template).

## What's Included

The repository files are the single source of truth for configuration:

- **Base image**: [`Containerfile`](./Containerfile) — derives from `ghcr.io/ublue-os/aurora-dx:latest` and runs `bootc container lint`.
- **Packages & unit enablement**: [`build_files/build.sh`](./build_files/build.sh) — copies `system_files/` into `/`, installs CLI/system/btrfs packages via `dnf5`, and enables system units.
- **Kernel arguments**: [`system_files/usr/lib/bootc/kargs.d/20-strix-halo.toml`](./system_files/usr/lib/bootc/kargs.d/20-strix-halo.toml) — Strix Halo bootc `kargs`.
- **Resource limits**: [`system_files/etc/security/limits.d/99-amdxdna.conf`](./system_files/etc/security/limits.d/99-amdxdna.conf) — `memlock` limits for `amdxdna` / local AI workloads.
- **Snapper for `/var/home`**: [`snapper-home-init.service`](./system_files/usr/lib/systemd/system/snapper-home-init.service) and [`home` config template](./system_files/usr/share/snapper/config-templates/home) — update `ALLOW_USERS` in the template if using a different user.

## Switching to This Image

```bash
sudo bootc switch ghcr.io/rolisv/aurora-dx-strix-halo:latest
```

Reboot to boot into the new deployment. Published images are signed with Cosign ([`cosign.pub`](./cosign.pub)).

## Customizing

- [`Containerfile`](./Containerfile) — base image and build stages.
- [`build_files/build.sh`](./build_files/build.sh) — package installs and systemd unit enablement.
- [`system_files/`](./system_files/) — static files overlaid onto `/`.
- [`image-template.env`](./image-template.env) — image name, registry organization, default tag, and builder image.

## Building & Testing Locally

Required tools: `just`, `podman`, `jq` (plus `shellcheck` and `shfmt` for linting and formatting).

See [`Justfile`](./Justfile) for the full recipe reference:

- `just build [target_image] [tag]` — build the container image.
- `just rechunk [target_image] [tag]` — rechunk with [chunkah](https://github.com/coreos/chunkah) (`just ostree-rechunk` is available as the legacy option).
- `just check`, `just fix`, `just lint`, `just format`, `just clean` — syntax checks, shell linting/formatting, and cleanup.

To test a local build on your host:

```bash
sudo just build
sudo bootc switch --transport containers-storage localhost/aurora-dx-strix-halo:latest
```

Reboot after switching.

## Disk Images & VMs

[`Justfile`](./Justfile) includes `bootc-image-builder` and VM recipes: `build-qcow2`, `rebuild-qcow2`, `run-vm-qcow2`, and `spawn-vm` (along with `raw` and `iso` variants).

> **Note:** `Justfile` and `build-disk.yml` reference `disk_config/iso.toml`, whereas [`disk_config/`](./disk_config/) currently contains `iso-kde.toml` and `iso-gnome.toml` (still pointing to `image-template`). In addition, `build-disk.yml` uses `github.event.repository.name` instead of `IMAGE_NAME`.

## CI Workflows

- [`build.yml`](./.github/workflows/build.yml) — builds, optionally rechunks (when `ENABLE_RECHUNK=true`), pushes to GHCR, and signs with Cosign (`SIGNING_SECRET`).
- [`build-disk.yml`](./.github/workflows/build-disk.yml) — builds `qcow2` and `anaconda-iso` disk images via `bootc-image-builder` (job artifact or optional S3 upload).
- [`cleanup-old-images.yml`](./.github/workflows/cleanup-old-images.yml) — prunes old GHCR versions and orphaned cosign tags.
