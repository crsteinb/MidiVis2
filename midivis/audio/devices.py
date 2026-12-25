'''Audio output device enumeration + stream opening for SequencerBackend.

PortAudio-backed (via `sounddevice`), so unlike FluidPlayerBackend's
FluidSynth-driver chain nothing here is Windows-specific beyond the *preference
order* of host APIs (Plan Part 3.8).

`sounddevice` is imported lazily: it's only needed when the sequencer backend is
actually selected, so a missing/broken install must not stop the app from
starting on the fluid_player backend.
'''
from __future__ import annotations

from dataclasses import dataclass, replace

CHANNELS = 2

# Requested buffering, in seconds. The audio callback is Python, so it has to
# compete for the GIL with rendering/UI code; this is the cushion that absorbs
# that. (FluidPlayerBackend buffers 8 x 512 frames, ~93ms, for comparison.)
LATENCY_S = 0.04

# FluidSynth's own limits on synth.sample-rate.
_MIN_RATE, _MAX_RATE = 8000, 96000
_FALLBACK_RATE = 48000

# PortAudio's own default host API on Windows is MME (oldest, highest latency),
# so prefer explicitly. APIs not listed (WDM-KS: exclusive, blocks other apps)
# are only tried last. On macOS/Linux none of these exist and the order is
# simply PortAudio's.
_API_PREFERENCE = ('Windows WASAPI', 'Windows DirectSound', 'MME')


@dataclass(frozen=True)
class OutputDevice:
    index: int
    name: str
    host_api: str
    sample_rate: int   # native rate, clamped to what FluidSynth supports
    needs_convert: bool = False   # sample_rate differs from the device's native one


def default_output_devices() -> list[OutputDevice]:
    '''Each host API's default output device, most preferred first.'''
    import sounddevice as sd

    found = []
    for api in sd.query_hostapis():
        idx = api['default_output_device']
        if idx < 0:
            continue
        info = sd.query_devices(idx)
        if info['max_output_channels'] < CHANNELS:
            continue
        native = int(info['default_samplerate'])
        rate = native if _MIN_RATE <= native <= _MAX_RATE else _FALLBACK_RATE
        found.append(OutputDevice(idx, info['name'], api['name'], rate, rate != native))

    def rank(dev: OutputDevice) -> int:
        try:
            return _API_PREFERENCE.index(dev.host_api)
        except ValueError:
            return len(_API_PREFERENCE)
    return sorted(found, key=rank)


def refresh() -> None:
    '''Make PortAudio notice hardware and default-device changes. It only
    enumerates at initialization, and `sounddevice` exposes re-initializing only
    through these underscored calls. All streams must be closed first.

    Safe to call again after a failure: a failed _initialize() leaves PortAudio
    down, in which case _terminate() would raise.
    '''
    import sounddevice as sd

    while sd._initialized:
        sd._terminate()
    sd._initialize()


def at_rate(device: OutputDevice, sample_rate: int) -> OutputDevice:
    '''`device`, pinned to an existing synth's rate.'''
    return replace(device, sample_rate=sample_rate,
                   needs_convert=device.needs_convert or device.sample_rate != sample_rate)


def open_output_stream(device: OutputDevice, callback):
    '''Open (but don't start) a float32 stereo stream on `device`.'''
    import sounddevice as sd

    extra = None
    if device.host_api == 'Windows WASAPI' and device.needs_convert:
        extra = sd.WasapiSettings(auto_convert=True)
    return sd.RawOutputStream(
        device=device.index, samplerate=device.sample_rate, channels=CHANNELS,
        dtype='float32', latency=LATENCY_S, callback=callback, extra_settings=extra)
