import unittest
from unittest import mock

from midivis.audio import factory

CFG = {'fluidsynth_bin': 'bin', 'soundfont': 'sf2', 'driver': 'dsound'}


class FactoryTest(unittest.TestCase):
    def setUp(self):
        self.player = mock.patch.object(factory, 'FluidPlayerBackend').start()
        self.seq = mock.patch.object(factory, 'SequencerBackend').start()
        self.addCleanup(mock.patch.stopall)

    def test_selects_backend(self):
        self.assertIs(factory.create_engine({**CFG, 'backend': 'fluid_player'}),
                      self.player.return_value)
        self.player.assert_called_once_with('bin', 'sf2', 'dsound')
        self.assertIs(factory.create_engine({**CFG, 'backend': 'sequencer'}),
                      self.seq.create.return_value)

    def test_startup_falls_back_to_player(self):
        self.seq.create.side_effect = RuntimeError('no device')
        cfg = {**CFG, 'backend': 'sequencer'}
        self.assertIs(factory.create_engine_or_fallback(cfg), self.player.return_value)
        self.assertEqual(cfg['backend'], 'sequencer')

    def test_startup_returns_none_when_nothing_works(self):
        self.seq.create.side_effect = self.player.side_effect = RuntimeError('broken')
        self.assertIsNone(factory.create_engine_or_fallback({**CFG, 'backend': 'sequencer'}))
        self.assertIsNone(factory.create_engine_or_fallback({**CFG, 'backend': 'fluid_player'}))


if __name__ == '__main__':
    unittest.main()
