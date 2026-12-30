"""Scoped native workflow context and session-boundary delivery."""
import json
from pathlib import Path
import re
import runpy
import sys


def context(tool, cwd):
    return resolved_context(tool, cwd)[0]


def resolved_context(tool, cwd):
    """Use one workflow snapshot for the native instructions and model selection."""
    w = runpy.run_path(str(Path(__file__).with_name('t_workflow.py')))
    document, saved = w['load']()
    if saved is None:
        if tool == 'aider':
            return w['discovery_guidance'](tool), None
        return '', None
    resolved = w['resolve_context'](document, cwd, tool)
    text = resolved['text']
    appearance = runpy.run_path(str(Path(__file__).with_name('t_session_appearance.py')))
    runtime = appearance['reporting_context'](tool, cwd)
    if runtime:
        text += '\n\n' + runtime
    # Native hook output has finite context limits. Never silently truncate a
    # safety rule or custom instruction: request the complete scoped read.
    if len(text.encode('utf-8')) > 8000:
        text = w['fallback'](tool) + ('\n\n' + runtime if runtime else '')
    return text, resolved['workflow'] if resolved['enabled'] else None


def stage_guidance(appearance, tool, sid, cwd):
    if tool not in ('codex', 'claude') or not re.fullmatch(r'[a-zA-Z0-9-]{1,80}', sid):
        return ''
    try:
        target = dict(agent=tool, sid=sid, cwd=cwd)
        prefs = appearance['conversation_settings'](target)
    except (OSError, ValueError):
        return ''
    if not any(prefs.values()):
        return ''
    workflow, policy = appearance['workflow_for'](target)
    stages = appearance['stage_rows'](workflow, policy, tool)
    if len(stages) < 2:
        return ''
    enabled = [key for key, _, _ in stages[1:] if key not in prefs.get('off', [])]
    parts = ['Conversation-specific stage settings override the scoped stage guidance.']
    parts.append('When staged work applies, run only these stages in order: ' + ', '.join(enabled) + '.' if enabled
                 else 'All workflow stages are off. Skip stage-specific work and delegation.')
    if prefs.get('single'):
        model = workflow['main_session_settings'](policy, tool).get('model') or 'the current lead model'
        parts.append('Use ' + model + ' for every enabled model stage.')
    for stage in enabled:
        if stage not in workflow['MODEL_STAGES']:
            continue
        role, settings = appearance['role_model'](workflow, policy, tool, stage)
        overrides = appearance['model_override'](prefs, role, settings.get('model'))
        if overrides:
            selection = ', '.join(key + ' ' + value for key, value in overrides.items())
            parts.append(f'For {stage}, use {settings["model"]} with {selection} when supported.')
    parts.append('Keep repository and delivery requirements in force.')
    return ' '.join(parts)



def turn_context(tool, cwd, sid, *, boundary='turn'):
    sync = runpy.run_path(str(Path(__file__).with_name('t_workflow_sync.py')))
    return sync['boundary_context'](tool, cwd, sid, boundary=boundary)


if __name__ == '__main__':
    try:
        tool, cwd = sys.argv[1:3]
        text = context(tool, cwd)
        if len(sys.argv) == 5:
            appearance = runpy.run_path(str(Path(__file__).with_name('t_session_appearance.py')))
            report = appearance['reporting_instructions'](tool, *sys.argv[3:5])
            stages = stage_guidance(appearance, tool, sys.argv[3], cwd)
            text = '\n\n'.join(part for part in (text, stages, report) if part)
        if text:
            print(json.dumps({'additional_context': text} if tool == 'cursor' else {
                'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': text}}))
    except Exception as exc:
        print('t workflow context unavailable: ' + str(exc), file=sys.stderr)
