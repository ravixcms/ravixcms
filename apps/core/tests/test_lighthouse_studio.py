import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from scripts import lighthouse_studio as audit


class LighthouseStudioTests(unittest.TestCase):
    url = "http://127.0.0.1:8000/fa/sample/"

    def test_waits_until_published_page_is_available(self):
        server = Mock()
        server.poll.return_value = None
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.url = self.url
        response.read.side_effect = [b"Other page", b"Build pages visually"]
        with patch.object(audit, "build_opener") as opener, patch.object(audit.time, "sleep"):
            opener.return_value.open.return_value = response
            audit.wait_for_page(server, self.url)
        self.assertEqual(opener.return_value.open.call_count, 2)

    def test_exited_django_server_stops_readiness_check(self):
        server = Mock()
        server.poll.return_value = 1
        with self.assertRaisesRegex(RuntimeError, "exited with status 1"):
            audit.wait_for_page(server, self.url)

    def test_retries_no_navstart_with_a_fresh_report_path(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            calls = []

            def lighthouse(cmd, **kwargs):
                path = Path(next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("--output-path=")))
                calls.append(path)
                if len(calls) == 1:
                    return subprocess.CompletedProcess(cmd, 1, "Runtime error encountered: Trace failed. (NO_NAVSTART)\n")
                path.write_text(json.dumps({"categories": {"performance": {"score": 0.89}}}))
                return subprocess.CompletedProcess(cmd, 0, "")

            with patch.object(audit.subprocess, "run", side_effect=lighthouse):
                cats = audit.run_lighthouse(self.url, tmp, "/some/chrome")
            self.assertEqual(cats["performance"]["score"], 0.89)
            self.assertEqual(calls, [tmp / "lh-1.json", tmp / "lh-2.json"])

    def test_repeated_no_navstart_fails_after_two_attempts(self):
        def lighthouse(cmd, **kwargs):
            path = Path(next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("--output-path=")))
            path.write_text(json.dumps({"runtimeError": {"code": "NO_NAVSTART"}}))
            return subprocess.CompletedProcess(cmd, 1, "")

        with tempfile.TemporaryDirectory() as directory, patch.object(audit.subprocess, "run", side_effect=lighthouse) as run:
            with self.assertRaisesRegex(RuntimeError, "attempt 2"):
                audit.run_lighthouse(self.url, Path(directory), "/some/chrome")
            self.assertEqual(run.call_count, 2)

    def test_other_errors_never_retry(self):
        result = subprocess.CompletedProcess([], 1, "Runtime error encountered: Trace failed. (NO_FCP)\n")
        with tempfile.TemporaryDirectory() as directory, patch.object(audit.subprocess, "run", return_value=result) as run:
            with self.assertRaisesRegex(RuntimeError, "attempt 1"):
                audit.run_lighthouse(self.url, Path(directory), "/some/chrome")
            run.assert_called_once()
