"""Standard-library installer and resource-policy regressions."""

from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy"))
import vps_preflight as probe


class VpsPreflightTests(unittest.TestCase):
    def test_selects_target_using_each_resource(self):
        for inputs, expected in (
            ((1, 2000, 20 * probe.GB), "economy"),
            ((2, 4000, 40 * probe.GB), "standard"),
            ((4, 8000, 80 * probe.GB), "professional"),
            ((4, 8000, 40 * probe.GB), "standard"),
            ((1, 8000, 80 * probe.GB), "economy"),
        ):
            with self.subTest(inputs=inputs):
                self.assertEqual(probe.profile_for(*inputs), expected)
        for memory in (None, 1024):
            with self.assertRaises(ValueError):
                probe.profile_for(1, memory, 20 * probe.GB)

    def test_os_release_is_data(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / "os-release"
            p.write_text('ID=debian\nVERSION_ID="13"\nIGNORED="$(exit 1)"\n', encoding="utf-8")
            self.assertEqual(probe.os_release(p), {"ID": "debian", "VERSION_ID": "13"})

    @patch.object(probe.shutil, "which", return_value="/usr/bin/test")
    @patch.object(probe, "filesystem")
    def test_qualification_checks_os_arch_and_all_mounts(self, fs, which):
        paths = {"application": Path("/srv/ravix"), "backup": Path("/var/backups/ravix")}
        fs.return_value = (40 * probe.GB, 8 * probe.GIB, 100_000)
        for distro, versions in probe.OS_TARGETS.items():
            for version in versions:
                for arch in probe.ARCHITECTURES:
                    info = {"ID": distro, "VERSION_ID": version}
                    self.assertEqual(probe.qualify(info, arch, 2, 4000, paths, lambda _: None), "standard")
        debian = {"ID": "debian", "VERSION_ID": "12"}
        with self.assertRaisesRegex(ValueError, "architecture"):
            probe.qualify(debian, "riscv64", 2, 4000, paths, lambda _: None)
        with self.assertRaisesRegex(ValueError, "unlisted OS"):
            probe.qualify({"ID": "debian", "VERSION_ID": "11"}, "x86_64", 2, 4000, paths, lambda _: None)
        for low_bytes, low_inodes in ((1, 100_000), (8 * probe.GIB, 1)):
            fs.side_effect = [(40 * probe.GB, 8 * probe.GIB, 100_000),
                              (40 * probe.GB, low_bytes, low_inodes)]
            with self.assertRaisesRegex(ValueError, "backup needs"):
                probe.qualify(debian, "x86_64", 2, 4000, paths, lambda _: None)

    def test_gunicorn_profile_preserves_explicit_overrides(self):
        config = runpy.run_path(str(ROOT / "deploy" / "gunicorn.conf.py"))
        choose = config["choose_workers"]
        with patch.dict(choose.__globals__, {"cpu_count": lambda: 4, "memory_mb": lambda: 8192}):
            for name, count in (("economy", 1), ("standard", 3), ("professional", 7), ("", 9)):
                with patch.dict(probe.os.environ, {"RAVIX_VPS_PROFILE": name}, clear=True):
                    self.assertEqual(choose(), count)
            with patch.dict(probe.os.environ, {"RAVIX_VPS_PROFILE": "economy", "GUNICORN_WORKERS": "2"}, clear=True):
                self.assertEqual(choose(), 2)

    def test_installer_shell_syntax(self):
        subprocess.run(["bash", "-n", str(ROOT / "install.sh")], check=True)

    def test_missing_source_stops_before_root_or_logging(self):
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run(
                ["bash", str(ROOT / "install.sh"), "--check-only", "--source", folder],
                capture_output=True, text=True,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("The Ravix code was not found", result.stderr)


if __name__ == "__main__":
    unittest.main()
