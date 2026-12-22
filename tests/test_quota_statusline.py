"""Run: python -m unittest discover -s tests -p "test_*.py" """
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "statusline", "quota_statusline.py")


class QuotaStatuslineTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = os.path.join(self.folder.name, "rate-limits.json")
        self.later = int(time.time()) + 3 * 3600

    def run_script(self, *args, stdin=""):
        env = dict(os.environ, CLAUDE_CONFIG_DIR=self.folder.name)
        return subprocess.run([sys.executable, SCRIPT, *args], input=stdin, env=env,
                              capture_output=True, text=True, timeout=60)

    def feed(self, five, week, resets=None, **extra):
        resets = resets or self.later
        payload = {"model": {"display_name": "x"}, "rate_limits": {
            "five_hour": {"used_percentage": five, "resets_at": resets},
            "seven_day": {"used_percentage": week, "resets_at": resets + 86400 * 3}}}
        return self.run_script(stdin=json.dumps(payload), **extra)

    def saved(self):
        with open(self.path, encoding="utf-8") as handle:
            return json.load(handle)

    def test_saves_and_prints(self):
        result = self.feed(12.4, 36)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("5h 12% (resets", result.stdout)
        self.assertIn("week 36%", result.stdout)
        self.assertEqual(self.saved()["seven_day"]["used_percentage"], 36)

    def test_no_rate_limits_keeps_the_file(self):
        self.feed(12, 36)
        result = self.run_script(stdin=json.dumps({"model": {}}))
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "quota: no data yet"))
        self.assertEqual(self.saved()["five_hour"]["used_percentage"], 12)

    def test_bad_input_is_not_zero(self):
        self.assertEqual(self.run_script(stdin="not json").returncode, 3)
        self.assertFalse(os.path.exists(self.path))

    def test_idle_session_does_not_lower_a_recent_reading(self):
        self.feed(60, 80)
        self.feed(10, 70)
        self.assertEqual(self.saved()["five_hour"]["used_percentage"], 60)
        self.assertEqual(self.saved()["seven_day"]["used_percentage"], 80)

    def test_new_window_replaces_the_old_one(self):
        self.feed(90, 80)
        self.feed(2, 81, resets=self.later + 5 * 3600)
        self.assertEqual(self.saved()["five_hour"]["used_percentage"], 2)

    def test_old_reading_is_replaced_even_if_higher(self):
        stale = {"used_percentage": 90, "resets_at": self.later, "seen_at": time.time() - 4000}
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump({"five_hour": stale}, handle)
        self.feed(10, 20)
        self.assertEqual(self.saved()["five_hour"]["used_percentage"], 10)

    def test_check_codes(self):
        self.assertEqual(self.run_script("--check", "--max-week", "85").returncode, 3)
        self.feed(12, 86)
        self.assertEqual(self.run_script("--check", "--max-5h", "90").returncode, 0)
        self.assertEqual(self.run_script("--check", "--max-week", "85").returncode, 1)
        blocked = self.run_script("--check", "--max-week", "85", "--block-rc", "2")
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("week quota at 86%", blocked.stderr)

    def test_check_stale_and_reset(self):
        def write(used, resets, age):
            with open(self.path, "w", encoding="utf-8") as handle:
                json.dump({"five_hour": {"used_percentage": used, "resets_at": resets,
                                         "seen_at": time.time() - age}}, handle)
        write(10, self.later, 7200)
        self.assertEqual(self.run_script("--check", "--max-5h", "90").returncode, 3)
        write(95, self.later, 7200)
        self.assertEqual(self.run_script("--check", "--max-5h", "90").returncode, 1)
        write(95, time.time() - 5, 7200)
        self.assertEqual(self.run_script("--check", "--max-5h", "90").returncode, 0)

    def test_check_without_a_limit_is_an_error(self):
        self.assertEqual(self.run_script("--check").returncode, 2)


if __name__ == "__main__":
    unittest.main()
