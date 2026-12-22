import unittest
from subprocess import CompletedProcess
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'android-watcher'))
from scripts.device import ADBClient, DeviceError, choose_device


class FakeADB:
    def __init__(self):
        self.calls = []

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        if command[-2:] == ['devices', '-l']:
            return CompletedProcess(command, 0, 'List of devices attached\nABC123 device product:ali model:Mi_6X device:wayne transport_id:1\nOFF unauthorized usb:1\n', '')
        if command[-1] == 'version':
            return CompletedProcess(command, 0, 'Android Debug Bridge version 1.0.41\n', '')
        if 'getprop' in command:
            return CompletedProcess(command, 0, '[ro.build.version.sdk]: [27]\n[ro.build.version.release]: [8.0.0]\n[ro.product.manufacturer]: [Xiaomi]\n[ro.product.brand]: [xiaomi]\n[ro.product.model]: [Mi 6X]\n', '')
        return CompletedProcess(command, 0, '', '')


class DeviceTests(unittest.TestCase):
    def test_parse_and_enrich(self):
        runner = FakeADB()
        adb = ADBClient('adb', runner=runner)
        devices = adb.list_devices()
        self.assertEqual([d.serial for d in devices], ['ABC123', 'OFF'])
        self.assertEqual(devices[0].model, 'Mi_6X')
        enriched = adb.enrich(devices[0])
        self.assertEqual(enriched.api_level, 27)
        self.assertEqual(enriched.manufacturer, 'Xiaomi')

    def test_ambiguous_devices_require_serial(self):
        with self.assertRaises(DeviceError):
            choose_device([type('D', (), {'serial': 'a', 'state': 'device'})(), type('D', (), {'serial': 'b', 'state': 'device'})()])


if __name__ == '__main__':
    unittest.main()

class StateParsingTests(unittest.TestCase):
    def test_no_permissions_and_unauthorized_states_are_preserved(self):
        from subprocess import CompletedProcess
        output = 'List of devices attached\nabc no permissions (missing udev rules) usb:1-9 transport_id:1\ndef unauthorized usb:1-3 transport_id:2\n'
        def runner(command, **kwargs):
            return CompletedProcess(command, 0, output, '')
        devices = ADBClient('adb', runner=runner).list_devices()
        self.assertEqual([item.state for item in devices], ['no permissions', 'unauthorized'])
