"""Pin: main.py must actually WIRE teach-to-phone at startup.

Regression guard for the 1.12.69 stacking loss: the teach build shipped
app/teach_phone.py and the mqtt_pub teach support, but a restack replaced
app/main.py with a pre-teach copy, so nothing imported or constructed the
teach sync — the feature was inert on live installs while every suite
stayed green (no test asserted the wiring). These tests read main.py's
source and assert the startup wiring exists, so the loss cannot recur
silently.
"""

import pathlib
import unittest

MAIN_PY = pathlib.Path(__file__).resolve().parent.parent / "app" / "main.py"


class TeachWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = MAIN_PY.read_text(encoding="utf-8")

    def test_main_imports_teach_phone(self):
        self.assertIn("import teach_phone", self.src)

    def test_main_constructs_teach_sync_and_handler(self):
        self.assertIn("TeachQuestionSync(", self.src)
        self.assertIn("TeachAnswerHandler(", self.src)

    def test_main_enables_teach_on_publisher(self):
        self.assertIn("enable_teach(", self.src)

    def test_main_attaches_teach_stats_for_diagnostics(self):
        self.assertIn("teach_phone_stats", self.src)
        self.assertIn('"teach_phone"', self.src)


if __name__ == "__main__":
    unittest.main()
