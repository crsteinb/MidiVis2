import json
import os
import tempfile
import unittest
from unittest import mock

from midivis import settings


class SettingsLoadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = os.path.join(tmp.name, 'settings.json')
        patcher = mock.patch.multiple(settings, SETTINGS_DIR=tmp.name, SETTINGS_FILE=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write(self, text):
        with open(self.path, 'w', encoding='utf-8') as f:
            f.write(text)

    def test_unreadable_file_is_kept_before_being_overwritten(self):
        for text in ('{"theme": "light",}', '{"theme": "dark",}'):
            self._write(text)
            settings.save(settings.load())
        kept = sorted(f for f in os.listdir(self.dir) if '.bad' in f)
        self.assertEqual(kept, ['settings.json.bad1', 'settings.json.bad2'])
        with open(os.path.join(self.dir, kept[0]), encoding='utf-8') as f:
            self.assertEqual(f.read(), '{"theme": "light",}')

    def test_one_invalid_value_does_not_cost_the_others(self):
        self._write(json.dumps({'theme': 'light', 'recent_files': None, 'audio': [],
                                'recording': {'channel': 'x', 'program': 7}}))
        data = settings.load()
        self.assertEqual(data['theme'], 'light')
        self.assertEqual(data['recent_files'], [])
        self.assertEqual(data['audio']['backend'], 'fluid_player')
        self.assertEqual(data['recording']['channel'], 0)
        self.assertEqual(data['recording']['program'], 7)

    def test_booleans_are_kept_and_not_mixed_up_with_numbers(self):
        self._write(json.dumps({'practice': {'count_in': False, 'tempo_percent': True}}))
        practice = settings.load()['practice']
        self.assertIs(practice['count_in'], False)
        self.assertEqual(practice['tempo_percent'], 100)

    def test_defaults_are_never_shared(self):
        settings.load()['audio']['backend'] = 'changed'
        self.assertEqual(settings.load()['audio']['backend'], 'fluid_player')


if __name__ == '__main__':
    unittest.main()
