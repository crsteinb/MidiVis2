'''Persistent-process MIDI port enumeration (Plan Part 3.7).

Replaces the old repo's subprocess-per-poll model (a fresh
`sys.executable -c "..."` interpreter spawned every 5 seconds): one child
process is spawned once, enumerates ports on its own internal timer, and
reports each reading as one JSON line on stdout. The parent reads those
lines on a background thread and just returns whatever the latest reading
was. This is both cheaper (no repeated interpreter-startup cost every poll)
and avoids a packaging landmine the old approach carried: `sys.executable`
inside a frozen build (PyInstaller or similar) points at the bundled app's
own executable, not a general-purpose Python interpreter, so a `-c` script
silently fails to do anything there. A persistent helper spawned the same
way has the identical problem in a frozen build, but only needs solving
*once* (replacing this one Popen call with a proper frozen-safe entry point)
rather than being baked into the per-poll hot path -- see the module's
`_ENUM_LOOP_SCRIPT` docstring note.

rtmidi.MidiIn() must run off the main thread -- Windows MIDI API calls hold
the GIL, and calling it on the UI thread freezes the window. A separate
process is one way to get that isolation "for free"; it's preserved here
from the old design, just amortized over a persistent process instead of
one-shot subprocesses.
'''
from __future__ import annotations

import json
import subprocess
import sys
import threading

# Runs inside the spawned child via `python -c`. Kept intentionally small
# and dependency-light (only rtmidi) since it travels as a source string.
# NOTE for a future packaging pass: `sys.executable -c` assumes a real
# Python interpreter behind sys.executable, which doesn't hold in a frozen
# build (PyInstaller etc. point sys.executable at the bundled app itself) --
# replacing this Popen with a small frozen-safe helper entry point is the
# fix when that milestone comes, per the module docstring above.
_ENUM_LOOP_SCRIPT = '''
import json, sys, time
import rtmidi
interval = float(sys.argv[1]) if len(sys.argv) > 1 else 5.0
while True:
    try:
        ports = rtmidi.MidiIn().get_ports()
    except Exception:
        ports = []
    print(json.dumps(ports), flush=True)
    time.sleep(interval)
'''


class PersistentPortEnumerator:
    '''Owns one long-lived child process that reports the current MIDI port
    list on its own interval. `get_ports()` returns whatever the most recent
    reading was -- an empty set before the first reading arrives, or if the
    child process failed to start/died.
    '''

    def __init__(self, poll_interval: float = 5.0) -> None:
        self._poll_interval = poll_interval
        self._proc: subprocess.Popen | None = None
        self._reader_thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._ports: set[str] = set()
        self._running = False

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        try:
            self._proc = subprocess.Popen(
                [sys.executable, '-u', '-c', _ENUM_LOOP_SCRIPT, str(self._poll_interval)],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except Exception as e:
            print(f'[device_enum] Failed to spawn enumerator process: {e}')
            self._proc = None
            return
        self._reader_thread = threading.Thread(
            target=self._read_loop, daemon=True, name='midi-port-enum-reader')
        self._reader_thread.start()

    def stop(self) -> None:
        self._running = False
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass

    def get_ports(self) -> set[str]:
        with self._lock:
            return set(self._ports)

    def _read_loop(self) -> None:
        '''Runs on the background reader thread; also callable directly
        (synchronously, against a fake process object with a `.stdout`
        iterable of JSON lines) for testing without spawning anything.
        '''
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            if not self._running:
                break
            line = line.strip()
            if not line:
                continue
            try:
                ports = json.loads(line)
            except (ValueError, TypeError):
                continue
            with self._lock:
                self._ports = set(ports)
