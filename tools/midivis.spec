# PyInstaller recipe for the Windows app: a folder, dist/MidiVis, with MidiVis.exe in it.
#
#     python -m pip install -r requirements.txt -r requirements-dev.txt
#     python -m PyInstaller --noconfirm tools/midivis.spec
#
# FluidSynth and the SoundFont are not included: the app finds or asks for them on
# first run (midivis/audio/setup.py), as it does from source.
import os

ROOT = os.path.dirname(SPECPATH)

a = Analysis(
    [os.path.join(ROOT, 'tools', 'frozen_main.py')],
    pathex=[ROOT],
    # Same place relative to the midivis package as in the repo; glyphs.py relies on it.
    datas=[(os.path.join(ROOT, 'assets', 'atlas'), 'assets/atlas'),
           # The atlas is made from the Bravura font; this is its license.
           (os.path.join(ROOT, 'assets', 'fonts', 'OFL.txt'), 'assets/fonts')],
    # Only pygame's array modules want numpy, and the app doesn't use those.
    excludes=['numpy'],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, exclude_binaries=True, name='MidiVis', console=False)
COLLECT(exe, a.binaries, a.datas, name='MidiVis')
