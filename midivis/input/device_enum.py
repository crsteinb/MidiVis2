'''Persistent-process MIDI port enumeration (Plan Part 3.7).

One child process (port_helper.py) is started once, lists the ports on its own
timer, and reports each reading as one JSON line on stdout. A background thread
here reads those lines, and get_ports() returns the latest reading.

It has to be a separate process: Windows MIDI API calls made by rtmidi.MidiIn()
hold the GIL, so even on another thread they would freeze the window.
'''
from __future__ import annotations

import json
import subprocess
import sys
import threading

from midivis.input import port_helper


def _helper_command(interval: float) -> list[str]:
    if getattr(sys, 'frozen', False):   # packaged: sys.executable is the app itself
        return [sys.executable, port_helper.FLAG, str(interval)]
    return [sys.executable, port_helper.__file__, str(interval)]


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
                _helper_command(self._poll_interval),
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
