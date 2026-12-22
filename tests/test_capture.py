import json
import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'android-watcher'))
from scripts.capture import CaptureRun

class CaptureTests(unittest.TestCase):
    def test_event_and_report(self):
        with tempfile.TemporaryDirectory() as td:
            run=CaptureRun(td)
            event=run.mark('board power')
            self.assertEqual(event['message'], 'board power')
            (run.path/'imu.csv').write_text('timestamp,x,y,z\nnow,1,2,3\n')
            report=run.analyze()
            self.assertEqual(report['events'][0]['message'], 'board power')
            self.assertTrue((run.path/'report.json').exists())

class BackendContractTests(unittest.TestCase):
    def test_scrcpy_uses_serial_and_extracts_photo_flag(self):
        from scripts.backends.scrcpy import ScrcpyBackend
        from scripts.backends.base import CaptureRequest
        from scripts.device import ADBClient
        backend = ScrcpyBackend(ADBClient('adb'), executable='scrcpy', help_text='--serial --no-display --record --video-source=camera --camera-facing')
        args = backend._args(CaptureRequest('photo', Path('/tmp/run'), serial='ABC', facing='back'), Path('/tmp/run/photo.mp4'))
        self.assertIn('--serial', args)
        self.assertIn('ABC', args)
        self.assertIn('--video-source=camera', args)

if __name__ == '__main__': unittest.main()
