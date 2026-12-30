"""External editor using the real inference menu before public workflow save."""
import json
from pathlib import Path
import runpy
import signal
import sys

mode, source, filename = sys.argv[1:]
path = Path(filename)
document = json.loads(path.read_text())
value = dict(mode=mode, on_cloud_failure='ask' if mode == 'manual' else 'pause',
             provider='lmstudio', model='fixture-text')
if mode == 'disabled':
    commands = runpy.run_path(str(Path(source) / 'bin/t'))
    routing = runpy.run_path(str(Path(source) / 'libexec/t_local_inference.py'))
    def timeout(signum, frame):
        raise AssertionError('Routing menu did not accept Ask with workers disabled')
    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(10)
    ui = commands['_RailUI']()
    try:
        ui.raw()
        value = routing['workflow_menu'](ui, value)
    finally:
        ui.restore()
        signal.alarm(0)
    assert value['mode'] == 'disabled' and value['on_cloud_failure'] == 'ask', value
    assert 'Local delegation is disabled' in routing['instructions'](value)
document['inference'] = value
path.write_text(json.dumps(document))
