'''Builds the AudioEngine selected by settings['audio'].'''
from __future__ import annotations

from midivis.audio.engine import AudioEngine
from midivis.audio.fluid_player import FluidPlayerBackend
from midivis.audio.sequencer import SequencerBackend

BACKENDS = {
    'fluid_player': 'FluidSynth Player',
    'sequencer': 'Sequencer (sample-accurate)',
}


def create_engine(audio_cfg: dict) -> AudioEngine:
    '''Raises if the selected backend can't start.'''
    bin_dir, soundfont = audio_cfg['fluidsynth_bin'], audio_cfg['soundfont']
    if audio_cfg.get('backend') == 'sequencer':
        return SequencerBackend.create(bin_dir, soundfont)
    return FluidPlayerBackend(bin_dir, soundfont, audio_cfg.get('driver', 'auto'))


def create_engine_or_fallback(audio_cfg: dict) -> AudioEngine | None:
    '''For startup: if the sequencer can't start, still get the user sound from
    fluid_player. Returns None if nothing works. The setting is left alone, so the
    chosen backend is tried again next launch.
    '''
    try:
        return create_engine(audio_cfg)
    except Exception as e:
        print(f'Audio init failed ({audio_cfg.get("backend")}): {e}')
    if audio_cfg.get('backend') != 'sequencer':
        return None
    try:
        return create_engine({**audio_cfg, 'backend': 'fluid_player'})
    except Exception as e:
        print(f'Audio init failed (fluid_player fallback): {e}')
        return None
