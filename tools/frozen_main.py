'''Entry point of the packaged app (see midivis.spec). From source, use main.py.'''
import os
import sys

from midivis.input import port_helper


def _log_to_file() -> None:
    '''There's no console, so keep what would be printed there, for troubleshooting.'''
    from midivis.settings import SETTINGS_DIR

    try:
        os.makedirs(SETTINGS_DIR, exist_ok=True)
        log = open(os.path.join(SETTINGS_DIR, 'log.txt'), 'w', encoding='utf-8', buffering=1)
    except OSError:
        return
    sys.stdout = sys.stderr = log


if sys.argv[1:2] == [port_helper.FLAG]:
    port_helper.run(sys.argv[2:])
else:
    _log_to_file()
    import main
    main.run()
