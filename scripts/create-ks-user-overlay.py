#!/usr/bin/env python3
"""Generate an untracked Kickstart user overlay without hard-coding credentials.

Reads configuration from environment variables when set (for non-interactive use):
  KS_USER           Login username (required; prompts if unset)
  KS_GROUPS         Comma-separated supplementary groups (default: wheel,render)
  KS_PASSWORD_HASH  Pre-hashed password string ($y$..., $6$..., etc.)
  KS_PASSWORD       Plaintext password (hashed via mkpasswd/openssl on stdin)

When password env vars are unset, prompts interactively with hidden input.
Writes the overlay with mode 0600 (default: output/kickstart/local-user.ks).
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO_ROOT / "output" / "kickstart" / "local-user.ks"
DEFAULT_GROUPS = "wheel,render"

USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
GROUP_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")


def validate_username(username: str) -> str:
    username = username.strip()
    if not USERNAME_RE.match(username):
        raise ValueError(f"Invalid Linux username: {username!r}")
    return username


def validate_groups(raw_groups: str) -> str:
    groups = [g.strip() for g in raw_groups.split(",") if g.strip()]
    if not groups:
        raise ValueError("At least one group must be specified")
    for group in groups:
        if not GROUP_RE.match(group):
            raise ValueError(f"Invalid Linux group name: {group!r}")
    return ",".join(groups)


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("Password must not be empty")
    payload = f"{password}\n".encode("utf-8")

    mkpasswd_bin = shutil.which("mkpasswd")
    if mkpasswd_bin:
        proc = subprocess.run(
            [mkpasswd_bin, "--method=yescrypt", "--stdin"],
            input=payload,
            capture_output=True,
            check=True,
        )
        return proc.stdout.decode("utf-8").strip()

    openssl_bin = shutil.which("openssl")
    if openssl_bin:
        proc = subprocess.run(
            [openssl_bin, "passwd", "-6", "-stdin"],
            input=payload,
            capture_output=True,
            check=True,
        )
        return proc.stdout.decode("utf-8").strip()

    raise RuntimeError("Neither mkpasswd nor openssl is available to hash the password")


def resolve_username(cli_user: str | None) -> str:
    raw = cli_user or os.environ.get("KS_USER")
    if raw is None:
        if not sys.stdin.isatty():
            raise ValueError("Username not provided; set KS_USER or run interactively")
        raw = input("Kickstart username: ")
    return validate_username(raw)


def resolve_groups(cli_groups: str | None) -> str:
    raw = cli_groups if cli_groups is not None else os.environ.get("KS_GROUPS", DEFAULT_GROUPS)
    return validate_groups(raw)


def resolve_password_hash() -> str:
    prehashed = os.environ.get("KS_PASSWORD_HASH")
    if prehashed:
        prehashed = prehashed.strip()
        if "'" in prehashed or "\n" in prehashed or "\r" in prehashed:
            raise ValueError("KS_PASSWORD_HASH contains invalid characters")
        return prehashed

    plaintext = os.environ.get("KS_PASSWORD")
    if plaintext is not None:
        return hash_password(plaintext)

    if not sys.stdin.isatty():
        raise ValueError(
            "Password not provided; set KS_PASSWORD_HASH or KS_PASSWORD, or run interactively"
        )

    first = getpass.getpass("Password: ")
    second = getpass.getpass("Confirm password: ")
    if first != second:
        raise ValueError("Passwords do not match")
    return hash_password(first)


def write_secret_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help=f"Output overlay path (default: {DEFAULT_OUT})",
    )
    parser.add_argument(
        "--user",
        default=None,
        help="Username (overrides KS_USER)",
    )
    parser.add_argument(
        "--groups",
        default=None,
        help=f"Comma-separated groups (overrides KS_GROUPS, default: {DEFAULT_GROUPS})",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    username = resolve_username(args.user)
    groups = resolve_groups(args.groups)
    pw_hash = resolve_password_hash()

    overlay = (
        "# GENERATED local user overlay -- do not commit.\n"
        f"user --name={username} --groups={groups} --iscrypted --password='{pw_hash}'\n"
    )
    write_secret_file(args.out, overlay)
    print(f"Wrote local user overlay to {args.out} (mode 0600, user={username}, groups={groups})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
