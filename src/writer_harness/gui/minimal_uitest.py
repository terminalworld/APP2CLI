from uitest.framework import UITestCase


class GUIStartupQualification(UITestCase):
    def test_pipe_connection(self):
        top_window = self.xUITest.getTopFocusWindow()
        self.assertIsNotNone(top_window)
        print("GUI_STARTUP_CHECKPOINT pipe_connected", flush=True)

