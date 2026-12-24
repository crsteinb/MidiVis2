'''PersistentPortEnumerator tests -- exercises _read_loop directly against a
fake process object (a `.stdout` iterable of JSON lines), so nothing here
actually spawns a subprocess or touches rtmidi/real hardware.
'''
import unittest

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


if __name__ == '__main__':
    unittest.main()
