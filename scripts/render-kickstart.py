#!/usr/bin/env python3
"""Render canonical Kickstart into netinst and BIB anaconda-iso artifacts."""

from __future__ import annotations

import argparse
import difflib
import os
import re
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CANONICAL_KS = REPO_ROOT / "kickstart" / "aurora-dx-strix-halo.ks"
DEFAULT_ISO_BASE_TOML = REPO_ROOT / "disk_config" / "iso-kde.toml"
DEFAULT_ENV_FILE = REPO_ROOT / "image-template.env"
DEFAULT_NETINST_KS = REPO_ROOT / "output" / "kickstart" / "netinst.ks"
DEFAULT_LOCAL_ISO_TOML = REPO_ROOT / "output" / "kickstart" / "iso.local.toml"
DEFAULT_ISO_TOML = REPO_ROOT / "disk_config" / "iso.toml"
POST_GRAPHICAL_TARGET = (
    "systemctl set-default graphical.target\n"
    "if awk -F: '$3 >= 1000 && $3 < 65534 { found=1 } END { exit !found }' /etc/passwd; then\n"
    "    touch /etc/plasma-setup-done\n"
    "fi"
)
IDENT_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")

FORBIDDEN_CANONICAL_PATTERNS = (
    (re.compile(r"(?m)^\s*(?:bootc|ostreecontainer)\b"), "bootc/ostreecontainer install command"),
    (re.compile(r"(?m)^\s*bootloader\b.*--append\b"), "bootloader --append kernel arguments"),
)


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values[key] = val
    return values


def resolve_image_ref(env_file: Path, override: str | None) -> str:
    if override:
        return override
    env = parse_env_file(env_file)
    org = env.get("REPO_ORGANIZATION") or os.environ.get("REPO_ORGANIZATION") or "rolisv"
    name = env.get("IMAGE_NAME") or os.environ.get("IMAGE_NAME") or "aurora-dx-strix-halo"
    tag = env.get("DEFAULT_TAG") or os.environ.get("DEFAULT_TAG") or "latest"
    return f"ghcr.io/{org}/{name}:{tag}"


def load_canonical_ks(path: Path) -> str:
    text = path.read_text(encoding="utf-8").strip()
    for pattern, label in FORBIDDEN_CANONICAL_PATTERNS:
        if pattern.search(text):
            raise ValueError(f"Canonical Kickstart {path} must not contain {label}")
    return text


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def split_overlay_altfile_groups(overlay_text: str) -> tuple[str, list[tuple[str, list[str]]]]:
    """Keep only 'wheel' on Kickstart user lines and defer other groups to %post.

    Fedora Atomic / Aurora keeps groups such as 'render' in /usr/lib/group
    (nss-altfiles) rather than /etc/group, which makes shadow-utils useradd
    fail with exit code 6 during Anaconda user creation.
    """
    out_lines: list[str] = []
    deferred: list[tuple[str, list[str]]] = []

    for line in overlay_text.splitlines():
        if not re.match(r"^\s*user\b", line):
            out_lines.append(line)
            continue

        groups_match = re.search(r"--groups=(\S+)", line)
        name_match = re.search(r"--name=(\S+)", line)
        if not groups_match or not name_match:
            out_lines.append(line)
            continue

        username = _strip_quotes(name_match.group(1))
        if not IDENT_RE.match(username):
            raise ValueError(f"Invalid username in overlay user directive: {username!r}")

        raw_groups = _strip_quotes(groups_match.group(1))
        groups = [g.strip() for g in raw_groups.split(",") if g.strip()]
        for group in groups:
            if not IDENT_RE.match(group):
                raise ValueError(f"Invalid group name in overlay user directive: {group!r}")

        keep_groups = [g for g in groups if g == "wheel"]
        extra_groups = [g for g in groups if g != "wheel"]
        if not extra_groups:
            out_lines.append(line)
            continue

        if keep_groups:
            new_line = re.sub(
                r"--groups=\S+",
                f"--groups={','.join(keep_groups)}",
                line,
                count=1,
            )
        else:
            new_line = re.sub(r"\s*--groups=\S+", "", line, count=1)

        out_lines.append(new_line)
        deferred.append((username, extra_groups))

    return "\n".join(out_lines), deferred


def render_deferred_group_lines(deferred: list[tuple[str, list[str]]]) -> list[str]:
    lines: list[str] = []
    for username, groups in deferred:
        for group in groups:
            lines.extend(
                [
                    f"if ! grep -q '^{group}:' /etc/group && getent group {group} >/dev/null; then",
                    f"    getent group {group} >> /etc/group",
                    "fi",
                    f"if id {username} >/dev/null 2>&1; then",
                    f"    usermod -aG {group} {username}",
                    "fi",
                ]
            )
    return lines


def render_netinst_ks(canonical: str, image_ref: str, overlay_path: Path | None) -> str:
    parts = [
        "# GENERATED by scripts/render-kickstart.py -- do not edit directly.",
        canonical,
        "",
        f"bootc --source-imgref=registry:{image_ref} --target-imgref={image_ref}",
    ]
    deferred_groups: list[tuple[str, list[str]]] = []
    if overlay_path is not None:
        overlay = overlay_path.read_text(encoding="utf-8").strip()
        if overlay:
            overlay, deferred_groups = split_overlay_altfile_groups(overlay)
            parts.extend(["", f"# Local overlay: {overlay_path}", overlay])
    post_lines = render_deferred_group_lines(deferred_groups)
    post_lines.append(POST_GRAPHICAL_TARGET)
    parts.extend(["", "%post", *post_lines, "%end"])
    return "\n".join(parts) + "\n"


def escape_toml_multiline_basic(value: str) -> str:
    escaped = value.replace("\\", "\\\\")
    escaped = escaped.replace('"""', '\\"\\"\\"')
    return escaped


def format_toml_string_array(items: list[str]) -> str:
    lines = ["["]
    for item in items:
        escaped = item.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'  "{escaped}",')
    lines.append("]")
    return "\n".join(lines)


def render_iso_toml(
    canonical: str,
    image_ref: str,
    base_toml_path: Path,
    overlay_path: Path | None = None,
) -> str:
    base = tomllib.loads(base_toml_path.read_text(encoding="utf-8"))
    modules = base["customizations"]["installer"]["modules"]
    enable_list = list(modules.get("enable", []))
    disable_list = list(modules.get("disable", []))

    ks_parts = [canonical]
    deferred_groups: list[tuple[str, list[str]]] = []
    if overlay_path is not None:
        overlay = overlay_path.read_text(encoding="utf-8").strip()
        if overlay:
            overlay, deferred_groups = split_overlay_altfile_groups(overlay)
            ks_parts.extend(["", f"# Local overlay: {overlay_path}", overlay])
    post_lines = render_deferred_group_lines(deferred_groups)
    post_lines.append(POST_GRAPHICAL_TARGET)
    ks_parts.extend(
        [
            "",
            "%post",
            *post_lines,
            f"bootc switch --mutate-in-place --transport registry {image_ref}",
            "%end",
        ]
    )
    ks_contents = "\n".join(ks_parts) + "\n"

    toml_text = (
        "# GENERATED by scripts/render-kickstart.py -- do not edit directly.\n"
        "[customizations.installer.kickstart]\n"
        'contents = """\n'
        f"{escape_toml_multiline_basic(ks_contents)}"
        '"""\n\n'
        "[customizations.installer.modules]\n"
        f"enable = {format_toml_string_array(enable_list)}\n\n"
        f"disable = {format_toml_string_array(disable_list)}\n"
    )

    # Round-trip validate TOML syntax and embedded contents.
    parsed = tomllib.loads(toml_text)
    if parsed["customizations"]["installer"]["kickstart"]["contents"] != ks_contents:
        raise RuntimeError("Rendered iso.toml failed Kickstart round-trip check")
    if "ghcr.io/ublue-os/image-template:latest" in toml_text:
        raise RuntimeError("Rendered iso.toml still references image-template")

    return toml_text


def extract_iso_ks(iso_toml_path: Path) -> str:
    parsed = tomllib.loads(iso_toml_path.read_text(encoding="utf-8"))
    return str(parsed["customizations"]["installer"]["kickstart"]["contents"])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--canonical",
        type=Path,
        default=DEFAULT_CANONICAL_KS,
        help=f"Canonical Kickstart path (default: {DEFAULT_CANONICAL_KS})",
    )
    parser.add_argument(
        "--base-toml",
        type=Path,
        default=DEFAULT_ISO_BASE_TOML,
        help=f"Base BIB TOML for module settings (default: {DEFAULT_ISO_BASE_TOML})",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=DEFAULT_ENV_FILE,
        help=f"Env file supplying REPO_ORGANIZATION/IMAGE_NAME/DEFAULT_TAG (default: {DEFAULT_ENV_FILE})",
    )
    parser.add_argument(
        "--image-ref",
        default=None,
        help="Override target image ref (default: ghcr.io/<org>/<name>:<tag> from image-template.env)",
    )
    parser.add_argument(
        "--netinst-out",
        type=Path,
        default=DEFAULT_NETINST_KS,
        help=f"Output path for netinst Kickstart (default: {DEFAULT_NETINST_KS})",
    )
    parser.add_argument(
        "--iso-toml-out",
        type=Path,
        default=DEFAULT_ISO_TOML,
        help=f"Output path for BIB iso.toml (default: {DEFAULT_ISO_TOML})",
    )
    parser.add_argument(
        "--local-iso-toml-out",
        type=Path,
        default=DEFAULT_LOCAL_ISO_TOML,
        help=f"Output path for gitignored overlay BIB iso.toml (default: {DEFAULT_LOCAL_ISO_TOML})",
    )
    parser.add_argument(
        "--overlay",
        type=Path,
        default=None,
        help="Optional untracked local Kickstart overlay appended to netinst.ks and local-iso-toml-out (never tracked disk_config/iso.toml)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check tracked disk_config/iso.toml for drift without writing files",
    )
    parser.add_argument(
        "--extract-iso-ks",
        type=Path,
        default=None,
        help="Write the Kickstart extracted from disk_config/iso.toml to PATH and exit",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.extract_iso_ks is not None:
        ks_text = extract_iso_ks(args.iso_toml_out)
        args.extract_iso_ks.parent.mkdir(parents=True, exist_ok=True)
        args.extract_iso_ks.write_text(ks_text, encoding="utf-8")
        return 0

    canonical = load_canonical_ks(args.canonical)
    image_ref = resolve_image_ref(args.env_file, args.image_ref)
    expected_iso_toml = render_iso_toml(canonical, image_ref, args.base_toml)

    if args.check:
        if not args.iso_toml_out.is_file():
            print(
                f"ERROR: {args.iso_toml_out} is missing; run scripts/render-kickstart.py",
                file=sys.stderr,
            )
            return 1
        actual_iso_toml = args.iso_toml_out.read_text(encoding="utf-8")
        if actual_iso_toml != expected_iso_toml:
            print(
                f"ERROR: {args.iso_toml_out} has drifted from {args.canonical}; "
                "re-run scripts/render-kickstart.py",
                file=sys.stderr,
            )
            diff = difflib.unified_diff(
                actual_iso_toml.splitlines(keepends=True),
                expected_iso_toml.splitlines(keepends=True),
                fromfile=str(args.iso_toml_out),
                tofile="rendered",
            )
            sys.stderr.writelines(diff)
            return 1
        # Ensure existing file parses cleanly as TOML.
        tomllib.loads(actual_iso_toml)
        print(f"OK: {args.iso_toml_out} is up to date")
        return 0

    if args.overlay is not None and not args.overlay.is_file():
        print(f"ERROR: overlay file not found: {args.overlay}", file=sys.stderr)
        return 1

    netinst_ks = render_netinst_ks(canonical, image_ref, args.overlay)
    args.netinst_out.parent.mkdir(parents=True, exist_ok=True)
    args.netinst_out.write_text(netinst_ks, encoding="utf-8")

    args.iso_toml_out.parent.mkdir(parents=True, exist_ok=True)
    args.iso_toml_out.write_text(expected_iso_toml, encoding="utf-8")

    print(f"Rendered {args.netinst_out}")
    print(f"Rendered {args.iso_toml_out}")

    if args.overlay is not None:
        local_iso_toml = render_iso_toml(canonical, image_ref, args.base_toml, args.overlay)
        args.local_iso_toml_out.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(args.local_iso_toml_out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(local_iso_toml)
        print(f"Rendered {args.local_iso_toml_out} (mode 0600, with overlay)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
