#!/usr/bin/env python3
"""Try the managed model row and its settings on a disposable tmux server."""
import os
import json
from pathlib import Path
import runpy
import shlex
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SESSION = 'dev-preview-1'
SID = 'preview-thread'
START = 'preview-start'


def private_environment(directory):
    return dict.fromkeys(('HOME', 'ZDOTDIR', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME',
                          'XDG_DATA_HOME', 'TMUX_TMPDIR', 'CODEX_HOME', 'CLAUDE_CONFIG_DIR',
                          'T_MODEL_PREVIEW_ROOT'), str(directory))


def sample(directory, action, token=None):
    os.environ.update(private_environment(directory))
    socket = str(directory / 'tmux.sock')
    pane = '%0'
    appearance = runpy.run_path(str(ROOT / 'libexec/t_session_appearance.py'))
    scope = appearance['stage_menu'].__globals__
    workflow = appearance['helper']('t_workflow')
    recovery = {**appearance['helper']('t_recovery'), 'current': lambda _: True}
    target = dict(agent='codex', sid=SID, start=START, cwd=str(directory), session=SESSION)
    priority = directory / SID / 't-priority.log'
    if action == 'start':
        document = workflow['defaults']()
        policy = document['workflows']['standard']
        policy['model_stages'] = ['planning', 'implementation']
        policy['implementation'].update(model='gpt-6.2-sol', effort='high', speed='standard')
        policy['planning'].update(model='gpt-6.2-astra', effort='high', speed='fast')
        config = workflow['config_path']()
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(workflow['encode'](document), encoding='utf-8')

    def sample_workflow(target):
        document, _ = workflow['load']()
        policy = workflow['effective'](document)
        policy.update(row_owner=[target['sid'], target['start']], conversation=appearance['read_settings'](
            priority.with_name('t-stage-settings.json')))
        return workflow, policy

    catalog = [dict(id=model, model=model, supportedReasoningEfforts=[{'reasoningEffort': e}
                    for e in ('low', 'medium', 'high', 'xhigh')],
                    serviceTiers=[{'id': 'priority'}, {'id': 'ultrafast'}])
               for model in ('gpt-6.2-astra', 'gpt-6.2-sol')]
    cli = runpy.run_path(str(ROOT / 'bin/t'))
    cli['_config_live_models'] = lambda _: catalog
    scope['verified_target'] = lambda *_: target
    scope['priority_path'] = lambda _: priority
    scope['workflow_for'] = sample_workflow
    real_helper = scope['helper']
    scope['helper'] = lambda name: ({'apply_thread_settings': lambda *_: False}
                                    if name == 't_workflow_sync' else real_helper(name))
    scope['report_work'] = scope['refresh_work_reports'] = lambda *_: None
    tmux = lambda *args: recovery['tmux'](socket, *args)
    # The same renderer and popup use a recorded sample in this disposable server.
    def sample_jobs():
        if appearance['stage_for'](tmux, pane, target) == ('session', 'waiting'):
            return []
        return [dict(id='42', label='Design checks', executable='design_check.py', started=time.time() - 15)]

    def paint_jobs():
        jobs = sample_jobs()
        snapshot = dict(count=len(jobs), checked=time.time(), rows=jobs)
        for option, value in [('@t-bg-state', json.dumps(snapshot)), ('@t-bg-sid', SID),
                              ('@t-bg-label', jobs[0]['label'] if jobs else ''),
                              ('@t-bg-until', str(int(time.time()) + 86400)), ('@t-status-clock', '%s')]:
            appearance['set_option'](tmux, pane, option, value)

    paint_jobs()
    tmux('set-environment', '-t', SESSION, 'CLAUDE_RESUME_ID', SID)
    bg = real_helper('t_background_terminals')
    bg['menu'].__globals__['native_rows'] = lambda _: sample_jobs()
    previous_helper = scope['helper']
    scope['helper'] = lambda name: bg if name == 't_background_terminals' else previous_helper(name)
    if action == 'stages':
        return appearance['stage_menu'](recovery, socket, pane, SID, START, token or 't-more', cli=cli)
    if action == 'setting':
        return appearance['setting'](recovery, socket, pane, SID, START, token)
    if action == 'popup':
        appearance['popup'](recovery, socket, pane, cli=cli)
        paint_jobs()
        return
    if action == 'toggle':
        return appearance['change_priority'](tmux, pane, target, priority)
    tmux('set-option', '-g', 'mouse', 'on')
    prefix = [sys.executable, str(Path(__file__).resolve()), '--sample']
    for option, verb in [(appearance['COMMAND'], 'popup'), (appearance['TOGGLE'], 'toggle'),
                         ('@t-appearance-menu', 'stages'), ('@t-appearance-setting', 'setting')]:
        appearance['set_option'](tmux, pane, option, shlex.join([*prefix, verb]))
    appearance['install_status_badge'](tmux, SESSION, pane)
    show = ('tmux -S #{q:socket_path} display-popup -E -B -c #{q:client_name} '
            + appearance['POPUP_SIZE'] + ' #{q:@t-appearance-command}')
    appearance['bind_prefix'](tmux, 'a', appearance['NOTE'], appearance['LEGACY_NOTE'], '#{@t-appearance-command}', show, 'Unavailable')
    sample_prs = [dict(number=42, state='OPEN'), dict(number=37, state='MERGED')]
    pane_pid = tmux('display-message', '-p', '-t', pane, '#{pane_pid}').stdout.strip()
    for option, value in [('@t-pr-pid', pane_pid), ('@t-pr-sid', SID),
                          ('@t-pr-display', appearance['pr_status_format']()),
                          *zip(appearance['PR_OPTIONS'], appearance['pr_status_labels'](sample_prs))]:
        appearance['set_option'](tmux, pane, option, value)
    _, current = scope['workflow_for'](target)
    section, stage = appearance['stage_for'](tmux, pane, target)
    appearance['apply_current'](tmux, pane, appearance['priority'](priority), section, stage, workflow, current)
    appearance['paint_workflow'](tmux, pane, workflow, current, 'codex', section, stage)
    if action == 'refresh':
        return
    tmux('select-pane', '-t', pane, '-T', 'Model settings preview')
    print('Sample conversation')
    print('Click a model for settings. Click a stage name to turn it off or on.')
    print('Click Design checks for sample background terminal details.')
    print('Click session workflow for Global settings, or press Ctrl-b then a.')
    print('Press Enter here to exit.')
    try:
        input()
    except (KeyboardInterrupt, EOFError):
        pass


def main():
    if sys.argv[1:2] == ['--sample']:
        sample(Path(os.environ['T_MODEL_PREVIEW_ROOT']), *sys.argv[2:])
        return 0
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print('Run this preview in an interactive terminal.', file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix='t-model-preview-') as directory:
        env = {k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_') and k not in ('TMUX', 'TMUX_PANE')}
        env.update(private_environment(directory))
        start = ['tmux', '-S', str(Path(directory) / 'tmux.sock'), '-f', '/dev/null']
        command = shlex.join([sys.executable, str(Path(__file__).resolve()), '--sample', 'start'])
        try:
            subprocess.run([*start, 'new-session', '-d', '-s', SESSION, command], env=env, check=True)
            return subprocess.call([*start, 'attach-session', '-t', SESSION], env=env)
        finally:
            subprocess.run([*start, 'kill-server'], env=env, capture_output=True)


if __name__ == '__main__':
    raise SystemExit(main())
