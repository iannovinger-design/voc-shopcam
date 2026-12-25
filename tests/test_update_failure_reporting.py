from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "appliance/admin"))
import daemon


class UpdateFailures(unittest.TestCase):
    def test_download_error_is_actionable_and_does_not_leak_details(self):
        with TemporaryDirectory() as directory:
            directory = Path(directory)
            version = directory / "VERSION"
            version.write_text("0.6.11\n", encoding="ascii")
            manifest = {"sha256": "approved", "version": "0.6.12", "size": 20}
            with (patch.object(daemon, "STATE", directory), patch.object(daemon, "CURRENT", version),
                  patch.object(daemon, "release_manifest", return_value=(manifest, directory, "https://example.invalid")),
                  patch.object(daemon, "fetch_file", side_effect=OSError("fixture private transport details")),
                  patch.object(daemon, "message"), patch.object(daemon, "run_installer") as installer):
                with self.assertRaisesRegex(daemon.UpdateFailure, "Could not download the update archive.*network"):
                    daemon.install_update({"channel": "beta", "digest": "approved"})
                installer.assert_not_called()

    def test_installer_exit_codes_distinguish_backup_and_recovery(self):
        for code, detail in ((21, "Release preparation failed"), (23, "Backup could not be completed"),
                             (25, "Service recovery needs attention")):
            with self.subTest(code=code), patch.object(daemon.subprocess, "run", side_effect=(
                    subprocess.CalledProcessError(code, "fixture", stderr="fixture private installer details"))):
                with self.assertRaisesRegex(daemon.UpdateFailure, detail) as raised:
                    daemon.run_installer(Path("fixture"), "update")
                self.assertNotIn("private", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
