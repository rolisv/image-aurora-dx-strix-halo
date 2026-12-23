#!/usr/bin/env python3
"""Unit and CLI tests for Kickstart rendering, overlay generation, and harness checks."""

from __future__ import annotations

import importlib.util
import os
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"


def load_module(name: str, filename: str):
    path = SCRIPTS_DIR / filename
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load module from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


render_ks = load_module("render_kickstart", "render-kickstart.py")
create_overlay = load_module("create_ks_user_overlay", "create-ks-user-overlay.py")


class RenderKickstartTests(unittest.TestCase):
    def test_load_canonical_rejects_forbidden_directives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for line in (
                "bootc --source-imgref=registry:example.com/img:latest",
                "ostreecontainer --url=/run/install/repo/container",
                "bootloader --append=\"iommu=pt\"",
            ):
                bad = Path(tmp) / "bad.ks"
                bad.write_text(f"text --non-interactive\n{line}\n", encoding="utf-8")
                with self.assertRaises(ValueError):
                    render_ks.load_canonical_ks(bad)

    def test_split_overlay_altfile_groups_defers_non_wheel_groups(self) -> None:
        overlay = (
            "# local user\n"
            "user --name=alice --groups=wheel,render,video --iscrypted --password='$y$fake'\n"
        )
        rewritten, deferred = render_ks.split_overlay_altfile_groups(overlay)
        self.assertIn("--groups=wheel ", rewritten)
        self.assertNotIn("render", rewritten)
        self.assertEqual(deferred, [("alice", ["render", "video"])])

        post_lines = "\n".join(render_ks.render_deferred_group_lines(deferred))
        self.assertIn("getent group render >> /etc/group", post_lines)
        self.assertIn("usermod -aG render alice", post_lines)
        self.assertIn("usermod -aG video alice", post_lines)

    def test_split_overlay_altfile_groups_removes_groups_flag_without_wheel(self) -> None:
        overlay = "user --name=alice --groups=render --iscrypted --password='$y$fake'\n"
        rewritten, deferred = render_ks.split_overlay_altfile_groups(overlay)
        self.assertNotIn("--groups=", rewritten)
        self.assertEqual(deferred, [("alice", ["render"])])

    def test_split_overlay_rejects_invalid_identifiers(self) -> None:
        for bad in (
            "user --name=alice;id --groups=wheel --iscrypted --password='$y$x'",
            "user --name=alice --groups=wheel,bad;group --iscrypted --password='$y$x'",
        ):
            with self.assertRaises(ValueError):
                render_ks.split_overlay_altfile_groups(bad)

    def test_render_default_netinst_and_iso_toml(self) -> None:
        canonical = render_ks.load_canonical_ks(REPO_ROOT / "kickstart" / "aurora-dx-strix-halo.ks")
        image_ref = "ghcr.io/rolisv/aurora-dx-strix-halo:latest"
        netinst = render_ks.render_netinst_ks(canonical, image_ref, None)
        self.assertIn(
            f"bootc --source-imgref=registry:{image_ref} --target-imgref={image_ref}",
            netinst,
        )
        self.assertIn("systemctl set-default graphical.target", netinst)
        self.assertIn("touch /etc/plasma-setup-done", netinst)

        iso_toml = render_ks.render_iso_toml(
            canonical,
            image_ref,
            REPO_ROOT / "disk_config" / "iso-kde.toml",
        )
        parsed = tomllib.loads(iso_toml)
        contents = parsed["customizations"]["installer"]["kickstart"]["contents"]
        self.assertNotIn("image-template", iso_toml)
        self.assertNotIn("bootc --source-imgref", contents)
        self.assertIn(
            f"bootc switch --mutate-in-place --transport registry {image_ref}",
            contents,
        )
        self.assertIn("systemctl set-default graphical.target", contents)
        self.assertIn("touch /etc/plasma-setup-done", contents)
        self.assertIn(
            "org.fedoraproject.Anaconda.Modules.Subscription",
            parsed["customizations"]["installer"]["modules"]["disable"],
        )

    def test_cli_overlay_mode_and_drift_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            iso_out = tmp_path / "iso.toml"
            netinst_out = tmp_path / "netinst.ks"
            local_iso_out = tmp_path / "iso.local.toml"
            overlay = tmp_path / "local-user.ks"
            overlay.write_text(
                "user --name=alice --groups=wheel,render --iscrypted --password='$y$fake'\n",
                encoding="utf-8",
            )

            rc = render_ks.main(
                [
                    "--netinst-out",
                    str(netinst_out),
                    "--iso-toml-out",
                    str(iso_out),
                    "--local-iso-toml-out",
                    str(local_iso_out),
                    "--overlay",
                    str(overlay),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(stat.S_IMODE(local_iso_out.stat().st_mode), 0o600)
            self.assertNotIn("alice", iso_out.read_text(encoding="utf-8"))
            self.assertIn("user --name=alice --groups=wheel ", netinst_out.read_text(encoding="utf-8"))
            self.assertIn("usermod -aG render alice", local_iso_out.read_text(encoding="utf-8"))

            self.assertEqual(render_ks.main(["--check", "--iso-toml-out", str(iso_out)]), 0)
            iso_out.write_text(iso_out.read_text(encoding="utf-8") + "# drift\n", encoding="utf-8")
            self.assertNotEqual(render_ks.main(["--check", "--iso-toml-out", str(iso_out)]), 0)


class CreateOverlayTests(unittest.TestCase):
    def test_env_var_generation_with_prehashed_password(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "local-user.ks"
            env = {
                "KS_USER": "alice",
                "KS_GROUPS": "wheel,render",
                "KS_PASSWORD_HASH": "$y$j9T$testsalt$testhash",
            }
            with mock.patch.dict(os.environ, env, clear=False):
                os.environ.pop("KS_PASSWORD", None)
                rc = create_overlay.main(["--out", str(out)])
            self.assertEqual(rc, 0)
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
            text = out.read_text(encoding="utf-8")
            self.assertIn(
                "user --name=alice --groups=wheel,render --iscrypted --password='$y$j9T$testsalt$testhash'",
                text,
            )

    def test_hash_password_uses_stdin_not_argv(self) -> None:
        secret = "super-secret-password"
        fake_proc = mock.Mock(stdout=b"$y$fakehash\n")
        with mock.patch.object(create_overlay.shutil, "which", return_value="/usr/bin/mkpasswd"):
            with mock.patch.object(create_overlay.subprocess, "run", return_value=fake_proc) as run_mock:
                result = create_overlay.hash_password(secret)
        self.assertEqual(result, "$y$fakehash")
        args, kwargs = run_mock.call_args
        self.assertNotIn(secret, args[0])
        self.assertEqual(kwargs["input"], f"{secret}\n".encode("utf-8"))

    def test_rejects_invalid_inputs(self) -> None:
        with self.assertRaises(ValueError):
            create_overlay.validate_username("BadUser!")
        with self.assertRaises(ValueError):
            create_overlay.validate_groups("wheel,bad group")
        with mock.patch.dict(os.environ, {"KS_PASSWORD_HASH": "$y$bad'quote"}, clear=False):
            with self.assertRaises(ValueError):
                create_overlay.resolve_password_hash()


class TestHarnessTests(unittest.TestCase):
    def test_checksum_mismatch_aborts_verify_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            iso_name = "Fedora-Everything-netinst-x86_64-45-1.4.iso"
            checksum_name = "Fedora-Everything-45-1.4-x86_64-CHECKSUM"
            (tmp_path / iso_name).write_text("corrupt iso\n", encoding="utf-8")
            (tmp_path / checksum_name).write_text(
                f"SHA256 ({iso_name}) = {'0' * 64}\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["TEST_DIR"] = str(tmp_path)
            proc = subprocess.run(
                ["bash", str(SCRIPTS_DIR / "test-kickstart.sh"), "--verify-only"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("checksum verification FAILED", proc.stderr)


if __name__ == "__main__":
    unittest.main()
