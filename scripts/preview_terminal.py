#!/usr/bin/env python3
"""Try the production Air picker with disposable sample sessions; no real actions."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = (
    'local\tdemo-a\t/sample/api\tapi-2\tdetached\tactive\tFix login redirect\tcodex\tgpt-test-astra\t2026-11-15T18:42:00Z\n'
    'local\tdemo-b\t/sample/web\tweb-4\tdetached\tidle\tPolish dashboard navigation\tclaude\tclaude-test-model\t2026-11-15T18:26:00Z\n'
    'local\tdemo-c\t/sample/tools\ttools-3\tdetached\tactive\tReview CLI changes\tcodex\tgpt-test-sol\t2026-11-15T17:40:00Z\n'
    'local\tdemo-d\t/sample/api\tapi-7\tattached\tactive\tAdd session tests\tcodex\tgpt-test-sol\t2026-11-15T17:20:00Z\n'
)


def main():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print('Open this preview from an interactive terminal.', file=sys.stderr)
        return 2
    if not shutil.which('fzf'):
        print('The terminal preview requires fzf.', file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix='t-air-preview-') as temporary:
        home = Path(temporary)
        env = {key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_')}
        size = shutil.get_terminal_size()
        env.update(HOME=temporary, ZDOTDIR=temporary, XDG_CONFIG_HOME=temporary,
                   XDG_CACHE_HOME=temporary, XDG_STATE_HOME=temporary,
                   CODEX_HOME=str(home / 'codex'), CLAUDE_CONFIG_DIR=str(home / 'claude'),
                   TMPDIR=temporary, T_HOME=str(ROOT), T_PICKER_SESSION_FILTERS='open',
                   T_PICKER_SOURCE_ROWS=SAMPLE, COLUMNS=str(size.columns), LINES=str(size.lines),
                   FZF_DEFAULT_OPTS='', FZF_DEFAULT_OPTS_FILE='/dev/null')
        rendered = subprocess.check_output(
            [sys.executable, str(ROOT / 'bin/t'), '__session-picker-rows', '--compact', '--header', '--last-turn'],
            input=SAMPLE, text=True, env=env).splitlines()
        env['T_PICKER_COLUMNS'] = rendered[0]
        (home / 'all').write_text('\n'.join(rendered[1:]) + '\n')
        (home / 'default').write_text('\n'.join(row for row in rendered[1:]
                                              if row.split('\t')[2] != 'attached') + '\n')
        (home / 'close.zsh').write_text('print -r -- "Sample session closed (preview only)"\n')
        env['T_PICKER_KILL_CALLBACK'] = str(home / 'close.zsh')
        print('Sample sessions · Open and Close are simulated. Esc exits.', flush=True)
        script = ('. ' + shlex.quote(str(ROOT / 'ui/fzf.sh')) + '\n'
                  '_t_fzf_filtered "$(cat "$HOME/default")" "$(cat "$HOME/all")" '
                  'open Unattached "" "" --prompt="Search sessions > " --with-nth=5,4')
        result = subprocess.run(['/bin/sh', '-c', script], env=env, stdout=subprocess.PIPE, text=True)
        if result.returncode == 0:
            print('Sample selection: ' + ', '.join(row.split('\t')[1] for row in result.stdout.splitlines()))
        return result.returncode


if __name__ == '__main__':
    raise SystemExit(main())
