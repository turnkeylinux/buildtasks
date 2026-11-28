"""Exercise image build controllers with disposable product and command stubs."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1]


class BuildControllerTests(unittest.TestCase):
    def run_controller(self, mode, *, stale=False, clean=0, build=0, writes=True,
                       partial=False, cleanup=0, debug=False, use_existing=False,
                       log_directory=False, retry_reuse=False, screens=False, appname="fileserver"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("config", "bin", "fakebin", "profiles", "products/fileserver/build"):
                (root / name).mkdir(parents=True)
            product = root / "products/fileserver"
            (product / "changelog").write_text("turnkey-fileserver-19.0.5\n")
            name = "product.iso" if mode == "iso" else "product.img.xz"
            artifact = product / "build" / name
            if stale:
                artifact.write_text("stale\n")
            if log_directory:
                (product / "build/log").mkdir()
            (root / "config/common.cfg").write_text(
                f"BT_PRODUCTS={root}/products\nBT_ISOS={root}/out\n"
                f"BT_IMGS={root}/out\nBT_PROFILES={root}/profiles\n"
            )
            commands = {
                "deck": f"echo deck >> '{root}/deck-calls'\nexit 0",
                "tkldev-setup": "exit 0",
                "git": "echo deadbeef",
                "lsb_release": "echo 13",
                "ss": "exit 0",
                "curl": "exit 0",
                "tkl-docker-wait-ready": "exit 0",
                "clicksnap": "exit 0",
                "dockerize": "echo test-image",
                "podman": (
                    f"echo \"$*\" >> '{root}/podman-calls'\n"
                    "case \"$1\" in run) echo fixture-container ;; "
                    "ps) : ;; container) echo running ;; *) echo ok ;; esac"
                ),
                "make": (
                    f"echo \"$*\" >> '{root}/make-calls'\n"
                    f"if [ \"$1\" = clean ]; then "
                    f"if [ -e '{root}/clean-called' ]; then exit {cleanup}; fi; "
                    f"touch '{root}/clean-called'; exit {clean}; fi\n"
                    f"printf '%s\\n' \"$APP_SOURCE_NAME\" > '{root}/source-name'\n"
                    f"if {{ [ {build} -eq 0 ] && [ {int(writes)} -eq 1 ]; }} || [ {int(partial)} -eq 1 ]; then "
                    f"printf 'fresh\\n' > 'build/{name}'; fi\nexit {build}"
                ),
            }
            for command, body in commands.items():
                executable = root / "fakebin" / command
                executable.write_text("#!/bin/sh\n" + body + "\n")
                executable.chmod(0o755)
            release = root / "bin" / f"{mode}-release"
            release.write_text(f"#!/bin/sh\ncat 'build/{name}' > '{root}/released'\n")
            release.chmod(0o755)
            controller = root / f"bt-{mode}"
            shutil.copyfile(SOURCE / f"bt-{mode}", controller)
            env = dict(os.environ, PATH=f"{root}/fakebin:{os.environ['PATH']}")
            env["APP_SOURCE_NAME"] = "wrong-name"
            env.pop("DEBUG", None)
            env.pop("BT_DEBUG", None)
            if debug:
                env.update(DEBUG="1", BT_DEBUG="1")
            args = ["bash", str(controller)]
            if mode == "iso":
                if not screens:
                    args.append("-n")
                args.append("-s")
                if use_existing:
                    args.append("-u")
            args.append(appname)
            if screens:
                preseed = root / "inithooks.conf"
                preseed.write_text("APP_DOMAIN=example.invalid\n")
                args = [
                    "bwrap", "--tmpfs", "/", "--ro-bind", "/usr", "/usr",
                    "--symlink", "usr/bin", "/bin", "--symlink", "usr/sbin", "/sbin",
                    "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
                    "--ro-bind", "/etc", "/etc", "--dev-bind", "/dev", "/dev",
                    "--proc", "/proc", "--dir", "/tmp", "--bind", str(root), str(root),
                    "--dir", "/turnkey", "--dir", "/turnkey/public",
                    "--dir", "/turnkey/public/tkldev-docker", "--ro-bind", str(preseed),
                    "/turnkey/public/tkldev-docker/inithooks.conf", "--", *args,
                ]
            result = subprocess.run(args, env=env, text=True, capture_output=True)
            result.artifact_exists = artifact.exists()
            result.source_name = (root / "source-name").read_text().strip() if (root / "source-name").exists() else None
            result.deck_calls = (root / "deck-calls").read_text().splitlines() if (root / "deck-calls").exists() else []
            result.podman_calls = (root / "podman-calls").read_text().splitlines() if (root / "podman-calls").exists() else []
            if retry_reuse:
                retry = subprocess.run(["bash", str(controller), "-n", "-s", "-u", "fileserver"],
                                       env=env, text=True, capture_output=True)
                result.reuse_code = retry.returncode
            released = (root / "released").read_text() if (root / "released").exists() else None
            calls = (root / "make-calls").read_text() if (root / "make-calls").exists() else ""
            return result, released, calls

    def test_failed_clean_never_releases_stale_product(self):
        for mode in ("iso", "img"):
            with self.subTest(mode=mode):
                result, released, _ = self.run_controller(mode, stale=True, clean=7)
                self.assertEqual(result.returncode, 7)
                self.assertIsNone(released)

    def test_failed_make_removes_partial_product_and_cleans_up(self):
        for mode in ("iso", "img"):
            for debug in (False, True):
                with self.subTest(mode=mode, debug=debug):
                    result, released, calls = self.run_controller(
                        mode, stale=True, build=7, partial=True, debug=debug, retry_reuse=(mode == "iso")
                    )
                    self.assertEqual(result.returncode, 7)
                    self.assertIsNone(released)
                    self.assertFalse(result.artifact_exists)
                    if mode == "iso":
                        self.assertNotEqual(result.reuse_code, 0)
                    self.assertIn("Build failed", result.stderr)
                    if debug:
                        self.assertEqual(len(result.deck_calls), 0 if mode == "iso" else 1)
                    else:
                        self.assertGreaterEqual(len(result.deck_calls), 2)
                        self.assertEqual(calls.splitlines().count("clean"), 2)

    def test_cleanup_failure_does_not_mask_original_build_failure(self):
        for mode in ("iso", "img"):
            with self.subTest(mode=mode):
                result, released, _ = self.run_controller(mode, stale=True, build=7, partial=True, cleanup=9)
                self.assertEqual(result.returncode, 7)
                self.assertIsNone(released)
                self.assertFalse(result.artifact_exists)
                self.assertIn("FATAL", result.stderr)
                self.assertIn("Build failed", result.stderr)

    def test_success_without_new_product_cannot_release_stale_product(self):
        for mode in ("iso", "img"):
            with self.subTest(mode=mode):
                result, released, _ = self.run_controller(mode, stale=True, writes=False, debug=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIsNone(released)

    def test_success_releases_new_product(self):
        for mode in ("iso", "img"):
            with self.subTest(mode=mode):
                result, released, _ = self.run_controller(mode, stale=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(released, "fresh\n")
                self.assertEqual(result.source_name, "fileserver")

    def test_iso_log_failure_stops_release(self):
        for debug in (False, True):
            with self.subTest(debug=debug):
                result, released, _ = self.run_controller("iso", stale=True, log_directory=True, debug=debug)
                self.assertNotEqual(result.returncode, 0)
                self.assertIsNone(released)
                self.assertFalse(result.artifact_exists)

    def test_invalid_app_name_stops_before_build(self):
        for mode in ("iso", "img"):
            with self.subTest(mode=mode):
                result, released, calls = self.run_controller(mode, appname="../wrong")
                self.assertNotEqual(result.returncode, 0)
                self.assertIsNone(released)
                self.assertEqual(calls, "")

    def test_explicit_iso_reuse_keeps_existing_product(self):
        result, released, calls = self.run_controller("iso", stale=True, use_existing=True, debug=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(released, "stale\n")
        self.assertEqual(calls, "")

    @unittest.skipUnless(shutil.which("bwrap"), "bubblewrap is needed for an isolated screenshot fixture")
    def test_screenshot_resources_are_removed_when_final_clean_fails(self):
        result, released, _ = self.run_controller("iso", screens=True, cleanup=9)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(released, "fresh\n", result.stdout + result.stderr)
        self.assertIn("Unable to clean the completed build", result.stderr)
        self.assertIn("stop fixture-container", result.podman_calls)
        self.assertIn("rm fixture-container", result.podman_calls)
        self.assertIn("rmi -f test-image", result.podman_calls)


if __name__ == "__main__":
    unittest.main()
