'''The child process that lists MIDI ports for device_enum.py: prints the current
ports as one line of JSON every few seconds, until its output is closed.

Run as a script from source. A packaged app has no Python interpreter to run a
script with, so there the app's own executable is started with FLAG, and
tools/frozen_main.py calls run().
'''
import json
import os
import sys
import time

FLAG = '--midi-port-helper'


def run(args: list[str]) -> None:
    import rtmidi

    interval = float(args[0]) if args else 5.0
    while True:
        try:
            ports = rtmidi.MidiIn().get_ports()
        except Exception:
            ports = []
        try:
            # Not print(): sys.stdout can be None in a windowed executable.
            os.write(1, (json.dumps(ports) + '\n').encode())
        except OSError:
            return   # the app is gone, possibly without having stopped us
        time.sleep(interval)


if __name__ == '__main__':
    run(sys.argv[1:])
