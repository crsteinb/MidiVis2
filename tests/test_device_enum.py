'''PersistentPortEnumerator tests -- exercises _read_loop directly against a
fake process object (a `.stdout` iterable of JSON lines), and the helper with a
fake rtmidi, so nothing here spawns a subprocess or touches real hardware.
'''
import json
import os
import sys
import types
import unittest
from unittest import mock

from midivis.input import device_enum, port_helper
from midivis.input.device_enum import PersistentPortEnumerator


class _FakeProc:
    def __init__(self, lines):
        self.stdout = iter(lines)


class PersistentPortEnumeratorTest(unittest.TestCase):
    def test_get_ports_is_empty_before_any_reading_arrives(self):
        enum_ = PersistentPortEnumerator()
        self.assertEqual(enum_.get_ports(), set())

    def test_read_loop_parses_json_lines_into_the_latest_port_set(self):
        enum_ = PersistentPortEnumerator()
        enum_._running = True
        enum_._proc = _FakeProc(['["USB MIDI 1", "USB MIDI 2"]\n'])
        enum_._read_loop()
        self.assertEqual(enum_.get_ports(), {'USB MIDI 1', 'USB MIDI 2'})

    def test_read_loop_keeps_only_the_most_recent_reading(self):
        enum_ = PersistentPortEnumerator()
        enum_._running = True
        enum_._proc = _FakeProc(['["A"]\n', '["A", "B"]\n', '["B"]\n'])
        enum_._read_loop()
        self.assertEqual(enum_.get_ports(), {'B'})

    def test_read_loop_ignores_blank_and_malformed_lines(self):
        enum_ = PersistentPortEnumerator()
        enum_._running = True
        enum_._proc = _FakeProc(['\n', 'not json\n', '["A"]\n'])
        enum_._read_loop()
        self.assertEqual(enum_.get_ports(), {'A'})

    def test_read_loop_does_nothing_if_process_never_started(self):
        enum_ = PersistentPortEnumerator()
        enum_._read_loop()   # _proc is None -- must not raise
        self.assertEqual(enum_.get_ports(), set())

    def test_stop_before_start_does_not_raise(self):
        enum_ = PersistentPortEnumerator()
        enum_.stop()   # no process was ever spawned


class PortHelperTest(unittest.TestCase):
    def test_runs_as_a_script_from_source(self):
        command = device_enum._helper_command(5.0)
        self.assertEqual(command, [sys.executable, port_helper.__file__, '5.0'])
        self.assertTrue(os.path.isfile(command[1]))

    def test_packaged_app_starts_itself_with_the_flag(self):
        with mock.patch.object(sys, 'frozen', True, create=True):
            self.assertEqual(device_enum._helper_command(5.0),
                             [sys.executable, port_helper.FLAG, '5.0'])

    def test_reports_ports_until_the_app_is_gone(self):
        rtmidi = types.SimpleNamespace(
            MidiIn=lambda: types.SimpleNamespace(get_ports=lambda: ['Keys', 'Pads']))
        with mock.patch.dict(sys.modules, rtmidi=rtmidi), \
                mock.patch.object(port_helper.time, 'sleep') as sleep, \
                mock.patch.object(port_helper.os, 'write',
                                  side_effect=[None, BrokenPipeError]) as write:
            port_helper.run(['2.5'])   # returns, instead of raising
        sleep.assert_called_once_with(2.5)
        self.assertEqual(json.loads(write.call_args_list[0].args[1]), ['Keys', 'Pads'])


if __name__ == '__main__':
    unittest.main()
