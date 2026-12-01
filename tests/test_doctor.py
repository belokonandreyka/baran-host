"""python3 -m unittest discover -s tests"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "libexec"))
import doctor  # noqa: E402


class StatusLineTest(unittest.TestCase):
    def test_a_script_that_runs_baran_statusline_counts_as_ours(self):
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as script:
            script.write("#!/bin/sh\nprintf '%s' \"$IN\" | /opt/homebrew/bin/baran statusline >/dev/null\n")
        self.addCleanup(os.remove, script.name)
        self.assertTrue(doctor.calls_baran_statusline(script.name))
        self.assertTrue(doctor.calls_baran_statusline(f"'{script.name}' --compact"))

    def test_other_lines_do_not(self):
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as script:
            script.write("#!/bin/sh\necho hi\n")
        self.addCleanup(os.remove, script.name)
        self.assertFalse(doctor.calls_baran_statusline(script.name))
        self.assertFalse(doctor.calls_baran_statusline("npx ccstatusline"))
        self.assertFalse(doctor.calls_baran_statusline(""))


class EnglishTest(unittest.TestCase):
    def test_the_terminal_report_has_no_ukrainian_left(self):
        import re
        source = open(doctor.__file__, encoding="utf-8").read()
        checks = source[source.index("def checks("):source.index("def claude_state(")]
        texts = [t for t in re.findall(r'"([^"]*)"', checks) if re.search("[а-яіїє]", t, re.I)]
        self.assertGreater(len(texts), 10)
        for text in texts:
            text = re.sub(r": (\{.*\})?$", "", text)
            self.assertNotRegex(doctor.english(text), "[а-яіїєА-ЯІЇЄ]", text)

    def test_lists_and_counts_keep_their_values(self):
        self.assertEqual(doctor.english("Зареєстровано пристроїв: 2"), "Devices registered: 2")
        self.assertEqual(doctor.english("Бракує: openssl, curl з HTTP/2"), "Missing: openssl, curl with HTTP/2")
        self.assertEqual(doctor.english("herdr"), "herdr")


if __name__ == "__main__":
    unittest.main()
