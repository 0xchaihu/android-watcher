import tempfile
import unittest
from pathlib import Path
import sys
from subprocess import CompletedProcess
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'android-watcher'))
from scripts.capabilities import CapabilityProbe
from scripts.device import ADBClient, Device


class FakeADB:
    available = True
    def __init__(self): self.calls=[]
    def __call__(self, command, **kwargs):
        self.calls.append(command)
        if command[-1] == 'version': return CompletedProcess(command,0,'Android Debug Bridge version 1.0.41\n','')
        if command[-1] == 'getprop': return CompletedProcess(command,0,'[ro.build.version.sdk]: [27]\n[ro.build.version.release]: [8]\n','')
        if 'media.camera' in command: return CompletedProcess(command,0,'Number of camera devices: 2\n','')
        if 'audio_flinger' in command: return CompletedProcess(command,0,'Input device microphone\n','')
        if 'sensorservice' in command: return CompletedProcess(command,0,'Accelerometer\nGyroscope\nRotation Vector\n','')
        return CompletedProcess(command,0,'','')

class CapTests(unittest.TestCase):
    def test_probe_and_cache(self):
        with tempfile.TemporaryDirectory() as td:
            fake=FakeADB(); adb=ADBClient('adb', runner=fake)
            report=CapabilityProbe(adb, Path(td)/'cap.json', scrcpy='/does/not/exist').probe(Device('ABC','device'))
            self.assertTrue(report.camera['available'])
            self.assertTrue(report.sensors['gyroscope'])
            cached=CapabilityProbe(adb, Path(td)/'cap.json', scrcpy='/does/not/exist').probe(Device('ABC','device'))
            self.assertTrue(cached.cached)

if __name__ == '__main__': unittest.main()
