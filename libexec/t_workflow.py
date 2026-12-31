"""Account-local staged agent preferences and managed native instructions.

Saved settings select main-session launch defaults; stage delegation remains guidance.
"""
import copy
import fcntl
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import stat
import subprocess
import sys
import tempfile

BEGIN = '<!-- t agent-workflow: begin -->'
END = '<!-- t agent-workflow: end -->'
ISSUE_BEGIN = '<!-- t public-issues: begin -->'
ISSUE_END = '<!-- t public-issues: end -->'
EFFORTS = ('minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')
SPEEDS = ('inherit', 'standard', 'fast', 'ultrafast')
SEPARATE_STAGES = ('planning', 'review')
MODEL_STAGES = ('planning', 'implementation', 'review')
WORKFLOW_PHASES = {
    'planning': ('Plan', 'Plan the approach'),
    'implementation': ('Build', 'Make the changes'),
    'review': ('Review', 'Check before the PR'),
    'delivery': ('Deliver', 'Final checks and handoff'),
}
BACKGROUND_PALETTES = ('standard', 'priority')
BACKGROUND_DEFAULTS = {
    'idle': ('default', '#452563'),
    'waiting': ('#60441f', '#72532a'),
    'planning': ('#17283b', '#344d6a'),
    'implementation': ('#344969', '#464260'),
    'review': ('#163233', '#2a5558'),
    'custom': ('#3b2733', '#613c53'),
}
BACKGROUND_HEX = re.compile(r'#[0-9a-fA-F]{6}')
# Timing labels are persisted with custom stages and shared by the editor.
STAGE_SECTIONS = {
    'workflow': ('Before planning', 'After planning', 'Before implementation',
                 'After implementation', 'Before review', 'After review'),
    'frontend': ('Before HTML prototype', 'After HTML prototype', 'Before in-app design', 'After in-app design'),
    'cli': ('Before CLI implementation', 'After CLI implementation', 'Before local CLI test', 'After local CLI test', 'Before opening the PR'),
    'before_pr': ('Before pre-PR checks', 'After pre-PR checks', 'Before review approval', 'After review approval'),
    'pull_requests': ('Before opening the PR', 'After opening the PR'),
    'during_pr': ('Before PR checks', 'After PR checks', 'Before merge'),
    'after_pr': ('After merge', 'Before release', 'After release'),
}
STAGE_SECTION_LABELS = {
    'workflow': 'Workflow', 'frontend': 'Frontend', 'cli': 'CLI', 'before_pr': 'Before PR',
    'pull_requests': 'Pull requests', 'during_pr': 'During PR', 'after_pr': 'After PR',
}
TOOLS = ('codex', 'claude', 'cursor', 'opencode', 'aider', 'ori')
MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@+\[\](),=-]*')
PERMISSIONS = {
    'codex': {
        'ask': {'label': 'Ask for approval', 'args': ['--sandbox', 'workspace-write', '--ask-for-approval', 'on-request', '-c', 'approvals_reviewer="user"']},
        'auto': {'label': 'Approve for me', 'args': ['--sandbox', 'workspace-write', '--ask-for-approval', 'on-request', '-c', 'approvals_reviewer="auto_review"']},
        'full': {'label': 'Full access', 'args': ['--sandbox', 'danger-full-access', '--ask-for-approval', 'never']},
        'read_only': {'label': 'Read only', 'args': ['--sandbox', 'read-only', '--ask-for-approval', 'never']},
    },
    'claude': {
        mode: {'label': label, 'args': ['--permission-mode', mode]}
        for mode, label in (('manual', 'Ask for approval'), ('acceptEdits', 'Approve edits'),
                            ('auto', 'Auto'), ('bypassPermissions', 'Full access'), ('plan', 'Plan only'))
    },
}
# One catalogue drives validation, menu choices, summaries and native instructions.
# Absent keys mean no preference, not a directive to do the opposite.
BEHAVIORS = {
    'job_watching': {'label': 'Job watching', 'choices': {
        'automatic': ('Automatically', 'Watch submitted jobs with bounded code-driven waits, rather than repeated model-driven polling. Retain the run ID, snapshot or commit, and next authorized task step. Use `t runners runs watch ID --timeout 60 --json` for runner receipts, `wait_task` for local worker tasks, and `t runners runs watch OWNER/REPO#PR@HEAD_SHA --timeout 60 --json` for GitHub checks. Recheck the PR head before accepting CI results. A timed-out wait leaves the job pending; stopping observation does not cancel it. On success use `t runners runs inspect ID` for runner evidence (retrieve retained logs when needed) and continue the next authorized step; on failure diagnose, fix and rerun affected checks. Resolve cancelled or unavailable jobs explicitly. A detached watcher alone cannot wake an agent: use supported notifications or resume the bounded wait. Preserve all approval gates.'),
        'on_request': ('Only when requested', 'Watch jobs only when explicitly requested or required by the task or repository. Keep pending jobs and their next steps identifiable; never treat a pending, unavailable or timed-out wait as successful validation.'),
    }},
    'design_system': {'label': 'Design system', 'choices': {
        'auto': ('Automatically', (
            'For user-facing design, including terminal interfaces, automatically discover repository-owned '
            'design guidance in the active worktree. Reuse its components, tokens, styles and interaction '
            'patterns in prototypes and implementation. Prefer a safe root DESIGN.md, then a single root '
            'design-system.md or design_system.md, then a single discovered source. Discovery considers '
            'design documentation, links from agent instructions, and local tokens/components/Storybook; '
            'exclude dependencies, generated files and symlinks. If candidates are ambiguous, ask the user '
            'to choose. Explicit repository selections override discovery. '
            'With automatic discovery and no existing source, establish a repository-owned design system '
            'in the first user-facing iteration. Include it in the first authored commit when that commit '
            'introduces the interface. For an existing interface without guidance, use the next authorized '
            'interface change. Link DESIGN.md from repository agent instructions, include a representative '
            'rendered example, and add a reproducible check for an actual design decision. '
            'Follow the user’s and repository’s validation schedule. By default run the design check before '
            'opening a design-related PR, in nightly CI, and as a release gate for the exact release commit '
            'where the project publishes releases. Workflow preferences govern preview timing and approval.'
        )),
        'off': ('Off', 'Do not add design-system discovery or a selected design-source instruction from this workflow. Continue following repository and task instructions.'),
        'repo': ('Automatically', 'Compatibility spelling for automatic repository design-system discovery.'),
    }},
    'cli_planning_preview': {'label': 'CLI planning preview', 'choices': {
        'before_implementation': ('Before implementation', 'For new public commands and command improvements, prepare a local interactive HTML planning preview before substantial implementation. Follow repository design guidance, demonstrate affected flows and relevant empty/error states with labeled sample data, and isolate the prototype from real configuration. This is separate from trying the implemented command.'),
        'on_request': ('Only when requested', 'Prepare a CLI planning preview only when explicitly requested, unless repository or task instructions require one. This is separate from previewing the working command.'),
    }},
    'cli_planning_approval': {'label': 'CLI planning preview approval', 'choices': {
        'required': ('Required', 'When a CLI planning preview is requested or due, wait for explicit user approval before substantial implementation. Work needed for the prototype is allowed. This choice alone does not request a preview or override request-only planning timing; working-command previews and PR approvals remain separate.'),
        'not_required': ('Not required', 'Do not add an approval gate solely for a CLI planning preview. Honor repository and task instructions and separate PR approval requirements.'),
    }},
    'worktree': {'label': 'Worktree', 'choices': {
        'isolated': ('Isolated worktree', 'Reuse an appropriate existing isolated worktree, or create one before implementation.'),
        'current': ('Current worktree', 'Use the current worktree, subject to explicit task instructions and repository safety rules.'),
    }},
    'preview': {'label': 'Local preview', 'choices': {
        'ui_changes': ('Preview UI changes', 'For UI changes, run the available local preview and inspect the changed UI. Report unavailable preview tools or verification limitations accurately.'),
        'before_implementation': ('Design preview first', 'For design and UI work, prepare and show a local design preview before substantial implementation. Wait for user feedback before continuing implementation. Report unavailable preview tools or verification limitations accurately.'),
        'on_request': ('Only when requested', 'Run a local preview only when explicitly requested, unless higher-priority instructions require it.'),
    }},
    'validation': {'label': 'Validation', 'choices': {
        'relevant': ('Relevant checks', 'Run the relevant documented checks for the change and report their results.'),
        'full': ('Full documented checks', 'Run the full documented validation suite and report its results and any unavailable checks.'),
    }},
    'delivery': {'label': 'Delivery', 'choices': {
        'review': ('Leave for review', 'Leave changes uncommitted for user review unless explicit task instructions or repository rules require otherwise.'),
        'pull_request': ('Open PR when ready; do not merge', 'When implementation and required checks are ready, commit, push and open a pull request without an extra confirmation. Do not merge or enable auto-merge from this preference.'),
        'draft_pull_request': ('Open a draft PR', 'When implementation and relevant checks are ready, commit, push and open a draft pull request. Leave it as a draft; do not mark it ready, merge or enable auto-merge from this preference.'),
        'ask_before_pr': ('Wait for approval before PR', 'Complete implementation and relevant checks, present a concrete reviewable result, then wait for explicit user approval before pushing or creating a pull request.'),
        'local_review': ('Install / preview locally first', 'Complete implementation and relevant checks, then use the documented local install or preview path appropriate to the project so the user can try the result. Respect existing authorization for installation and report unavailable tools accurately. Present how to try it and wait for explicit user feedback and approval before pushing or creating a pull request.'),
        'auto_merge': ('Auto-merge when authorized', 'Commit, push and open a pull request under repository merge policy and required checks. When authorized and supported, enable auto-merge and monitor it through completion; report any blocker accurately.'),
    }},
    'pr_review': {'label': 'Agent review before PR', 'choices': {
        'review': ('Enabled', 'Before opening a pull request, review the actual diff and validation results and address findings. Use the selected review worker when model stages are enabled and Review is selected; otherwise review in the main conversation. Honor selected tests and previews, PR timing, state and merge preferences, required external approvals, repository rules and task instructions.'),
        'skip': ('Disabled', 'Skip the pre-PR agent review pass. Run neither a main-session review pass nor a review worker solely from this workflow, even when the Review model stage is selected. The main conversation still owns correctness, selected tests and previews, fixes and delivery. Preserve PR timing, state and merge preferences, required external approvals and higher-priority repository and task instructions, including explicit review requirements.'),
    }},
    'pr_open': {'label': 'When to open PR', 'choices': {
        'automatic': ('Automatically when ready', 'When the work is ready under the selected preview and validation preferences, commit, push and open a pull request without another confirmation. Honor any required preview approval and repository or task instructions.'),
        'on_request': ('Only when I ask', 'Prepare a concrete reviewable result, then wait for an explicit user request or approval before pushing or opening a pull request, subject to repository and task instructions.'),
    }},
    'pr_state': {'label': 'Pull request state', 'choices': {
        'ready': ('Ready for review', 'Create pull requests ready for review. Required CI still runs and all required checks and merge gates remain in effect.'),
        'draft': ('Draft', 'Open pull requests as drafts and wait for user approval before marking them ready for review.'),
    }},
    'pr_merge': {'label': 'Merge pull request', 'choices': {
        'automatic': ('Automerge', 'Once a pull request is ready for review, enable automatic merging without another confirmation under repository policy and monitor required checks through completion. Do not promote drafts automatically. Never bypass required checks or branch protections.'),
        'on_request': ('When I ask', 'Wait for an explicit user request or approval before merging or enabling automatic merging, subject to repository and task instructions.'),
    }},
    'preview_target': {'label': 'Local preview applies to', 'choices': {
        'frontend': ('Frontend', 'Apply selected local-preview timing and preview-approval preferences to frontend changes only. This applicability choice does not request a preview by itself.'),
        'cli': ('CLI', 'Apply selected local-preview timing and preview-approval preferences to command-line tool changes only. This applicability choice does not request a preview by itself.'),
        'both': ('Frontend and CLI', 'Apply selected local-preview timing and preview-approval preferences to frontend and command-line tool changes. This applicability choice does not request a preview by itself.'),
    }},
    'frontend_enabled': {'label': 'Frontend preview', 'choices': {
        'enabled': ('Enabled', 'Apply selected frontend preview preferences. Enabling frontend previews does not request a preview by itself; honor selected preview timing and approval preferences, repository rules and task instructions.'),
        'disabled': ('Disabled', 'Do not prepare frontend previews solely from these workflow preferences. Honor explicit task instructions and repository rules.'),
    }},
    'cli_enabled': {'label': 'CLI preview', 'choices': {
        'enabled': ('Enabled', 'Apply selected command-line tool preview preferences. Enabling CLI previews does not request a preview by itself; honor selected preview timing, repository rules and task instructions.'),
        'disabled': ('Disabled', 'Do not prepare command-line tool previews solely from these workflow preferences. Honor explicit task instructions and repository rules.'),
    }},
    'local_preview': {'label': 'When to preview', 'choices': {
        'when_ready': ('Automatically when ready', 'When the work is ready to try, prepare its supported local preview: a development install or command for a CLI, or a local HTML or application browser preview for a frontend. Explain how the user can access it and report unavailable preview tools accurately.'),
        'before_pr': ('Preview, then ask to open PR', 'Prepare the supported local preview: a development install or command for a CLI, or a local HTML or application browser preview for a frontend. Explain how to try it, then wait for explicit user feedback and approval before pushing or opening a pull request. Honor repository and task instructions.'),
        'on_request': ('Only when I ask', 'Prepare a local preview only when the user requests it, unless repository or task instructions require one.'),
    }},
    'preview_approval': {'label': 'Preview approval before PR', 'choices': {
        'required': ('Wait for my approval', 'Before pushing or opening a pull request, wait until the user has reviewed the local preview and explicitly approved proceeding. Respect the selected preview timing, explicit task instructions and repository rules.'),
        'not_required': ('No approval needed', 'Do not add a preview approval gate solely from this preference. This does not authorize pushing or opening a pull request or override selected PR preferences, explicit task instructions or repository rules.'),
    }},
    'cli_preview': {'label': 'CLI preview method', 'choices': {
        'install': ('Install locally', 'For command-line tool previews, use the supported development installation or relink mechanism and clearly identify the development version. Honor repository installation and isolation rules.'),
        'run': ('Run from the repo', 'For command-line tool previews, run the repository-supported development command directly and show the user how to invoke it.'),
    }},
    'cli_launch': {'label': 'Run command', 'choices': {
        'automatic': ('Automatically', 'For command-line tool previews, once the selected CLI preview has been prepared, launch its repository-supported preview command using the configured method: the installed development version or the command run from the repository. Honor the CLI preview\'s resolved timing: do not start a request-only preview before the user requests it. This launch preference does not itself request a preview or change PR or test preferences. Launch only the supported preview command, never arbitrary production or destructive commands. For an interactive CLI, use a supported usable interactive terminal when available; if launch is unavailable, report the limitation and exact command without claiming it ran. Honor repository and task instructions.'),
        'on_request': ('Only when I ask', 'For command-line tool previews, prepare the invocation using the configured preview method, then wait for an explicit user request before launching its repository-supported preview command. Honor the CLI preview\'s resolved timing. This launch preference does not itself request a preview or change PR or test preferences. Launch only the supported preview command, never arbitrary production or destructive commands. For an interactive CLI, use a supported usable interactive terminal when available; if launch is unavailable, report the limitation and exact command without claiming it ran. Honor repository and task instructions.'),
    }},
    'frontend_design': {'label': 'Design approach', 'choices': {
        'standalone_html': ('Separate HTML prototype', 'When a frontend design prototype is requested or due, create an interactive standalone HTML prototype outside the application. This design approach does not request a preview by itself; honor preview enablement, timing, approval and explicit task instructions.'),
        'html_then_app': ('HTML preview → In-app review', 'Start with a standalone interactive HTML preview. After design approval, implement and review the design in the app.'),
        'none': ('No design stages', 'Follow task and repository design instructions without any additional workflow design stages.'),
        'in_app': ('In the app', 'When a frontend design prototype is requested or due, use the actual application and its existing components and development setup. This design approach does not authorize substantial implementation before required approval or request a preview by itself; honor preview enablement, timing and explicit task instructions.'),
    }},
    'design_approval': {'label': 'Design approval', 'choices': {
        'required': ('Required', 'For design and UI work, prepare and show a design preview before substantial implementation, then wait for user feedback and approval before continuing. Report unavailable preview tools accurately.'),
        'continue': ('Not required', 'After preparing the design, continue implementation without an additional design approval step unless repository or task instructions require one.'),
    }},
    'frontend_preview': {'label': 'Web preview method', 'choices': {
        'fast_reload': ('Fast reload', 'For frontend previews, use the supported local development server and fast reload when available so design changes can be inspected promptly. Report unsupported preview capabilities accurately.'),
        'rebuild': ('Build', 'For frontend previews, rebuild using the supported preview command after relevant changes and show the updated result.'),
    }},
    'computer_use': {'label': 'Computer Use & Chrome', 'choices': {
        'on_request': ('Only when I ask', 'Use desktop controls or open, focus, or operate a visible browser only when the user explicitly requests that action. Share preview links in chat.'),
        'allow': ('Allow automatically', 'Desktop controls and visible browser use are available when needed for the task. Follow the separate preview-opening preference when sharing previews.'),
    }},
    'frontend_browser': {'label': 'Open in browser', 'choices': {
        'automatic': ('Open automatically', 'When automatic desktop access is allowed, open the available local preview URL in the user\'s browser after the preview server or build is ready. This browser preference does not itself authorize starting a preview or change selected preview timing, approval or pull request preferences. Honor repository and task instructions and report unavailable browser capabilities accurately.'),
        'on_request': ('Send link only', 'For frontend previews, send the verified local preview link in chat. Open the local preview URL in the user\'s browser only on explicit request. This browser preference does not itself authorize starting a preview or change selected preview timing, approval or pull request preferences. Honor repository and task instructions.'),
    }},
    'test_timing': {'label': 'When to run tests', 'choices': {
        'during_work': ('Local: during work', 'Run relevant local checks as implementation progresses and report results. Keep required checks and repository validation rules intact.'),
        'before_preview': ('Local: before preview', 'Run relevant local checks before exposing the local preview and report results. Keep required checks and repository validation rules intact.'),
        'before_pr': ('Local: before PR', 'Run relevant local checks before pushing or opening a pull request and report results. Keep required checks and repository validation rules intact.'),
        'pr_ci': ('On PR CI', 'Use the pull request\'s required CI for validation. Do not run routine local test, lint, coverage or compilation suites during planning, previews, imports or implementation, or add a local full-suite gate before opening the PR. A list of required checks does not by itself require local execution or change this timing. Before running a local validation command, identify the explicit user request or specific repository rule requiring it locally at that point, and state that reason. Preview approval remains separate. After opening the PR, monitor required CI and resolve failures before merge. Keep required checks and branch protections intact; explicit task instructions and repository rules remain authoritative.'),
    }},
}

BEHAVIORS['pr_check_fixes'] = {'label': 'Fix failed checks', 'choices': {
    'automatic': ('Automatically', 'Investigate and fix failures attributable to the current PR while monitoring its checks.'),
    'on_request': ('Only when I ask', 'Report failed PR checks and wait for the user to request a fix.'),
}}
BEHAVIORS['pr_release'] = {'label': 'Release after merge', 'choices': {
    'tag': ('Cut a release tag', 'After the PR merges, follow the repository release policy and its required validation before cutting a release tag.'),
    'on_request': ('Only when I ask', 'Wait for the user to request a release after merge.'),
}}
BEHAVIORS['preview_pr_approval'] = copy.deepcopy(BEHAVIORS['preview_approval'])
BEHAVIORS['preview_pr_approval']['label'] = 'Approval before PR'
BEHAVIORS['preview_launch'] = {'label': 'Open/run preview', 'choices': {
    'automatic': ('Automatically', 'Open or run an available preview automatically after it is prepared under its selected timing. This preference does not itself request a preview or override request-only preview timing.'),
    'on_request': ('Only when I ask', 'Wait for an explicit user request before opening or running an available preview. This preference does not itself request a preview or change PR or test preferences.'),
}}
PREVIEW_DEFAULTS = {'timing': 'local_preview', 'approval': 'preview_pr_approval', 'launch': 'preview_launch'}
PREVIEW_OVERRIDES = {
    kind: {'timing': kind + '_preview_timing', 'approval': kind + '_preview_pr_approval',
           'launch': 'frontend_browser' if kind == 'frontend' else 'cli_launch'}
    for kind in ('frontend', 'cli')
}
BEHAVIORS['implement_before_approval'] = {'label': 'Implement before approval', 'choices': {
    'yes': ('Yes', 'Allow substantial implementation before preview approval. This preference does not authorize pushing, opening or merging a pull request; honor independent PR preferences, repository rules and task instructions.'),
    'no': ('No', 'Wait for explicit user approval of a lightweight preview before substantial implementation. Allow the preview or prototype work needed to obtain approval. This preference does not authorize pushing, opening or merging a pull request; honor independent PR preferences, repository rules and task instructions.'),
}}
# Retain old shared/CLI keys for saved-policy validation only.
BEHAVIORS['frontend_implement_before_approval'] = copy.deepcopy(BEHAVIORS['implement_before_approval'])
BEHAVIORS['cli_implement_before_approval'] = copy.deepcopy(BEHAVIORS['implement_before_approval'])
for _kind, _keys in PREVIEW_OVERRIDES.items():
    for _setting, _key in _keys.items():
        if _key in BEHAVIORS:
            continue
        _parent = PREVIEW_DEFAULTS[_setting]
        BEHAVIORS[_key] = {
            'label': ('CLI' if _kind == 'cli' else 'Frontend') + ' ' + BEHAVIORS[_parent]['label'].lower(),
            'choices': {value: choice for value, choice in BEHAVIORS[_parent]['choices'].items()
                        if value != 'before_pr'},
        }


# Canonical fallbacks are resolved at use time, never copied into saved overrides.
BEHAVIOR_DEFAULTS = {
    'design_system': 'auto', 'frontend_design': 'standalone_html',
    'pr_review': 'review', 'pr_open': 'on_request', 'pr_state': 'ready', 'pr_merge': 'on_request',
    'frontend_enabled': 'enabled', 'cli_enabled': 'enabled',
    'local_preview': 'when_ready', 'preview_pr_approval': 'required', 'preview_launch': 'on_request',
    'frontend_implement_before_approval': 'no', 'frontend_preview': 'fast_reload',
    'computer_use': 'on_request', 'frontend_browser': 'on_request', 'cli_preview': 'run', 'cli_launch': 'on_request',
    'cli_planning_preview': 'before_implementation', 'cli_planning_approval': 'required',
    'test_timing': 'before_pr', 'job_watching': 'automatic',
    'pr_check_fixes': 'automatic', 'pr_release': 'on_request',
}


def resolved_behaviors(behaviors):
    explicit = effective_behaviors(behaviors)
    result = dict(BEHAVIOR_DEFAULTS, **explicit)
    if explicit.get('design_system') == 'repo':
        result['design_system'] = 'auto'
    for kind in ('frontend', 'cli'):
        result[kind + '_enabled'] = 'enabled' if preview_enabled(explicit, kind) else 'disabled'
    if 'preview_launch' in explicit:
        for child in ('frontend_browser', 'cli_launch'):
            if child not in explicit:
                result[child] = explicit['preview_launch']
    return result


def effective_behaviors(behaviors):
    """Resolve legacy choices without changing the saved workflow or raw JSON."""
    result = {}
    preview = {
        'ui_changes': {'local_preview': 'when_ready'},
        'before_implementation': {'design_approval': 'required'},
        'on_request': {'local_preview': 'on_request'},
    }
    delivery = {
        'pull_request': {'pr_open': 'automatic', 'pr_state': 'ready', 'pr_merge': 'on_request'},
        'draft_pull_request': {'pr_open': 'automatic', 'pr_state': 'draft', 'pr_merge': 'on_request'},
        'auto_merge': {'pr_open': 'automatic', 'pr_state': 'ready', 'pr_merge': 'automatic'},
        'review': {'pr_open': 'on_request', 'pr_merge': 'on_request'},
        'ask_before_pr': {'pr_open': 'on_request', 'pr_merge': 'on_request'},
        'local_review': {'pr_open': 'automatic', 'pr_merge': 'on_request',
                         'local_preview': 'when_ready', 'preview_approval': 'required'},
    }
    result.update(preview.get(behaviors.get('preview'), {}))
    result.update(delivery.get(behaviors.get('delivery'), {}))
    result.update({key: value for key, value in behaviors.items() if key not in ('preview', 'delivery')})
    if result.get('local_preview') == 'before_pr':
        result['local_preview'] = 'when_ready'
        result.setdefault('preview_approval', 'required')
    legacy_approval = {'required': 'required', 'continue': 'not_required'}.get(result.pop('design_approval', None))
    if legacy_approval:
        result.setdefault('preview_approval', legacy_approval)
    legacy_preview_approval = result.pop('preview_approval', None)
    if legacy_preview_approval:
        result.setdefault('implement_before_approval',
                          'no' if legacy_preview_approval == 'required' else 'yes')
    legacy_implementation = result.pop('implement_before_approval', None)
    if legacy_implementation:
        result.setdefault('frontend_implement_before_approval', legacy_implementation)
    result.pop('cli_implement_before_approval', None)
    if behaviors.get('delivery') == 'review' and result.get('pr_open') != 'automatic':
        result['delivery'] = 'review'  # Its leave-uncommitted rule is more specific than waiting for a PR.
    if 'test_timing' in result:
        result.pop('validation', None)
    return result


def preview_enabled(behaviors, kind):
    """Resolve each independent preview switch without changing legacy storage."""
    if kind not in ('frontend', 'cli'):
        raise ValueError('preview kind must be frontend or cli')
    value = behaviors.get(kind + '_enabled')
    if value is not None:
        return value == 'enabled'
    target = behaviors.get('preview_target')
    return target is None or target == 'both' or target == kind


def preview_preferences(behaviors, kind):
    """Resolve live defaults and child overrides, retaining each choice's source."""
    enabled = preview_enabled(behaviors, kind)
    effective = resolved_behaviors(behaviors)
    result = {'enabled': enabled}
    for setting, parent in PREVIEW_DEFAULTS.items():
        child = PREVIEW_OVERRIDES[kind][setting]
        result[setting] = {'value': effective.get(child, effective.get(parent)),
                           'source': 'override' if child in effective_behaviors(behaviors) else 'inherit'}
    return result


def _preview_rule_keys():
    return {'frontend_implement_before_approval'} | set(PREVIEW_DEFAULTS.values()) | {
        key for keys in PREVIEW_OVERRIDES.values() for key in keys.values()}


def preview_summary_lines(behaviors):
    """Describe defaults once, then each enabled kind's live inherited choices."""
    effective = resolved_behaviors(behaviors)
    configured = 'frontend_implement_before_approval' in effective or any(key in effective for key in PREVIEW_DEFAULTS.values()) or any(
        key in effective for keys in PREVIEW_OVERRIDES.values() for key in keys.values())
    if not configured:
        return []
    lines = []
    for parent in PREVIEW_DEFAULTS.values():
        if parent == 'preview_launch':
            continue
        value = effective.get(parent)
        label = BEHAVIORS[parent]['choices'][value][0]
        lines.append('Local preview · Global — ' + BEHAVIORS[parent]['label'] + ': ' + label)
    for kind in PREVIEW_OVERRIDES:
        resolved = preview_preferences(behaviors, kind)
        if not resolved['enabled']:
            continue
        for setting, parent in PREVIEW_DEFAULTS.items():
            choice = resolved[setting]
            spec = BEHAVIORS[PREVIEW_OVERRIDES[kind][setting] if setting == 'launch' else parent]
            label = spec['choices'][choice['value']][0]
            field_label = spec['label']
            source = '' if setting == 'launch' else ('Inherit global' if choice['source'] == 'inherit' else 'Override') + ' · '
            lines.append(('CLI' if kind == 'cli' else 'Frontend') + ' — ' + field_label + ': ' + source + label)
        if kind == 'frontend' and 'frontend_implement_before_approval' in effective:
            spec = BEHAVIORS['frontend_implement_before_approval']
            lines.append('Frontend — ' + spec['label'] + ': ' +
                         spec['choices'][effective['frontend_implement_before_approval']][0])
    return lines


def _preview_instruction_lines(behaviors):
    """Emit only each enabled kind's resolved rule, never a competing parent rule."""
    lines = []
    for kind in PREVIEW_OVERRIDES:
        resolved = preview_preferences(behaviors, kind)
        if not resolved['enabled']:
            continue
        timing = resolved['timing']['value']
        implementation = resolved_behaviors(behaviors).get('frontend_implement_before_approval') if kind == 'frontend' else None
        scope = 'For frontend changes' if kind == 'frontend' else 'For command-line tool changes'
        if timing == 'when_ready':
            if implementation == 'no':
                prose = 'Prepare an initial lightweight local preview for approval before substantial implementation; preview and prototype work needed for approval is allowed.'
            else:
                prose = 'When the work is ready to try, prepare its supported local preview. Explain how to access it and report unavailable preview tools accurately.'
            lines.append(scope + ' — When to preview: ' + prose)
        elif timing == 'on_request':
            lines.append(scope + ' — When to preview: Prepare a local preview only when the user requests it, unless repository or task instructions require one.')
        if implementation:
            prose = BEHAVIORS['frontend_implement_before_approval']['choices'][implementation][1]
            if implementation == 'no' and timing == 'on_request':
                prose += ' Do not automatically launch a preview; wait for a preview request, then obtain approval before substantial implementation.'
            elif implementation == 'no' and timing is None:
                prose += ' Preview timing is not set; follow task and repository rules for when to prepare the approval preview.'
            lines.append(scope + ' — Implement before approval: ' + prose)
        approval = resolved['approval']['value']
        if approval:
            lines.append(scope + ' — Approval before PR: ' +
                         BEHAVIORS['preview_pr_approval']['choices'][approval][1])
        launch = resolved['launch']['value']
        if launch:
            launch_key = PREVIEW_OVERRIDES[kind]['launch']
            prose = BEHAVIORS[launch_key]['choices'][launch][1]
            if timing == 'on_request':
                prose += ' Request-only preview timing still applies: do not prepare, open or run a preview until the user requests it.'
            lines.append(scope + ' — ' + BEHAVIORS[launch_key]['label'] + ': ' + prose)
    return lines


def visible_behaviors(behaviors):
    """Active instructions and display choices; saved inactive values remain intact."""
    result = resolved_behaviors(behaviors)
    frontend = preview_enabled(result, 'frontend')
    cli = preview_enabled(result, 'cli')
    if any(key in result for key in ('preview_target', 'frontend_enabled', 'cli_enabled')):
        result['frontend_enabled'] = 'enabled' if frontend else 'disabled'
        result['cli_enabled'] = 'enabled' if cli else 'disabled'
    result.pop('preview_target', None)
    if not frontend:
        for key in ('frontend_implement_before_approval', 'frontend_preview', 'frontend_browser'):
            result.pop(key, None)
    if not cli:
        result.pop('cli_preview', None)
        result.pop('cli_launch', None)
        result.pop('cli_planning_preview', None)
        result.pop('cli_planning_approval', None)
    for kind, keys in PREVIEW_OVERRIDES.items():
        if not preview_enabled(result, kind):
            for key in keys.values():
                result.pop(key, None)
    if not frontend and not cli:
        for key in PREVIEW_DEFAULTS.values():
            result.pop(key, None)
    return result


def _behavior_instructions(behaviors, key):
    spec = BEHAVIORS[key]
    prose = spec['choices'][behaviors[key]][1]
    launch = preview_preferences(behaviors, 'cli')['launch']['value'] if key == 'cli_preview' else None
    if key == 'cli_preview' and launch in ('automatic', 'on_request'):
        if behaviors[key] == 'run':
            prose = ('For command-line tool previews, prepare the repository-supported development command '
                     'and show the user how to invoke it. Apply the selected command-launch preference '
                     'only once the CLI preview is prepared under its resolved timing.')
            if launch == 'on_request':
                prose += ' Wait for an explicit user request before launching it.'
        elif launch == 'on_request':
            prose += ' Preparing the development installation does not launch its preview command; wait for an explicit user request before launching it.'
    if key in ('local_preview', 'preview_approval'):
        frontend = preview_enabled(behaviors, 'frontend')
        cli = preview_enabled(behaviors, 'cli')
        scope = ('For frontend changes only: ' if frontend and not cli else
                 'For command-line tool changes only: ' if cli and not frontend else '')
        prose = scope + prose
    return spec['label'] + ': ' + prose


def update_behavior(policy, key, value):
    """Materialize effective choices only when the user edits a preference."""
    if key not in BEHAVIORS or (value is not None and not isinstance(value, str)) or (value and value not in BEHAVIORS[key]['choices']):
        raise ValueError('unknown workflow behavior choice')
    after = copy.deepcopy(policy)
    if not isinstance(after, StagePolicy):
        after = StagePolicy(after)
    after.behavior_explicit_keys = set(getattr(after, 'behavior_explicit_keys', ()))
    if value:
        after.behavior_explicit_keys.add(key)
    else:
        after.behavior_explicit_keys.discard(key)
    behaviors = effective_behaviors(after.get('behaviors', {}))
    if key in ('frontend_browser', 'cli_launch') and 'preview_launch' in behaviors:
        legacy = behaviors.pop('preview_launch')
        for child in ('frontend_browser', 'cli_launch'):
            behaviors.setdefault(child, legacy)
    if value:
        behaviors[key] = value
    else:
        behaviors.pop(key, None)
        if key == 'pr_open':
            behaviors.pop('delivery', None)
    if key == 'test_timing' and value:
        behaviors.pop('validation', None)
    behaviors = effective_behaviors(behaviors)
    if key != 'cli_implement_before_approval' and 'cli_implement_before_approval' in policy.get('behaviors', {}):
        behaviors['cli_implement_before_approval'] = policy['behaviors']['cli_implement_before_approval']
    if behaviors:
        after['behaviors'] = behaviors
    else:
        after.pop('behaviors', None)
    validate_policy(after)
    return after


def reset_behaviors(policy, keys, *, runners=False):
    """Remove only this page's overrides, including their legacy spellings."""
    keys = set(keys)
    if keys - set(BEHAVIORS):
        raise ValueError('unknown workflow reset field')
    original = policy.get('behaviors', {})
    behaviors = effective_behaviors(original)
    # Split an old combined switch before resetting one side; retain the other.
    if 'preview_target' in behaviors and keys & {'frontend_enabled', 'cli_enabled'}:
        for kind in ('frontend', 'cli'):
            behaviors.setdefault(kind + '_enabled', 'enabled' if preview_enabled(original, kind) else 'disabled')
        behaviors.pop('preview_target')
    # Inert legacy fields still belong to their page and must be reset with it.
    if 'cli_implement_before_approval' in original:
        behaviors['cli_implement_before_approval'] = original['cli_implement_before_approval']
    remove = set(keys)
    if 'pr_open' in keys:
        remove.add('delivery')
    if 'test_timing' in keys:
        remove.add('validation')
    if 'cli_enabled' in keys:
        remove.add('cli_implement_before_approval')
    if not remove.intersection(behaviors) and not (runners and 'runners' in policy):
        return copy.deepcopy(policy)
    after = copy.deepcopy(policy)
    for key in remove:
        behaviors.pop(key, None)
    if hasattr(after, 'behavior_explicit_keys'):
        after.behavior_explicit_keys.difference_update(remove)
    if behaviors:
        after['behaviors'] = behaviors
    else:
        after.pop('behaviors', None)
    if runners:
        after.pop('runners', None)
    validate_policy(after)
    return after


def reset_policy(policy, scope='workflow', tool='codex'):
    """Reset a policy scope without touching its document or repository sources."""
    default = tool_defaults(tool)['workflows']['standard']
    after = copy.deepcopy(policy)
    if scope == 'workflow':
        return copy.deepcopy(default)
    if scope in MODEL_STAGES:
        after[scope] = copy.deepcopy(default[scope])
    elif scope == 'model_stages':
        for key in ('stages_enabled', 'model_stages', 'separate_stages'):
            after.pop(key, None)
            if key in default:
                after[key] = copy.deepcopy(default[key])
    elif scope in ('runners', 'inference', 'mcp'):
        after.pop('opencode_inference' if scope == 'inference' and tool == 'opencode' else scope, None)
    elif scope == 'permissions':
        after = update_permission(after, tool, '')
    else:
        raise ValueError('unknown workflow reset scope')
    validate_policy(after)
    return after


PRECEDENCE = ('Explicit task instructions > repository rules > custom Markdown > behavior preferences > model-stage guidance. '
              'The selected repository workflow replaces the global default; exclusion suppresses all workflow instructions.')
DEFAULT = {
    'enabled': True,
    'planning': {'model': 'gpt-6.1-sol', 'effort': 'medium'},
    'implementation': {'model': 'gpt-6.1-sol', 'effort': 'medium'},
    'review': {'model': 'gpt-6-astra', 'effort': 'medium'},
}
RUNNER_DEFAULT = {'default_targets': [], 'timeout_seconds': 900,
                  'queue_timeout_seconds': 300, 'artifacts': [], 'targets': {}}
RUNNER_LABELS = {'ubuntu-24.04': ('linux', 'x64'), 'ubuntu-22.04': ('linux', 'x64'),
                 'macos-15': ('macos', 'arm64'), 'macos-15-intel': ('macos', 'x64'),
                 'macos-14': ('macos', 'arm64')}


def validate_runner_path(path):
    if (not isinstance(path, str) or not path or len(path) > 1024 or path.startswith('/') or
            '\\' in path or any(ord(c) < 32 or ord(c) == 127 for c in path) or
            any(part in ('', '.', '..', '.git') for part in path.split('/'))):
        raise ValueError('runner artifact paths must be relative paths without traversal')
    return path


@lru_cache(maxsize=1)
def _ec2_validator():
    return runpy.run_path(str(Path(__file__).with_name('t_runner_ec2.py')))['validate']


def validate_runners(value):
    if not isinstance(value, dict) or set(value) - {'placement'} != set(RUNNER_DEFAULT):
        raise ValueError('runners requires default_targets, timeout_seconds, queue_timeout_seconds, artifacts and targets')
    for field, maximum in (('timeout_seconds', 21600), ('queue_timeout_seconds', 3600)):
        if type(value[field]) is not int or not 1 <= value[field] <= maximum:
            raise ValueError(f'runner {field} must be an integer between 1 and {maximum}')
    targets = value['targets']
    if not isinstance(targets, dict) or len(targets) > 16:
        raise ValueError('runner targets must be an object with at most 16 entries')
    for name, target in targets.items():
        validate_name(name)
        if name == 'local':
            raise ValueError('local is reserved for the built-in snapshot runner')
        if not isinstance(target, dict):
            raise ValueError('runner target must be an object')
        provider = target.get('provider')
        required = {'provider', 'os', 'arch', 'capabilities'}
        required |= {'repository', 'label'} if provider == 'github' else {'host'} if provider == 'ssh' else set()
        if provider == 'ec2':
            required |= {'region', 'account', 'role', 'profile', 'pool', 'config', 'size', 'idle'}
        optional = {'weight', 'cache_scope', 'source_cache_scope'} if provider == 'ssh' else set()
        if provider == 'ec2' and target.get('os') == 'macos':
            optional = {'queue_timeout_seconds'}
        if provider not in ('github', 'ssh', 'ec2') or set(target) - optional != required:
            raise ValueError('runner target requires a supported provider and its connection fields')
        if target['os'] not in ('linux', 'macos') or target['arch'] not in ('x64', 'arm64'):
            raise ValueError('runner OS/architecture must be linux or macos and x64 or arm64; Windows is not yet supported')
        if provider == 'ec2':
            _ec2_validator()(target)
        elif provider == 'github':
            repository = target['repository']
            if not isinstance(repository, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*', repository):
                raise ValueError('GitHub runner repository must be OWNER/REPO')
            if not isinstance(target['label'], str) or RUNNER_LABELS.get(target['label']) != (target['os'], target['arch']):
                raise ValueError('GitHub runner label must match a supported OS/architecture')
        elif not isinstance(target['host'], str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.@-]{0,252}', target['host']):
            raise ValueError('SSH runner host must be a host alias or user@host without options')
        weight = target.get('weight', 'auto')
        if weight != 'auto' and (type(weight) is not int or not 1 <= weight <= 4):
            raise ValueError('SSH runner weight must be auto or an integer from 1 to 4')
        for key in ('cache_scope', 'source_cache_scope'):
            if key in target:
                if validate_name(target[key]).lower() == 'off':
                    raise ValueError(f'omit {key} to disable reuse; off is reserved')
        capabilities = target['capabilities']
        if not isinstance(capabilities, list) or len(capabilities) > 32:
            raise ValueError('runner capabilities must be a list with at most 32 entries')
        for capability in capabilities:
            validate_name(capability)
        if len(set(capabilities)) != len(capabilities):
            raise ValueError('runner capabilities must be unique')
    names = value['default_targets']
    if not isinstance(names, list) or any(not isinstance(name, str) or name not in targets for name in names) or len(set(names)) != len(names):
        raise ValueError('runner default_targets must name unique configured targets')
    if any(targets[name]['provider'] == 'ec2' for name in names):
        raise ValueError('Managed EC2 requires an explicit target or repository placement, not a fan-out default.')
    if 'placement' in value:
        order = value['placement']
        if (not isinstance(order, list) or len(order) not in (3, 4)
                or any(not isinstance(n, str) or n not in targets for n in order)
                or names != order[:1] or len(set(order)) != len(order)
                or any(targets[n]['provider'] != 'ec2' for n in order[2:])
                or len({targets[n]['os'] for n in order[2:]}) != len(order) - 2
                or any(targets[n]['provider'] != 'ssh' or targets[n]['os'] != 'macos' for n in order[:2])
                or targets[order[0]]['host'] == targets[order[1]]['host']):
            raise ValueError('placement requires two distinct Mac SSH targets, then one EC2 pool per OS, with the first Mac as default')
    paths = value['artifacts']
    if not isinstance(paths, list) or len(paths) > 32:
        raise ValueError('runner artifacts must be a list with at most 32 paths')
    for path in paths:
        validate_runner_path(path)
    if len(set(paths)) != len(paths):
        raise ValueError('runner artifact paths must be unique')
    return value


@lru_cache(maxsize=1)
def opencode_inference():
    return runpy.run_path(str(Path(__file__).with_name("t_opencode_workflow.py")))


def inference():
    import runpy
    return runpy.run_path(str(Path(__file__).with_name("t_local_inference.py")))


def mcp():
    return runpy.run_path(str(Path(__file__).with_name('t_mcp_policy.py')))


def config_path():
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config').expanduser() / 't/workflow.json'


def global_state_path():
    return config_path().with_name('workflow-state.json')


def runner_routes_path():
    return config_path().with_name('runner-routes.json')


def runner_routes(document):
    """Device-local runner overrides for the selected tool, independent of workflow assignment."""
    return document.get('runner_routes', {}).get(getattr(document, 'tool', 'codex'), {})


def _validate_routes(routes):
    if not isinstance(routes, dict) or set(routes) - set(TOOLS):
        raise ValueError('runner routes require supported tools')
    for entries in routes.values():
        if not isinstance(entries, dict):
            raise ValueError('runner routes require repository settings')
        for repo, settings in entries.items():
            if (not isinstance(repo, str) or not os.path.isabs(repo) or os.path.normpath(repo) != repo
                    or any(ord(c) < 32 or ord(c) == 127 for c in repo)):
                raise ValueError('runner routes require absolute repository paths')
            validate_runners(settings)
    return routes


def global_enabled(document):
    """Read the installation-wide gate carried by a loaded workflow snapshot."""
    return getattr(document, 'global_enabled', True)


def read_global_enabled(state):
    value = decode(state[0]) if state else {'enabled': True}
    if not isinstance(value, dict) or set(value) != {'enabled'} or type(value['enabled']) is not bool:
        raise ValueError('global workflow state requires enabled: true or false')
    return value['enabled']


def save_global_enabled(enabled):
    """Save one global gate while retaining every policy and scoped exclusion."""
    if type(enabled) is not bool:
        raise ValueError('global workflow enabled must be true or false')
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path.with_suffix('.lock'), os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'r+') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        state = global_state_path()
        before = snapshot(state)
        if read_global_enabled(before) == enabled:
            return enabled
        publish([(state, before, encode({'enabled': enabled}))])
    refresh_sessions()
    return enabled


def issue_policy():
    return Path(__file__).with_name('t_issue_policy.txt').read_text(encoding='utf-8').strip()


def _seed_instructions(document, texts):
    policies = [*document['workflows'].values(),
                *(entry['inline'] for entry in document['repositories'].values() if 'inline' in entry)]
    for catalogue in document.get('tools', {}).values():
        policies.extend(policy for policy in catalogue.get('workflows', {}).values() if policy is not None)
        policies.extend(entry['inline'] for entry in catalogue.get('repositories', {}).values()
                        if entry is not None and 'inline' in entry)
    for policy in policies:
        for text in texts:
            existing = policy.get('instructions', '')
            if text and text not in existing:
                policy['instructions'] = existing + ('\n\n' if existing else '') + text
    return document


def defaults():
    policy = dict(copy.deepcopy(DEFAULT), model_stages=['review'],
                  stage_plan={'workflow': ['planning', 'review']},
                  session_defaults={'codex': {'model': 'gpt-6.1-sol', 'effort': 'medium'}})
    return _seed_instructions({'version': 3, 'default': 'standard',
                              'workflows': {'standard': policy}, 'repositories': {}}, [issue_policy()])


def tool_defaults(tool):
    if tool not in TOOLS:
        raise ValueError('workflow tool must be codex, claude, cursor, opencode, aider or ori')
    document = defaults()
    if tool != 'codex':
        policy = document['workflows']['standard']
        policy.pop('session_defaults', None)
        policy.pop('model_stages', None)
        policy['stages_enabled'] = False
        for stage in MODEL_STAGES:
            policy[stage] = {'model': '', 'effort': 'auto'}
    result = WorkflowDocument(document)
    result.tool = tool
    return result


def _preserve_document_attributes(original, result):
    if any(hasattr(original, key) for key in ('legacy_snapshots', 'tool', 'global_enabled', 'routes_before')):
        result = WorkflowDocument(result)
    if hasattr(original, 'routes_before'):
        result.routes_before = original.routes_before
    if hasattr(original, 'legacy_snapshots'):
        result.legacy_snapshots = copy.deepcopy(original.legacy_snapshots)
    if hasattr(original, 'tool'):
        result.tool = original.tool
    if hasattr(original, 'global_enabled'):
        result.global_enabled = original.global_enabled
    return result


def _shared_policy(policy, tool):
    """Project common preferences without exporting another tool's models."""
    validate_policy(policy)
    result = copy.deepcopy(policy)
    result.pop('inference', None)
    result.pop('opencode_inference', None)
    result.pop('mcp', None)
    if tool in ('opencode', 'aider', 'ori'):
        result['stages_enabled'] = False
    for stage in MODEL_STAGES:
        result[stage] = {'model': '', 'effort': 'auto'}
    for field in ('session_defaults', 'permissions'):
        values = result.get(field, {})
        if tool in values:
            result[field] = {tool: copy.deepcopy(values[tool])}
        else:
            result.pop(field, None)
    return result


def _apply_policy_override(policy, override):
    if not isinstance(override, dict):
        raise ValueError('tool workflow override must contain an object')
    result = copy.deepcopy(policy)
    for key, value in override.items():
        if value is None:
            result.pop(key, None)
        elif isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _apply_policy_override(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _policy_override(before, after):
    result = {}
    for key in before.keys() | after.keys():
        if before.get(key) == after.get(key):
            continue
        if isinstance(before.get(key), dict) and isinstance(after.get(key), dict):
            result[key] = _policy_override(before[key], after[key])
        else:
            result[key] = copy.deepcopy(after.get(key))
    return result


def _shared_tool_document(document, tool):
    if not isinstance(document['workflows'], dict) or not isinstance(document['repositories'], dict):
        raise ValueError('shared workflow catalogues require workflow and repository objects')
    result = {'version': 3, 'default': document['default'],
              'workflows': {name: _shared_policy(policy, tool)
                            for name, policy in document['workflows'].items()},
              'repositories': copy.deepcopy(document['repositories'])}
    for entry in result['repositories'].values():
        if not isinstance(entry, dict):
            raise ValueError('repository workflow requires an object')
        if 'inline' in entry:
            entry['inline'] = _shared_policy(entry['inline'], tool)
    overrides = document.get('tools', {}).get(tool, {})
    if 'default' in overrides:
        result['default'] = overrides['default']
    for field in ('workflows', 'repositories'):
        for key, value in overrides.get(field, {}).items():
            if value is None:
                result[field].pop(key, None)
            elif field == 'workflows' and key in result[field]:
                result[field][key] = _apply_policy_override(result[field][key], value)
            else:
                result[field][key] = copy.deepcopy(value)
    for name, override in overrides.get('workflow_overrides', {}).items():
        if name not in result['workflows'] or not isinstance(override, dict):
            raise ValueError('tool workflow override must name an existing workflow and contain an object')
        result['workflows'][name] = _apply_policy_override(result['workflows'][name], override)
    return result


def share_catalogue(document):
    """Stage one live catalogue, retaining previously saved tool exceptions."""
    after = validate(document)
    if after.get('shared_catalogue'):
        return after
    for tool, catalogue in after.get('tools', {}).items():
        for name, policy in catalogue['workflows'].items():
            if name not in after['workflows']:
                # Legacy tool-only names become visible everywhere; native model
                # settings remain in that tool's explicit saved exception.
                after['workflows'][name] = _shared_policy(policy, 'codex')
    after['shared_catalogue'] = True
    return validate(after)


def tool_document(document, tool='codex'):
    """Return one complete tool catalogue without materializing absent scopes."""
    if tool not in TOOLS:
        raise ValueError('workflow tool must be codex, claude, cursor, opencode, aider or ori')
    validated = validate(document)
    if getattr(document, 'tool', None) == tool or tool == 'codex':
        result = {key: copy.deepcopy(validated[key]) for key in ('version', 'default', 'workflows', 'repositories')}
    elif validated.get('shared_catalogue'):
        result = _shared_tool_document(validated, tool)
    elif tool in validated.get('tools', {}):
        result = {'version': 3, **copy.deepcopy(validated['tools'][tool])}
    else:
        result = tool_defaults(tool)
    routes = validated.get('runner_routes', {}).get(tool)
    if routes:
        result['runner_routes'] = {tool: routes}
    result = _preserve_document_attributes(document, result)
    if not isinstance(result, WorkflowDocument):
        result = WorkflowDocument(result)
    if hasattr(document, 'legacy_snapshots'):
        result.legacy_snapshots = copy.deepcopy(document.legacy_snapshots)
    result.tool = tool
    return result


def with_tool_document(document, tool, scoped):
    """Replace only the edited catalogue; inspection and no-ops retain raw data."""
    current = tool_document(document, tool)
    selected = validate(scoped, tool=tool)
    if 'tools' in selected:
        raise ValueError('a scoped tool catalogue cannot contain nested tools')
    if current == selected:
        return _preserve_document_attributes(document, copy.deepcopy(document))
    after = validate(document)
    if current.pop('runner_routes', {}) != selected.get('runner_routes', {}):
        routes = after.setdefault('runner_routes', {})
        if tool in selected.get('runner_routes', {}):
            routes[tool] = selected['runner_routes'][tool]
        else:
            routes.pop(tool, None)
        if not routes:
            after.pop('runner_routes')
    selected.pop('runner_routes', None)
    if current == selected:
        return after
    catalogue = {key: copy.deepcopy(selected[key]) for key in ('default', 'workflows', 'repositories')}
    if tool == 'codex':
        after.update(catalogue)
    elif after.get('shared_catalogue'):
        # Record only edits to this view, so inherited workflows and assignments
        # keep tracking future shared changes. Existing exceptions stay intact.
        overrides = after.setdefault('tools', {}).setdefault(tool, {})
        if current['default'] != selected['default']:
            overrides['default'] = selected['default']
        baseline_document = copy.deepcopy(after)
        baseline_document['tools'][tool].pop('workflow_overrides', None)
        baseline = _shared_tool_document(baseline_document, tool)
        for key in current['workflows'].keys() | selected['workflows'].keys():
            if current['workflows'].get(key) == selected['workflows'].get(key):
                continue
            if key not in selected['workflows'] or key not in current['workflows']:
                if key not in current['workflows'] and key not in after['workflows']:
                    after['workflows'][key] = _shared_policy(selected['workflows'][key], 'codex')
                overrides.setdefault('workflows', {})[key] = copy.deepcopy(selected['workflows'].get(key))
                overrides.get('workflow_overrides', {}).pop(key, None)
            else:
                patch = _policy_override(baseline['workflows'][key], selected['workflows'][key])
                if patch:
                    overrides.setdefault('workflow_overrides', {})[key] = patch
                else:
                    overrides.get('workflow_overrides', {}).pop(key, None)
        for key in current['repositories'].keys() | selected['repositories'].keys():
            if current['repositories'].get(key) != selected['repositories'].get(key):
                overrides.setdefault('repositories', {})[key] = copy.deepcopy(selected['repositories'].get(key))
    else:
        after.setdefault('tools', {})[tool] = catalogue
    return _preserve_document_attributes(document, validate(after))


def _legacy_claude_catalogue(document):
    """Keep formerly shared preferences while retiring Codex-only stage models."""
    catalogue = {key: copy.deepcopy(document[key]) for key in ('default', 'workflows', 'repositories')}
    policies = [*catalogue['workflows'].values(),
                *(entry['inline'] for entry in catalogue['repositories'].values() if 'inline' in entry)]
    for policy in policies:
        policy.pop('inference', None)
        policy.pop('mcp', None)
        policy['stages_enabled'] = False
        for stage in MODEL_STAGES:
            policy[stage] = {'model': '', 'effort': 'auto'}
        for field in ('session_defaults', 'permissions'):
            values = policy.get(field, {})
            if 'claude' in values:
                policy[field] = {'claude': copy.deepcopy(values['claude'])}
            else:
                policy.pop(field, None)
    return catalogue


def _ensure_claude_catalogue(document, previous=None):
    if document.get('shared_catalogue') or 'claude' in document.get('tools', {}):
        return document
    after = copy.deepcopy(document)
    if previous is not None:
        catalogue = previous.get('tools', {}).get('claude') or _legacy_claude_catalogue(previous)
    else:
        catalogue = {key: copy.deepcopy(tool_defaults('claude')[key]) for key in ('default', 'workflows', 'repositories')}
    after.setdefault('tools', {})['claude'] = copy.deepcopy(catalogue)
    return _preserve_document_attributes(document, after)


def validate_policy(value):
    if not isinstance(value, dict) or set(value) - {'instructions', 'stages_enabled', 'separate_stages', 'model_stages', 'behaviors', 'runners', 'session_defaults', 'permissions', 'inference', 'opencode_inference', 'mcp', 'stage_plan', 'stage_inherit', 'implementation_worker', 'cli_preview_command', 'stage_backgrounds', 'short_name'} != set(DEFAULT):
        raise ValueError('workflow requires enabled, planning, implementation and review')
    if 'short_name' in value:
        validate_short_name(value['short_name'])
    if 'implementation_worker' in value and type(value['implementation_worker']) is not bool:
        raise ValueError('implementation_worker must be true or false')
    if 'stage_inherit' in value and type(value['stage_inherit']) is not bool:
        raise ValueError('stage_inherit must be true or false')
    _validate_stage_plan(value.get('stage_plan', {}))
    _validate_stage_backgrounds(value.get('stage_backgrounds', {}))
    command = value.get('cli_preview_command', '')
    if not isinstance(command, str) or len(command) > 4096 or any(ord(char) < 32 for char in command):
        raise ValueError('CLI preview command must be a single line of at most 4096 characters')
    instructions = value.get('instructions', '')
    if not isinstance(instructions, str) or any(marker in instructions for marker in (BEGIN, END, ISSUE_BEGIN, ISSUE_END)):
        raise ValueError('workflow instructions must be Markdown text without managed workflow markers')
    if type(value['enabled']) is not bool:
        raise ValueError('workflow enabled must be true or false')
    if 'opencode_inference' in value:
        opencode_inference()['validate'](value['opencode_inference'])
    if 'inference' in value:
        inference()['policy'](value['inference'])
    if 'mcp' in value:
        mcp()['validate'](value['mcp'])
    if 'runners' in value:
        validate_runners(value['runners'])
    permissions = value.get('permissions', {})
    if (not isinstance(permissions, dict) or set(permissions) - set(PERMISSIONS) or
            any(not isinstance(preset, str) or preset not in PERMISSIONS[agent]
                for agent, preset in permissions.items())):
        raise ValueError('workflow permissions must contain supported Codex or Claude presets')
    if 'stages_enabled' in value and type(value['stages_enabled']) is not bool:
        raise ValueError('workflow stages_enabled must be true or false')
    if 'separate_stages' in value:
        _validate_stage_selection(value['separate_stages'])
        if not value['separate_stages']:
            raise ValueError('workflow separate_stages must contain planning and/or review; use stages_enabled false for none')
    if 'model_stages' in value:
        _validate_model_stages(value['model_stages'])
        if not value['model_stages']:
            raise ValueError('workflow model_stages must be nonempty; use stages_enabled false for none')
    session_defaults = value.get('session_defaults', {})
    if not isinstance(session_defaults, dict) or set(session_defaults) - set(TOOLS):
        raise ValueError('unknown tool in session_defaults')
    for tool, settings in session_defaults.items():
        if not isinstance(settings, dict) or set(settings) - {'model', 'effort', 'speed'}:
            raise ValueError('session_defaults requires model and/or effort')
        model, effort = settings.get('model', ''), settings.get('effort', '')
        if settings.get('speed', 'inherit') not in SPEEDS:
            raise ValueError('invalid session speed')
        if not isinstance(model, str) or (model and not MODEL_ID.fullmatch(model)):
            raise ValueError('session default model must be a model ID without spaces')
        if not isinstance(effort, str) or (effort and effort not in EFFORTS):
            raise ValueError('session default effort must be an explicit reasoning level')
        if tool in ('opencode', 'aider', 'ori') and settings:
            raise ValueError('Choose the model and reasoning settings inside OpenCode, Aider or Ori')
        if tool == 'cursor' and effort:
            raise ValueError('Cursor reasoning belongs in the model ID, not a separate effort setting')
    behaviors = value.get('behaviors', {})
    if not isinstance(behaviors, dict) or set(behaviors) - set(BEHAVIORS):
        raise ValueError('workflow behaviors must be an object containing only: ' + ', '.join(BEHAVIORS))
    for key, setting in behaviors.items():
        if not isinstance(setting, str) or setting not in BEHAVIORS[key]['choices']:
            raise ValueError(f'{key} behavior must be one of: ' + ', '.join(BEHAVIORS[key]['choices']))
    for stage in ('planning', 'implementation', 'review'):
        setting = value[stage]
        if not isinstance(setting, dict) or set(setting) - {'speed'} != {'model', 'effort'}:
            raise ValueError(f'{stage} requires model and effort')
        if setting.get('speed', 'inherit') not in SPEEDS:
            raise ValueError('invalid stage speed')
        model = setting['model']
        if not isinstance(model, str) or (model and not MODEL_ID.fullmatch(model)):
            raise ValueError(f'{stage} model must be a model ID without spaces or control characters, or empty to inherit')
        allowed = EFFORTS + ('auto',)
        legacy_auto = stage in ('implementation', 'review') and setting['effort'] == 'one-level-lower'
        if setting['effort'] not in allowed and not legacy_auto:
            raise ValueError(f'{stage} effort must be one of: {", ".join(allowed)}')
    return value


def validate_name(name):
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', name):
        raise ValueError('workflow name must be 1–64 letters, digits, underscores or hyphens, starting with a letter or digit')
    return name


def validate(value, *, migrate=True, tool=None):
    """Validate and migrate in memory; read-only commands never rewrite preferences."""
    if not isinstance(value, dict) or type(value.get('version')) is not int:
        raise ValueError('workflow document requires version, default, workflows and repositories')
    scope = tool or getattr(value, 'tool', 'codex')
    legacy = value['version'] == 1
    expected = {'version', 'global', 'repositories'} if legacy else {'version', 'default', 'workflows', 'repositories'}
    if set(value) - ({'tools', 'shared_catalogue', 'runner_routes'} if value['version'] == 3 else set()) != expected:
        raise ValueError('workflow document requires version, default, workflows and repositories (or legacy global)')
    if 'runner_routes' in value:
        _validate_routes(value['runner_routes'])
    if value['version'] not in (1, 2, 3):
        raise ValueError('unsupported workflow version; expected 1, 2 or 3')
    if 'shared_catalogue' in value and value['shared_catalogue'] is not True:
        raise ValueError('shared_catalogue must be true when present')
    if 'tools' in value:
        if not isinstance(value['tools'], dict) or set(value['tools']) - set(TOOLS[1:]):
            raise ValueError('workflow tools must contain supported non-Codex catalogues')
        for tool, catalogue in value['tools'].items():
            shared = value.get('shared_catalogue')
            if (not isinstance(catalogue, dict) or
                    (set(catalogue) - {'default', 'workflows', 'repositories', 'workflow_overrides'} if shared else
                     set(catalogue) != {'default', 'workflows', 'repositories'})):
                raise ValueError('tool catalogue requires default, workflows and repositories')
            for field in ('workflows', 'repositories', 'workflow_overrides'):
                if field in catalogue and not isinstance(catalogue[field], dict):
                    raise ValueError('tool catalogue workflows and repositories must be objects')
            if shared:
                checked = validate(_shared_tool_document(value, tool), migrate=False, tool=tool)
            else:
                checked = validate({'version': 3, **catalogue}, migrate=False, tool=tool)
            policies = [*(policy for policy in checked['workflows'].values() if policy is not None),
                        *(entry['inline'] for entry in checked['repositories'].values()
                          if entry is not None and 'inline' in entry)]
            if tool in ('opencode', 'aider', 'ori') and any(policy.get('stages_enabled') for policy in policies):
                raise ValueError('Use native model selection for OpenCode, Aider and Ori workflows')
            if any('inference' in policy for policy in policies):
                raise ValueError('local inference workflows currently support Codex only')
            if any(policy.get('mcp') for policy in policies):
                raise ValueError('workflow MCP controls currently support Codex only')
    if not isinstance(value['repositories'], dict):
        raise ValueError('workflow repositories must be an object')
    if legacy:
        validate_policy(value['global'])
    else:
        if not isinstance(value['workflows'], dict) or not value['workflows']:
            raise ValueError('workflow workflows must be a nonempty object')
        for name, policy in value['workflows'].items():
            validate_name(name)
            validate_policy(policy)
        validate_name(value['default'])
        if value['default'] not in value['workflows']:
            raise ValueError('default workflow must name an existing workflow')
    for policy in ([value['global']] if legacy else value['workflows'].values()):
        if 'placement' in policy.get('runners', {}):
            raise ValueError('Cloud overflow requires an explicit repository scope (--repo ALIAS).')
    for path, entry in value['repositories'].items():
        if not isinstance(path, str) or not os.path.isabs(path) or os.path.realpath(path) != path or any(ord(c) < 32 or ord(c) == 127 for c in path):
            raise ValueError('repository workflow keys must be canonical absolute checkout paths')
        if legacy:
            validate_policy(entry)
            continue
        if not isinstance(entry, dict) or not entry or set(entry) - {'workflow', 'inline', 'excluded', 'design_system'} or ('workflow' in entry and 'inline' in entry):
            raise ValueError('repository workflow requires one workflow or inline source, and optional excluded: true')
        if 'excluded' in entry and entry['excluded'] is not True:
            raise ValueError('repository excluded must be true')
        if 'workflow' in entry:
            validate_name(entry['workflow'])
            if entry['workflow'] not in value['workflows']:
                raise ValueError('repository workflow must name an existing workflow')
        if 'inline' in entry:
            validate_policy(entry['inline'])
        if 'design_system' in entry:
            design_system()['validate_source'](entry['design_system'])
    if scope != 'opencode':
        policies = ([value['global'], *value['repositories'].values()] if legacy else
                    [*value['workflows'].values(), *(e['inline'] for e in value['repositories'].values() if 'inline' in e)])
        if any('opencode_inference' in policy for policy in policies):
            raise ValueError('Managed OpenCode models require an OpenCode workflow')
    if legacy:
        result = {'version': 3, 'default': 'standard', 'workflows': {'standard': copy.deepcopy(value['global'])},
                  'repositories': {path: {'inline': copy.deepcopy(policy)} for path, policy in value['repositories'].items()}}
    else:
        result = copy.deepcopy(value)
        result['version'] = 3
    if migrate and value['version'] < 3:
        result = _seed_instructions(result, [issue_policy()])
    return _preserve_document_attributes(value, result)


def decode(text):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'duplicate workflow key: {key}')
            result[key] = value
        return result
    return json.loads(text, object_pairs_hook=unique)


def encode(value):
    return json.dumps(value, indent=2, ensure_ascii=False) + '\n'


def snapshot(path):
    """Read a regular file without following a final symlink; retain its identity."""
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f'{path}: refusing a symlink or nonregular file')
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, encoding='utf-8', newline='') as stream:
        opened = os.fstat(stream.fileno())
        text = stream.read()
    identity = lambda entry: (entry.st_dev, entry.st_ino, entry.st_mode, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns)
    if identity(info) != identity(opened) or identity(path.lstat()) != identity(info):
        raise ValueError(f'{path}: changed while reading; retry')
    return (text, identity(info))


class WorkflowDocument(dict):
    """JSON data with nonserialized legacy-file snapshots for safe first edits."""


def load():
    before = snapshot(config_path())
    document = WorkflowDocument(validate(decode(before[0])) if before else defaults())
    if 'runner_routes' in document:
        raise ValueError('device-local runner routes belong in runner-routes.json, not workflow.json')
    document.routes_before = snapshot(runner_routes_path())
    if document.routes_before:
        routes = _validate_routes(decode(document.routes_before[0]))
        if routes:
            document['runner_routes'] = routes
    document.global_enabled = read_global_enabled(snapshot(global_state_path()))
    if before:
        document = _ensure_claude_catalogue(document, document)
    document.legacy_snapshots = {}
    # Import customized legacy policy text before the installer removes its old
    # managed block. This read-only migration is persisted only by an explicit save.
    texts = []
    for path in native_paths():
        native = snapshot(path)
        if native:
            body = legacy_issue_body(native[0])
            if ISSUE_BEGIN in native[0]:
                document.legacy_snapshots[path] = native
            if body and body != issue_policy() and body not in texts:
                texts.append(body)
    if texts and not before:
        # Preserve shared legacy prose in both native tools on the first save.
        # Creating Claude's independent defaults after seeding would lose it.
        document = _ensure_claude_catalogue(document)
    return _seed_instructions(document, texts), before


def source(document, repository=None):
    entry = document['repositories'].get(repository, {})
    return 'repository override' if 'inline' in entry else entry.get('workflow', document['default'])


def design_system():
    return runpy.run_path(str(Path(__file__).with_name('t_design_system.py')))


def select_design_system(document, repository, path=None, *, mode=None):
    after = validate(document)
    entry = after['repositories'].setdefault(repository, {})
    if mode == 'off':
        entry['design_system'] = {'mode': 'off'}
    elif mode is not None:
        raise ValueError('unsupported design system mode')
    elif path is None:
        entry.pop('design_system', None)
        if not entry:
            after['repositories'].pop(repository)
    else:
        entry['design_system'] = design_system()['validate_source']({'path': path})
    return validate(after)


class StagePolicy(dict):
    """Resolved editor values retain explicit reset intent across copies."""


def _resolved_stage_policy(document, policy, name=None):
    after = StagePolicy(copy.deepcopy(policy))
    if policy.get('stage_inherit') and name != document['default']:
        default = document['workflows'][document['default']]
        inherited = {section: stage_plan(default, section) for section in STAGE_SECTIONS}
        inherited.update(copy.deepcopy(policy.get('stage_plan', {})))
        after['stage_plan'] = inherited
        backgrounds = _apply_policy_override(default.get('stage_backgrounds', {}), policy.get('stage_backgrounds', {}))
        if backgrounds:
            after['stage_backgrounds'] = backgrounds
        behaviors = {**default.get('behaviors', {}), **policy.get('behaviors', {})}
        if behaviors:
            after['behaviors'] = behaviors
        for key in ('runners', 'instructions', 'cli_preview_command'):
            if key not in after and key in default:
                after[key] = copy.deepcopy(default[key])
    return after


def resolved(document, repository=None):
    entry = document['repositories'].get(repository, {})
    name = entry.get('workflow', document['default'])
    return _resolved_stage_policy(document, entry.get('inline', document['workflows'][name]),
                                  None if 'inline' in entry else name)


def effective(document, repository=None):
    policy = resolved(document, repository)
    if repository in runner_routes(document):
        policy['runners'] = copy.deepcopy(runner_routes(document)[repository])
    if not global_enabled(document) or document['repositories'].get(repository, {}).get('excluded'):
        policy['enabled'] = False
    return policy


def main_session_settings(policy, agent='codex'):
    """Launch values for a policy already resolved within the selected tool."""
    if agent not in TOOLS or agent in ('opencode', 'aider', 'ori') or not policy or not policy['enabled']:
        return {}
    if agent == 'codex' and policy.get('inference', {}).get('mode') == 'local-only':
        return {}  # The dedicated local launcher owns provider and model; never hot-switch cloud sessions.
    settings = {key: value for key, value in policy.get('session_defaults', {}).get(agent, {}).items() if value}
    if 'implementation' in model_stages(policy) and policy.get('implementation_worker') is not True:
        implementation = policy['implementation']
        if implementation['model']:
            settings['model'] = implementation['model']
        settings['effort'] = 'medium' if effective_effort(implementation['effort']) == 'auto' else implementation['effort']
        if not implementation_worker(policy) and implementation.get('speed', 'inherit') != 'inherit':
            settings['speed'] = implementation['speed']
    if agent == 'cursor':
        settings.pop('effort', None)
    return settings


def inference_args(policy, agent):
    if agent != 'codex' or not policy or not policy['enabled'] or not policy.get('inference'):
        return []
    local = inference()
    if not local['trusted_connection']():
        return []
    return local['approval_args'](policy['inference'])


def permission_args(policy, agent):
    """Scoped native launch flags, independent of model-stage preferences."""
    if not policy or not policy['enabled']:
        return []
    validate_policy(policy)
    if not isinstance(agent, str) or agent not in PERMISSIONS:
        return []
    preset = policy.get('permissions', {}).get(agent)
    return list(PERMISSIONS[agent][preset]['args']) if preset else []


def update_permission(policy, agent, value):
    """Change one tool's preset without materializing unset defaults."""
    if not isinstance(agent, str) or agent not in PERMISSIONS or (value is not None and
            (not isinstance(value, str) or value and value not in PERMISSIONS[agent])):
        raise ValueError('unknown workflow permission preset')
    after = copy.deepcopy(policy)
    permissions = after.get('permissions', {})
    if value:
        permissions[agent] = value
        after['permissions'] = permissions
    elif agent in permissions:
        permissions.pop(agent)
        if not permissions:
            after.pop('permissions', None)
    validate_policy(after)
    return after


def _validate_stage_selection(selected):
    if (not isinstance(selected, list) or
            any(not isinstance(stage, str) or stage not in SEPARATE_STAGES for stage in selected) or
            len(set(selected)) != len(selected)):
        raise ValueError('workflow separate_stages must be a list of unique planning and/or review stages')


def _validate_stage_backgrounds(backgrounds):
    if not isinstance(backgrounds, dict):
        raise ValueError('workflow stage backgrounds must be grouped by section')
    for section, stages in backgrounds.items():
        validate_name(section)
        if not isinstance(stages, dict):
            raise ValueError('workflow section backgrounds must be grouped by stage ID')
        for stage, palettes in stages.items():
            validate_name(stage)
            if (not isinstance(palettes, dict) or set(palettes) - set(BACKGROUND_PALETTES) or
                    any(not isinstance(color, str) or
                        (color != 'default' and not BACKGROUND_HEX.fullmatch(color))
                        for color in palettes.values())):
                raise ValueError('workflow backgrounds require Standard or Priority and #RRGGBB or default')


def with_lead_phases(entries):
    """Insert Build and Deliver among the enabled stages in execution order."""
    ordered = [entry for entry in entries if entry not in ('implementation', 'delivery')]
    build_at = next((index for index, entry in enumerate(ordered)
                     if entry == 'review' or isinstance(entry, dict) and entry.get('when') in
                     ('After implementation', 'Before review', 'After review')), len(ordered))
    ordered.insert(build_at, 'implementation')
    return [*ordered, 'delivery']


def stage_background_default(section, stage, palette):
    builtin = ((section == 'session' and stage in ('idle', 'waiting')) or
               (section == 'workflow' and stage in MODEL_STAGES))
    kind = stage if builtin else 'custom'
    return BACKGROUND_DEFAULTS[kind][BACKGROUND_PALETTES.index(palette)]


def stage_background(policy, section, stage, palette):
    colors = policy.get('stage_backgrounds', {}).get(section, {}).get(stage, {})
    return colors.get(palette, stage_background_default(section, stage, palette)).lower()


def update_stage_background(policy, section, stage, palette, color):
    """Store only explicit overrides. None restores the recommended color."""
    _validate_stage_backgrounds({section: {stage: {palette: color if color is not None else 'default'}}})
    after = copy.deepcopy(policy)
    backgrounds = after.setdefault('stage_backgrounds', {})
    stages = backgrounds.setdefault(section, {})
    colors = stages.setdefault(stage, {})
    if color is None:
        colors.pop(palette, None)
    else:
        colors[palette] = color.lower()
    if not colors:
        stages.pop(stage)
    if not stages:
        backgrounds.pop(section)
    if not backgrounds:
        after.pop('stage_backgrounds')
    return after


def _validate_model_stages(selected):
    if (not isinstance(selected, list) or
            any(not isinstance(stage, str) or stage not in MODEL_STAGES for stage in selected) or
            len(set(selected)) != len(selected)):
        raise ValueError('workflow model_stages must be a list of unique planning, implementation and/or review stages')


def _retained_model_stages(policy):
    selected = policy.get('model_stages')
    if selected is None:
        selected = [*policy.get('separate_stages', SEPARATE_STAGES), 'implementation']
    return [stage for stage in MODEL_STAGES if stage in selected]


def model_stages(policy):
    """Read active selections, preserving legacy main-work model semantics."""
    if policy.get('inference', {}).get('mode') == 'local-only':
        return []
    return _retained_model_stages(policy) if policy.get('stages_enabled', True) else []


def validate_short_name(value):
    if (not isinstance(value, str) or len(value) > 120 or
            any(marker in value for marker in (BEGIN, END, ISSUE_BEGIN, ISSUE_END)) or
            any(not char.isprintable() for char in value)):
        raise ValueError('short name must be a single line of at most 120 characters')


def workflow_short_name(policy, display_name):
    """Resolve an optional status label without changing workflow identity."""
    return policy.get('short_name', '').strip() or display_name


def stage_short_name(entry):
    """Resolve a custom label or the existing built-in display name."""
    if isinstance(entry, str):
        return {'planning': 'Plan', 'review': 'Review'}.get(entry, entry.title())
    return entry.get('short_name', '').strip() or entry['name']


def _validate_stage_plan(plan):
    if not isinstance(plan, dict) or set(plan) - set(STAGE_SECTIONS):
        raise ValueError('stage_plan must contain known workflow sections')
    for section, entries in plan.items():
        if not isinstance(entries, list) or len(entries) > 32:
            raise ValueError('stage sections must contain at most 32 entries')
        seen = set()
        for entry in entries:
            if isinstance(entry, str):
                if section != 'workflow' or entry not in MODEL_STAGES:
                    raise ValueError('unknown built-in stage')
                identity = entry
            elif isinstance(entry, dict) and set(entry) - {'enabled', 'short_name', 'manual'} == {'id', 'name', 'instructions', 'when'}:
                identity = validate_name(entry['id'])
                if 'short_name' in entry:
                    validate_short_name(entry['short_name'])
                if 'manual' in entry and type(entry['manual']) is not bool:
                    raise ValueError('custom stage manual must be true or false')
                if 'enabled' in entry and type(entry['enabled']) is not bool:
                    raise ValueError('custom stage enabled must be true or false')
                if identity in MODEL_STAGES:
                    raise ValueError('custom stage IDs must not shadow built-in stages')
                for field, limit in (('name', 120), ('instructions', 16000)):
                    text = entry[field]
                    if (not isinstance(text, str) or not text.strip() or len(text) > limit or
                            any(marker in text for marker in (BEGIN, END, ISSUE_BEGIN, ISSUE_END)) or
                            any(ord(char) < 32 and (field == 'name' or char not in '\n\t') for char in text) or '\x7f' in text):
                        raise ValueError('custom stage requires bounded name and Markdown instructions')
                if entry['when'] not in STAGE_SECTIONS[section]:
                    raise ValueError('unknown custom stage timing')
            else:
                raise ValueError('stage must be a built-in role or a custom stage object')
            if identity in seen:
                raise ValueError('stage IDs must be unique within a section')
            seen.add(identity)


def stage_plan(policy, section):
    if section not in STAGE_SECTIONS:
        raise ValueError('unknown stage section')
    fallback = ([role for role in SEPARATE_STAGES if role != 'review' or not pr_review_skipped(policy)]
                if section == 'workflow' and policy.get('stages_enabled', True) and
                policy.get('inference', {}).get('mode') != 'local-only' else [])
    return _execution_stage_entries(policy.get('stage_plan', {}).get(section, fallback))


def _execution_stage_entries(entries):
    # Older plans stored implementation as a step alongside the helper roles.
    # The lead owns that work. Retain separate legacy model settings for launches.
    return copy.deepcopy([entry for entry in entries if entry != 'implementation'])


def stage_timing_label(section, timing):
    if section != 'workflow':
        return timing
    relation, role = timing.split(' ', 1)
    return relation + ' ' + {'planning': 'Plan', 'implementation': 'work', 'review': 'Review'}[role]


def stage_enabled(entry):
    """Unchecked custom stages remain stored but do not emit instructions."""
    return not isinstance(entry, dict) or entry.get('enabled', True)


def select_stage_plan(policy, section, entries):
    _validate_stage_plan({section: entries})
    after = copy.deepcopy(policy)
    after.setdefault('stage_plan', {})[section] = _execution_stage_entries(entries)
    validate_policy(after)
    return after


def put_stage(policy, section, entry):
    _validate_stage_plan({section: [entry]})
    if not isinstance(entry, dict):
        raise ValueError('put_stage requires a custom stage')
    previous = stage_plan(policy, section)
    entry = copy.deepcopy(entry)
    if 'enabled' not in entry:
        original = next((item for item in previous if isinstance(item, dict) and item['id'] == entry['id']), {})
        if 'enabled' in original:
            entry['enabled'] = original['enabled']
    for index, item in enumerate(previous):
        if isinstance(item, dict) and item['id'] == entry['id'] and item['when'] == entry['when']:
            previous[index] = copy.deepcopy(entry)
            return select_stage_plan(policy, section, previous)
    entries = [item for item in previous
               if not isinstance(item, dict) or item['id'] != entry['id']]
    if section == 'workflow':
        relation, role = entry['when'].split(' ', 1)
        if role in entries:
            anchor = entries.index(role) + (relation == 'After')
            while (anchor < len(entries) and isinstance(entries[anchor], dict) and
                   entries[anchor]['when'] == entry['when']):
                anchor += 1
        else:
            timings = STAGE_SECTIONS[section]
            rank = timings.index(entry['when'])
            anchor = next((i for i, item in enumerate(entries) if
                           (timings.index(item['when']) if isinstance(item, dict) else
                            timings.index('Before ' + item)) > rank), len(entries))
    else:
        timings = STAGE_SECTIONS[section]
        rank = timings.index(entry['when'])
        anchor = next((i for i, item in enumerate(entries)
                       if timings.index(item['when']) > rank), len(entries))
    entries.insert(anchor, copy.deepcopy(entry))
    return select_stage_plan(policy, section, entries)


def move_stage(policy, section, index, direction):
    entries = stage_plan(policy, section)
    delta = {'up': -1, 'down': 1, -1: -1, 1: 1}.get(direction)
    if delta is None or type(index) is not int or not 0 <= index < len(entries):
        raise ValueError('invalid stage move')
    moving = entries[index]
    if not isinstance(moving, dict):
        return copy.deepcopy(policy)
    # Legacy lists can interleave different triggers. Swap only the next peer
    # with the same timing and leave every unrelated entry in its stored slot.
    target = next((position for position in range(index + delta, len(entries) if delta > 0 else -1, delta)
                   if isinstance(entries[position], dict) and entries[position]['when'] == moving['when']), None)
    if target is None:
        return copy.deepcopy(policy)
    entries[index], entries[target] = entries[target], moving
    return select_stage_plan(policy, section, entries)


def reset_stage_plan(document, policy, section, name=None, repository=None):
    if section not in STAGE_SECTIONS:
        raise ValueError('unknown stage section')
    target = (tool_defaults(getattr(document, 'tool', 'codex'))['workflows']['standard']
              if not repository and (name or document['default']) == document['default']
              else document['workflows'][document['default']])
    entry = document['repositories'].get(repository, {}) if repository else {}
    source_name = entry.get('workflow', document['default']) if repository else name or document['default']
    raw = entry.get('inline', document['workflows'][source_name]) if repository else document['workflows'][source_name]
    resetting_default = not repository and source_name == document['default']
    assigned_default = repository and 'inline' not in entry and source_name == document['default']
    # An inherited section already follows its reset source. A legacy independent
    # section must adopt inheritance even if its value happens to match today.
    if (section not in raw.get('stage_plan', {}) and
            stage_plan(policy, section) == stage_plan(target, section) and
            (resetting_default or raw.get('stage_inherit') and policy.get('stage_inherit'))):
        return copy.deepcopy(policy)
    if assigned_default and not getattr(policy, 'stage_reset_sections', set()) and stage_plan(policy, section) == stage_plan(target, section):
        return copy.deepcopy(policy)
    after = StagePolicy(copy.deepcopy(policy))
    after.stage_reset_sections = {*getattr(policy, "stage_reset_sections", set()), section}
    plans = after.get('stage_plan', {})
    if not resetting_default:
        if not policy.get('stage_inherit'):
            # Starting inheritance for one section must not silently change the
            # value or future source of every other independent legacy section.
            plans = {other: stage_plan(policy, other) for other in STAGE_SECTIONS}
            if assigned_default:
                plans = {other: entries for other, entries in plans.items()
                         if entries != stage_plan(target, other)}
        plans.pop(section, None)
        after['stage_inherit'] = True
    else:
        plans[section] = stage_plan(target, section)
    if plans:
        after['stage_plan'] = plans
    else:
        after.pop('stage_plan', None)
    validate_policy(after)
    return after


def _stage_plan_text(policy, include_workflow=True):
    if 'stage_plan' not in policy:
        return ''
    lines = ['Ordered execution stages (guidance only; custom instructions are never run as shell commands). '
             'Use this order for the selected sections; model worker settings only select who performs a stage. '
             'An omitted built-in stage is not required solely by model-stage guidance. '
             'Ordinary custom stages inherit the lead model and effort and run when their trigger occurs in that section. '
             'For stages at the same trigger, follow the numbered order. '
             'Custom instructions retain their selected timing independently of model delegation or inference mode.']
    for section in STAGE_SECTIONS:
        if section not in policy['stage_plan']:
            continue
        if section == 'workflow' and not include_workflow:
            continue
        entries = [entry for entry in stage_plan(policy, section) if stage_enabled(entry)]
        if not entries:
            continue
        lines.append(STAGE_SECTION_LABELS[section] + ':')
        for number, entry in enumerate(entries, 1):
            if isinstance(entry, str):
                lines.append(f'{number}. {entry.title()}')
            else:
                timing = stage_timing_label(section, entry['when'])
                lines.append(f"{number}. {_custom_stage_text(entry, timing)}")
    return '\n'.join(lines) if len(lines) > 1 else ''


def _custom_stage_text(entry, timing):
    label = entry['name']
    short_name = stage_short_name(entry)
    if short_name != label:
        label += f' [{short_name}]'
    step = f'{label} ({timing})'
    if entry.get('manual'):
        step += ' · Manual action. Ask the user to perform or approve this step and wait for explicit user confirmation.'
    return f"{step}\n{entry['instructions']}"


def effective_effort(value):
    """Read the retired relative choice as automatic without rewriting storage."""
    return 'auto' if value == 'one-level-lower' else value


def implementation_worker(policy):
    """Whether configured implementation guidance delegates automatic effort."""
    return ('implementation' in model_stages(policy) and
            policy.get('implementation_worker', effective_effort(policy['implementation']['effort']) == 'auto'))


def with_stage_worker(policy, stage, enabled):
    if stage not in MODEL_STAGES or type(enabled) is not bool:
        raise ValueError('unknown stage worker selection')
    selected = model_stages(policy)
    if enabled and stage not in selected:
        selected.append(stage)
    elif not enabled and stage in selected:
        selected.remove(stage)
    after = select_model_stages(policy, selected)
    if stage == 'implementation':
        after['implementation_worker'] = enabled
    validate_policy(after)
    return after


def select_model_stages(policy, selected):
    """Save changed stage choices without rewriting read-only legacy defaults."""
    _validate_model_stages(selected)
    after = copy.deepcopy(policy)
    if not selected:
        after['stages_enabled'] = False
    else:
        chosen = [stage for stage in MODEL_STAGES if stage in selected]
        if chosen != _retained_model_stages(policy):
            after['model_stages'] = chosen
            after.pop('separate_stages', None)
        if not policy.get('stages_enabled', True):
            after['stages_enabled'] = True
    validate_policy(after)
    return after


def separate_stages(policy):
    """Read the active helpers while retaining choices for a disabled workflow."""
    return [stage for stage in model_stages(policy) if stage in SEPARATE_STAGES]


def select_stages(policy, selected):
    """Apply a picker result without materializing unchanged legacy defaults."""
    _validate_stage_selection(selected)
    if 'model_stages' in policy:
        return select_model_stages(policy, [*selected, 'implementation'] if selected else [])
    after = copy.deepcopy(policy)
    if not selected:
        after['stages_enabled'] = False
    else:
        chosen = [stage for stage in SEPARATE_STAGES if stage in selected]
        retained = [stage for stage in SEPARATE_STAGES
                    if stage in policy.get('separate_stages', SEPARATE_STAGES)]
        if chosen != retained:
            after['separate_stages'] = chosen
        if not policy.get('stages_enabled', True):
            after['stages_enabled'] = True
    validate_policy(after)
    return after


def stage_settings(policy, stage, tool='codex'):
    """Return the model used for a stage without exposing inactive overrides."""
    if stage not in MODEL_STAGES:
        raise ValueError('unknown workflow stage')
    if tool not in TOOLS:
        raise ValueError('workflow tool must be codex, claude, cursor, opencode, aider or ori')
    if stage in model_stages(policy):
        settings = copy.deepcopy(policy[stage])
        settings['effort'] = effective_effort(settings['effort'])
        if not settings['model']:
            settings['model'] = main_session_settings({**policy, 'enabled': True}, tool).get('model', '')
        return settings
    settings = main_session_settings({**policy, 'enabled': True}, tool)
    return {key: settings.get(key, '') for key in ('model', 'effort')}


def scoped(document, repository=None, name=None):
    if repository:
        entry = document['repositories'].get(repository, {})
        return (_resolved_stage_policy(document, entry['inline']) if 'inline' in entry else None)
    name = name or document['default']
    return _resolved_stage_policy(document, document['workflows'][name], name)


def update(document, value, repository=None, name=None):
    after = validate(document)
    selected = copy.deepcopy(after['repositories'].get(repository, {}).get('design_system'))
    if repository and value is None:
        after['repositories'].pop(repository, None)
    else:
        validate_policy(value)
        value = copy.deepcopy(value)
        raw = (after['repositories'].get(repository, {}).get('inline') if repository else
               after['workflows'].get(name or after['default']))
        source_name = None if repository else name or after['default']
        if repository and raw is None and value.get('stage_inherit'):
            assigned = after['repositories'].get(repository, {}).get('workflow', after['default'])
            source = after['workflows'][assigned]
            if assigned != after['default'] and source.get('stage_inherit'):
                raw = source
                source_name = assigned
        if raw and raw.get('stage_inherit'):
            baseline = _resolved_stage_policy(after, raw, source_name)
            overrides = copy.deepcopy(raw.get('stage_plan', {}))
            for section in STAGE_SECTIONS:
                desired = value.get('stage_plan', {}).get(section)
                prior = baseline.get('stage_plan', {}).get(section)
                if desired is None and section not in getattr(value, 'stage_reset_sections', set()):
                    continue
                if desired != prior:
                    if desired is None:
                        overrides.pop(section, None)
                    else:
                        overrides[section] = copy.deepcopy(desired)
            if overrides:
                value['stage_plan'] = overrides
            else:
                value.pop('stage_plan', None)
            stored_colors = copy.deepcopy(raw.get('stage_backgrounds', {}))
            old_colors = baseline.get('stage_backgrounds', {})
            new_colors = value.get('stage_backgrounds', {})
            for section in old_colors.keys() | new_colors.keys():
                previous, edited = old_colors.get(section, {}), new_colors.get(section, {})
                for stage in previous.keys() | edited.keys():
                    for palette in BACKGROUND_PALETTES:
                        before_color = previous.get(stage, {}).get(palette)
                        color = edited.get(stage, {}).get(palette)
                        if color != before_color:
                            updated = update_stage_background({'stage_backgrounds': stored_colors},
                                                              section, stage, palette, color)
                            stored_colors = updated.get('stage_backgrounds', {})
            if stored_colors:
                value['stage_backgrounds'] = stored_colors
            else:
                value.pop('stage_backgrounds', None)
            edited = value.get('behaviors', {})
            before = baseline.get('behaviors', {})
            behaviors = {key: copy.deepcopy(setting) for key, setting in raw.get('behaviors', {}).items()
                         if key in edited and edited[key] == before.get(key)}
            behaviors.update({key: copy.deepcopy(setting) for key, setting in edited.items()
                              if setting != before.get(key) or key in getattr(value, 'behavior_explicit_keys', ())})
            if behaviors:
                value['behaviors'] = behaviors
            else:
                value.pop('behaviors', None)
            for key in ('runners', 'instructions', 'cli_preview_command'):
                if key not in raw and value.get(key) == baseline.get(key):
                    value.pop(key, None)
        value = dict(value)  # Editor-only reset intent must never enter stored policy objects.
        if repository:
            after['repositories'][repository] = {'inline': copy.deepcopy(value),
                **({'excluded': True} if after['repositories'].get(repository, {}).get('excluded') else {})}
        else:
            target = name or after['default']
            if target not in after['workflows']:
                raise ValueError(f'unknown workflow {target!r}')
            after['workflows'][target] = copy.deepcopy(value)
    if repository and selected:
        after['repositories'].setdefault(repository, {})['design_system'] = selected
    return validate(after)


def action(document, verb, name=None, repository=None, from_name=None, replacement=None):
    after = validate(document)
    selected = copy.deepcopy(after['repositories'].get(repository, {}).get('design_system'))
    if name is not None:
        validate_name(name)
    if verb == 'add':
        if name in after['workflows']:
            raise ValueError(f'workflow {name!r} already exists')
        original = from_name or after['default']
        if original not in after['workflows']:
            raise ValueError(f'unknown workflow {original!r}')
        after['workflows'][name] = copy.deepcopy(after['workflows'][original])
        after['workflows'][name].pop('short_name', None)
        if from_name is None:
            for key in ('stage_plan', 'behaviors', 'runners', 'instructions', 'cli_preview_command', 'stage_backgrounds'):
                after['workflows'][name].pop(key, None)
            after['workflows'][name]['stage_inherit'] = True
        elif after['workflows'][name].pop('stage_inherit', False):
            after['workflows'][name].update(_resolved_stage_policy(after, after['workflows'][original], original))
            after['workflows'][name].pop('stage_inherit', None)
            after['workflows'][name]['stage_plan'] = {
                section: stage_plan(_resolved_stage_policy(after, after['workflows'][original], original), section)
                for section in STAGE_SECTIONS}
    elif verb == 'delete':
        if name not in after['workflows']:
            raise ValueError(f'unknown workflow {name!r}')
        if len(after['workflows']) == 1:
            raise ValueError('cannot delete the last workflow; add another workflow first')
        if replacement is not None and (replacement == name or replacement not in after['workflows']):
            raise ValueError('replacement must name another existing workflow')
        assigned = [entry for entry in after['repositories'].values() if entry.get('workflow') == name]
        tool_default = False
        if after.get('shared_catalogue'):
            for catalogue in after.get('tools', {}).values():
                assigned.extend(entry for entry in catalogue.get('repositories', {}).values()
                                if entry is not None and entry.get('workflow') == name)
                tool_default = tool_default or catalogue.get('default') == name
        if (after['default'] == name or assigned or tool_default) and replacement is None:
            raise ValueError('workflow is in use; choose --replacement NAME for its default and repository assignments')
        if after['default'] == name:
            after['default'] = replacement
        for entry in assigned:
            entry['workflow'] = replacement
        if after.get('shared_catalogue'):
            for catalogue in after.get('tools', {}).values():
                if catalogue.get('default') == name:
                    catalogue['default'] = replacement
                catalogue.get('workflows', {}).pop(name, None)
                catalogue.get('workflow_overrides', {}).pop(name, None)
        del after['workflows'][name]
    elif verb == 'use':
        if name not in after['workflows']:
            raise ValueError(f'unknown workflow {name!r}')
        if repository:
            after['repositories'][repository] = {'workflow': name}
        else:
            after['default'] = name
    elif verb in ('exclude', 'include', 'inherit'):
        if not repository:
            raise ValueError(f'{verb} requires --repo ALIAS')
        if verb == 'exclude':
            after['repositories'].setdefault(repository, {})['excluded'] = True
        elif verb == 'include':
            entry = after['repositories'].get(repository, {})
            entry.pop('excluded', None)
            if not entry:
                after['repositories'].pop(repository, None)
        else:
            after['repositories'].pop(repository, None)
    else:
        raise ValueError(f'unknown workflow action {verb!r}')
    if repository and selected:
        after['repositories'].setdefault(repository, {})['design_system'] = selected
    return validate(after)


def catalogue(document):
    workflows = {}
    for name in sorted(document['workflows']):
        policy = scoped(document, name=name)
        workflows[name] = {
            'workflow': policy, **policy_summary(policy), 'default': name == document['default'],
            'assignment_count': sum(entry.get('workflow') == name and not entry.get('excluded')
                                    for entry in document['repositories'].values()),
            'repositories': sorted(path for path in document['repositories'] if source(document, path) == name),
            'excluded_repositories': sorted(path for path, entry in document['repositories'].items()
                                             if source(document, path) == name and entry.get('excluded')),
        }
    return {'default': document['default'], 'workflows': workflows}


def pr_review_value(policy):
    """Review is enabled unless explicitly disabled, without storing a default."""
    return policy.get('behaviors', {}).get('pr_review', 'review')


def pr_review_skipped(policy):
    """The review model stays configured while this independent PR choice skips it."""
    return policy['enabled'] and pr_review_value(policy) == 'skip'


def policy_summary(policy):
    return {'inference': copy.deepcopy(policy.get('inference')),
            'mcp': copy.deepcopy(policy.get('mcp', {})),
            'stages_enabled': policy.get('stages_enabled', True),
            'stages_active': policy['enabled'] and policy.get('stages_enabled', True) and policy.get('inference', {}).get('mode') != 'local-only',
            'separate_stages': separate_stages(policy),
            'model_stages': model_stages(policy),
            'review_skipped': pr_review_skipped(policy),
            'behaviors': copy.deepcopy(policy.get('behaviors', {})),
            'session_defaults': copy.deepcopy(policy.get('session_defaults', {})),
            'permissions': copy.deepcopy(policy.get('permissions', {})),
            'custom_instructions': bool(policy.get('instructions')),
            'precedence': PRECEDENCE}


def summary_lines(policy, tool='codex'):
    summary = policy_summary(policy)
    behaviors = visible_behaviors(summary['behaviors'])
    state = 'enabled' if summary['stages_active'] else 'disabled' if not summary['stages_enabled'] else 'inactive (workflow disabled)'
    if policy.get('inference', {}).get('mode') == 'local-only':
        state = 'inactive (local-only inference)'
    lines = ['Model stages: ' + state]
    lines.append('MCP servers: ' + mcp()['summary'](policy))
    if policy.get('opencode_inference'):
        lines.append('Managed inference   ' + opencode_inference()['summary'](policy['opencode_inference']))
    if policy.get('inference'):
        routing = inference()['policy'](policy['inference'])
        lines += [f"Inference: {routing['mode']} · {routing['provider']} · {routing['model']}",
                  'Cloud retries: ' + inference()['retry_label'](routing['cloud_retry_seconds']),
                  'After cloud retries: ' + {'local': 'Continue locally', 'ask': 'Ask which local model', 'pause': 'Pause'}[routing['on_cloud_failure']],
                  'Provider changes apply on a new launch; active session identity is not changed.']
    if summary['stages_enabled']:
        lines.append('Separate models: ' + (', '.join(stage.title() for stage in summary['separate_stages']) or 'none'))
        lines.append('Configured model stages: ' + ', '.join(
            stage.title() for stage in summary['model_stages']))
        if summary['review_skipped']:
            lines.append('Review stage: skipped before PR; saved model settings retained')
    if implementation_worker(policy):
        settings = main_session_settings({**policy, 'enabled': True}, tool)
        lines.append('Lead model: ' + (settings.get('model') or 'Agent default') + ' · ' +
                     (settings['effort'].capitalize() if settings.get('effort') else 'Model default'))
    if 'implementation' not in summary['model_stages'] and policy.get('inference', {}).get('mode') != 'local-only':
        for agent, settings in summary['session_defaults'].items():
            if agent != tool:
                continue
            lines.append(agent.title() + ' session default: ' + (settings.get('model') or 'agent default') +
                         '; reasoning: ' + (settings.get('effort') or 'default for this model'))
    for agent, presets in PERMISSIONS.items():
        preset = summary['permissions'].get(agent)
        lines.append(agent.title() + ' permissions: ' + (presets[preset]['label'] if preset else 'Default · Tool permissions'))
    if behaviors:
        for key, spec in BEHAVIORS.items():
            if key in behaviors and key not in _preview_rule_keys():
                lines.append(spec['label'] + ': ' + spec['choices'][behaviors[key]][0])
        lines.extend(preview_summary_lines(behaviors))
    if 'pr_review' not in behaviors:
        lines.append('Agent review before PR: Enabled')
    lines.append('Custom Markdown: ' + ('present' if summary['custom_instructions'] else 'empty'))
    lines.append('Issue-before-code rule: ' + ('included in editable Markdown' if issue_policy() in policy.get('instructions', '') else 'customized or not included'))
    lines.append(f'Read/edit prose: t workflow instructions show --tool {tool} / edit --tool {tool}')
    return lines


def edit(document, repository=None, name=None):
    """Edit one policy, preserving editor status and publishing only actual changes."""
    if name and repository:
        raise ValueError('workflow name and --repo cannot be combined')
    if name and name not in document['workflows']:
        raise ValueError(f'unknown workflow {name!r}')
    argv = shlex.split(os.environ.get('VISUAL') or os.environ.get('EDITOR') or 'vi')
    if not argv:
        raise ValueError('set VISUAL or EDITOR to an editor command')
    initial = scoped(document, repository, name)
    shown = resolved(document, repository) if initial is None else initial
    with tempfile.TemporaryDirectory(prefix='t-workflow-') as directory:
        path = Path(directory) / 'workflow.json'
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(encode(shown))
        rc = subprocess.call([*argv, str(path)])
        if rc:
            return rc, document
        edited = snapshot(path)
        if edited is None:
            raise ValueError('editor removed workflow file; nothing saved')
        value = decode(edited[0])
        if value == shown:
            return 0, document
        return 0, update(document, value, repository, name)


def instructions(document, repository=None, name=None):
    if name and repository:
        raise ValueError('workflow name and --repo cannot be combined')
    if name and name not in document['workflows']:
        raise ValueError(f'unknown workflow {name!r}')
    policy = scoped(document, name=name) if name else resolved(document, repository)
    return policy.get('instructions', '')


def instruction_sections(text):
    """Index level-two Markdown headings without rewriting the source."""
    sections, fence, offset = [], None, 0
    for line in text.splitlines(keepends=True):
        end = offset + len(line)
        content = line.rstrip('\r\n')
        marker = re.fullmatch(r' {0,3}(`{3,}|~{3,})(.*)', content)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
        elif marker and (marker[1][0] == '~' or '`' not in marker[2]):
            fence = marker[1]
        else:
            heading = re.fullmatch(r' {0,3}##[ \t]+(.*)', content)
            if heading:
                title = re.sub(r'(?:^|[ \t]+)#+[ \t]*$', '', heading[1]).strip()
                if title:
                    sections.append((title, offset, end))
        offset = end
    prefix_end = sections[0][1] if sections else len(text)
    if text[:prefix_end].strip():
        sections.insert(0, (None, 0, 0))
    return [(*section, sections[i + 1][1] if i + 1 < len(sections) else len(text))
            for i, section in enumerate(sections)]


def change_instruction(text, index, *, title=None, body=None):
    """Replace just one Markdown span, or append a new named instruction."""
    sections = instruction_sections(text)
    titles = [section[0] for section in sections]
    newline = '\r\n' if '\r\n' in text else '\n'
    if index is None:
        if not body.strip():
            return text
        separator = '' if not text or re.search(r'(?:\r?\n[ \t]*){2}$', text) else (
            newline if text.endswith(('\n', '\r')) else newline * 2)
        after = text + separator + f'## {title}' + newline * 2 + body
        if not after.endswith(('\n', '\r')):
            after += newline
        titles.append(title)
    else:
        old_title, start, heading_end, end = sections[index]
        if title is None and body is None:
            return text[:start] + text[end:]
        heading = text[start:heading_end]
        if title is not None:
            # Keep the newline following an existing heading on a rename.
            suffix = re.search(r'(?:\r\n|\r|\n)$', heading)
            heading = f'## {title}' + (suffix[0] if suffix else newline * (1 if old_title else 2))
            titles[index] = title
        if body is None:
            body = text[heading_end:end]
        if body and heading and not heading.endswith(('\n', '\r')):
            heading += newline * 2
        if body and end < len(text) and not body.endswith(('\n', '\r')):
            body += newline * 2
        if titles[index] is None and not body.strip():
            titles.pop(index)
        after = text[:start] + heading + body + text[end:]
    if [section[0] for section in instruction_sections(after)] != titles:
        raise ValueError('Use a single-line title and keep level-two headings outside individual instruction bodies.')
    return after


def runners(document, repository=None, name=None):
    """Inspect stored runner settings without changing scope or writing defaults."""
    if name and repository:
        raise ValueError('workflow name and --repo cannot be combined')
    if name and name not in document['workflows']:
        raise ValueError(f'unknown workflow {name!r}')
    if repository in runner_routes(document):
        return copy.deepcopy(runner_routes(document)[repository])
    policy = scoped(document, name=name) if name else resolved(document, repository)
    return copy.deepcopy(policy.get('runners', RUNNER_DEFAULT))


def set_runners(document, value, repository=None, name=None):
    validate_runners(value)
    if name and repository:
        raise ValueError('workflow name and --repo cannot be combined')
    if 'placement' in value and not repository:
        raise ValueError('Cloud overflow requires an explicit repository scope (--repo ALIAS).')
    if repository and document['repositories'].get(repository, {}).get('excluded'):
        raise ValueError('The workflow is excluded for this repository.')
    if repository and (repository in runner_routes(document) or any(
            target['provider'] == 'ec2' for target in value['targets'].values())):
        # Device enrollment belongs to this machine. Keep named assignments,
        # inherited test timing and other workflow changes live.
        after = reset_runner_route(document, repository)
        if value != runners(after, repository):
            tool = getattr(document, 'tool', 'codex')
            after.setdefault('runner_routes', {}).setdefault(tool, {})[repository] = copy.deepcopy(value)
        return validate(after)
    policy = scoped(document, repository, name) or resolved(document, repository)
    policy['runners'] = value
    return update(document, policy, repository, name)


def reset_runner_route(document, repository):
    after = copy.deepcopy(document)
    if repository in runner_routes(after):
        entries = runner_routes(after)
        del entries[repository]
        if not entries:
            del after['runner_routes'][getattr(after, 'tool', 'codex')]
        if not after['runner_routes']:
            del after['runner_routes']
    return after


def use_runner_host(document, host, target):
    """Stage one default across enabled definitions without changing assignments."""
    after, changes = document, []
    for tool in TOOLS:
        scoped = tool_document(after, tool)
        policies = list(scoped['workflows'].items())
        policies.extend((Path(repo).name, entry['inline']) for repo, entry in scoped['repositories'].items()
                        if 'inline' in entry and not entry.get('excluded'))
        policies.extend((Path(repo).name, {'enabled': True, 'runners': settings})
                        for repo, settings in runner_routes(scoped).items() if effective(scoped, repo)['enabled'])
        for name, policy in policies:
            if not policy['enabled']:
                continue
            section = policy.setdefault('runners', copy.deepcopy(RUNNER_DEFAULT))
            targets = section['targets']
            key = next((k for k, v in targets.items() if v.get('host') == host
                        and v.get('os') == target['os'] and v.get('arch') == target['arch']), None)
            if key is None:
                key = host if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', host) else 'ssh-runner'
                if key in targets or key == 'local':
                    key = next('ssh-' + str(i) for i in range(1, len(targets) + 2) if 'ssh-' + str(i) not in targets)
                targets[key] = dict(target)
            previous = ', '.join(section['default_targets']) or 'local'
            section.pop('placement', None)
            section['default_targets'] = [key]
            changes.append(f"{tool.title()} / {name}: {previous} → {key}")
        after = with_tool_document(after, tool, scoped)
    return after, changes


def placement_label(value):
    """Cloud destinations are alternatives selected by OS, never a failover chain."""
    order = value['placement']
    if len(order) == 3 and value['targets'][order[2]]['os'] == 'linux':
        return ' → '.join(order)
    pools = [name + (' (macOS)' if value['targets'][name]['os'] == 'macos' else ' (Linux)')
             for name in order[2:]]
    return ' → '.join([*order[:2], ' / '.join(pools)])


def runners_summary(policy):
    value = policy.get('runners', RUNNER_DEFAULT)
    if value.get('placement'):
        return f"{len(value['targets'])} targets · " + placement_label(value)
    return (f"{len(value['targets'])} targets · defaults: " + ', '.join(value['default_targets'])
            if value['default_targets'] else 'Local snapshot runner')


def edit_runners(document, repository=None, name=None):
    shown = runners(document, repository, name)
    argv = shlex.split(os.environ.get('VISUAL') or os.environ.get('EDITOR') or 'vi')
    if not argv:
        raise ValueError('set VISUAL or EDITOR to an editor command')
    with tempfile.TemporaryDirectory(prefix='t-runners-') as directory:
        path = Path(directory) / 'runners.json'
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(encode(shown))
        rc = subprocess.call([*argv, str(path)])
        if rc:
            return rc, document
        edited = snapshot(path)
        if edited is None:
            raise ValueError('editor removed runners file; nothing saved')
        value = decode(edited[0])
        validate_runners(value)
        if value == shown:
            return 0, document
        return 0, set_runners(document, value, repository, name)


def edit_instruction_text(shown):
    argv = shlex.split(os.environ.get('VISUAL') or os.environ.get('EDITOR') or 'vi')
    if not argv:
        raise ValueError('set VISUAL or EDITOR to an editor command')
    with tempfile.TemporaryDirectory(prefix='t-workflow-') as directory:
        path = Path(directory) / 'instructions.md'
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as stream:
            stream.write(shown)
        rc = subprocess.call([*argv, str(path)])
        if rc:
            return rc, shown
        edited = snapshot(path)
        if edited is None:
            raise ValueError('editor removed instructions file; nothing saved')
        return 0, edited[0]


def edit_instructions(document, repository=None, name=None):
    shown = instructions(document, repository, name)
    rc, edited = edit_instruction_text(shown)
    if rc or edited == shown:
        return rc, document
    policy = scoped(document, repository, name) or resolved(document, repository)
    policy['instructions'] = edited
    return 0, update(document, policy, repository, name)


# Shared by enabled context and the native loader's enabled-scope guidance.
SESSION_DISCOVERY_GUIDANCE = (
    'Session discovery: When asked where work is happening, which session handled a topic, or what a slot is doing, '
    'discover and use the `sessions` MCP tools supplied by t first: `find_sessions`, `list_sessions`, '
    'then `session_detail` to verify candidates. Search both current and saved sessions, including registered '
    'remote hosts when relevant. Do not infer a current session from an old PR branch alone. '
    'If the MCP tools are unavailable in this runtime, state that limitation and use the same backend through '
    '`t mcp --call TOOL JSON`; do not begin with broad Git or transcript searches. '
    'Use GitHub to supplement verified session results. Discovery is read-only; use session controls only '
    'for user-requested actions with explicit targets.'
)


# Distributed only with an enabled resolved policy, never the global loader.
CONTEXT_USE_GUIDANCE = (
    'Context use: Aim for roughly 2,000 tokens per ordinary tool result; larger evidence is allowed when needed. '
    'Select requested fields, relevant records, aggregates and bounded source excerpts before returning output. '
    'When shortening logs or responses, keep the full evidence locally, identify omissions and give a usable retrieval reference. '
    'Review large diffs through a summary followed by relevant hunks; cover the actual changes before approving. '
    'Return a concise result for every operation in a batch, including failures. '
    'Reuse source evidence still available in context; reread after relevant edits, branch changes, collaborator activity, '
    'context loss or when an unread section is needed. This is guidance, not interception of external tools; no persistent read ledger is required. '
    'After a bounded runner watch, use `t runners runs inspect ID` for status and evidence, then '
    '`t runners runs logs ID --target NAME` for additional retained evidence as needed. Unknown or missing evidence never proves success.\n\n'
    'Visual verification: For small component changes inspect the affected component and states; for layout or responsive changes '
    'inspect affected breakpoints and surrounding layout; for shared components or tokens inspect the gallery and affected consumers. '
    'At delivery complete all project-required rendered-state checks. Retain screenshots locally and attach images needed for the current decision. '
    'Overflow, visibility and interaction checks supplement visual inspection. Update reusable design guidance, components, tokens and gallery examples when applicable.\n\n'
    'Sharing: Use `t share` only when the user invokes it or explicitly asks an agent to share. '
    'The ability to capture transcript text does not authorize automatic sharing. Prefer explicit `--file PATH` or `--file -` '
    'for deliberately selected context. Repository rules and custom workflow Markdown retain precedence.'
)


def discovery_guidance(tool):
    if tool == 'aider':
        return (
            "Session discovery: Aider has no native MCP client. For session questions, ask the user to run "
            "`/run t mcp --call find_sessions '{\"query\":\"TOPIC\"}'` and "
            "`/run t mcp --call list_sessions '{\"all_hosts\":true}'`, then verify a candidate with "
            "`/run t mcp --call session_detail '{\"session\":\"SLOT\"}'`. "
            "Use the returned results, not guesses from branches. Discovery is read-only; "
            "use session controls only for user-requested actions with explicit targets.")
    return SESSION_DISCOVERY_GUIDANCE


def _stage_text(policy, tool='codex', design_source=None):
    if not policy['enabled']:
        return ('The entire workflow is disabled for this scope. Do not require '
                'these stages or delegation solely because of t preferences. Do not apply inherited '
                't workflow instructions, behavior preferences or custom Markdown for this scope; '
                'follow the task and repository rules.')
    pr_ci = resolved_behaviors(policy.get('behaviors', {}))['test_timing'] == 'pr_ci'
    parts = [_behavior_instructions({'test_timing': 'pr_ci'}, 'test_timing')] if pr_ci else [discovery_guidance(tool), CONTEXT_USE_GUIDANCE,
             f'Workflow changes: Before starting a stage, choosing a test runner, or performing an action governed by approval, '
             f'use the latest effective settings for this session. If the runtime has not supplied them, read '
             f'`t workflow context --tool {tool}` in the current worktree. A refreshed workflow applies to upcoming decisions. '
             'Launch-only settings apply on a supported launch or resume.']
    if tool == 'opencode' and 'opencode_inference' in policy:
        parts.append(opencode_inference()['instructions'](policy['opencode_inference']))
    if 'inference' in policy:
        parts.append(inference()['instructions'](policy['inference']) if tool == 'codex' else 'Local routing currently requires Codex; do not claim this tool uses it.')
    if policy.get('inference', {}).get('mode') == 'local-only':
        parts.append('Local-only model selection supersedes retained cloud model stages. Active cloud sessions require a new local launch.')
    elif policy.get('stages_enabled', True):
        if 'planning' in stage_plan(policy, 'workflow'):
            parts.append('For costly architecture or security decisions, obtain plan review before implementation. Use high effort for complex implementation and reviews involving security, permissions, sensitive data or complex classifiers. Return to the reviewer only for substantive unresolved findings.')
        for stage in model_stages(policy):
            if stage not in stage_plan(policy, 'workflow'):
                continue
            speed = policy[stage].get('speed', 'inherit')
            parts.append(f'{stage.title()} speed: {speed}. Inherit means the current parent speed. Apply only with verified runtime support; disclose unavailable settings and actual execution settings.')
    else:
        parts.append('Model stages are disabled for this scope. Do not require staged model selection '
                     'or delegation solely because of t preferences. Selected execution stages, behavior preferences '
                     'and custom Markdown remain active.')
        for agent, settings in policy.get('session_defaults', {}).items():
            if agent != tool:
                continue
            chosen = ', '.join(key + ': ' + value for key, value in settings.items() if value)
            if chosen:
                parts.append(f'{agent.title()} session launch defaults: {chosen}. '
                             't applies these defaults to new CLI sessions and supported resumes in this scope. '
                             'They do not change an active turn or require switching models during a task.')
    # Execution selection is independent of model delegation and routing.
    parts.append(_model_stage_text(policy, tool))
    behaviors = visible_behaviors(policy.get('behaviors', {}))
    behaviors.setdefault('pr_review', pr_review_value(policy))
    behaviors.setdefault('job_watching', policy.get('behaviors', {}).get('job_watching', 'automatic'))
    if design_source:
        behaviors['design_system'] = 'auto' if design_source.get('path') else 'off'
    if behaviors:
        behavior_lines = [_behavior_instructions(behaviors, key)
                          for key in BEHAVIORS if key in behaviors and key not in _preview_rule_keys()
                          and not (pr_ci and key == 'test_timing')]
        behavior_lines.extend(_preview_instruction_lines(behaviors))
        if policy.get('cli_preview_command') and preview_enabled(behaviors, 'cli'):
            behavior_lines.append('CLI preview command: ' + json.dumps(policy['cli_preview_command']) +
                                  '. Run from the active worktree when the task calls for a CLI preview or local test.')

        parts.append('Selected behavior preferences:\n' + '\n'.join(behavior_lines))
    if design_source and design_source.get('path'):
        parts.append('Selected repository design-system source: ' + json.dumps(design_source['path']) +
                     '. This repository selection overrides the workflow discovery default. '
                     'Resolve it inside the active worktree. Read it and its linked guidance before design work. '
                     'If missing or unsafe, report the problem and ask for a corrected selection; '
                     'do not silently replace it or create a new system.')
    if pr_ci:
        parts.append('Test runners: Not used for PR CI. Saved runner settings are retained for local test timing; they do not authorize a run now.')
    else:
        runners = policy.get('runners', {})
        selection = ('ordered placement ' + placement_label(runners) + ' (omit --target for automatic placement)'
                     if runners.get('placement') else ', '.join(runners.get('default_targets', [])) or 'local snapshot runner')
        parts.append('Test execution target: ' + selection + '. Adding remote targets does not select them. Execution location does not change test timing or authorize additional tests. Explicit target failures never fall back to local. ')
        if any(runners['targets'][n]['os'] == 'macos' for n in runners.get('placement', [])[2:]):
            parts.append('EC2 Mac overflow requires --os macos. A new Dedicated Host costs at least 24 hours; '
                         'use --queue-timeout 1800 for cold starts. Unfiltered tests never request a Mac host.')
        parts.append(('Test runners are configured. ' if policy.get('runners', {}).get('targets') else 'Local snapshot tests are available. ') + f'Use `t runners list --tool {tool}` '
                     '(with `--repo ALIAS` for repository settings) to inspect targets. '
                     f'Use `t runners runs start --tool {tool} -- COMMAND ...` to test one immutable snapshot '
                     'of current tracked worktree edits without committing or pushing source; include intended '
                     'untracked inputs with `--include PATH`. Select targets with `--target NAME`, '
                     '`--os linux|macos` or `--capability NAME`. Inspect durable results with '
                     '`t runners runs inspect ID`; retrieve complete retained logs with `t runners runs logs ID`. '
                     'Route focused tests through the selected runner.')
    parts.append('Where the repository requires pre-push validation, run its shared essential-flow smoke selection on the configured snapshot runner. '
                     'After integrating main or resolving merge conflicts, invalidate previous smoke evidence and rerun that same selection on the resolved code before pushing. '
                     'A failing smoke run blocks the push. Retain the runner receipt with its tested snapshot and source commit; never reuse pre-conflict evidence. '
                     'Do not substitute a broad local regression suite. Preserve required CI, security and command-contract checks, sandbox HOME/XDG, isolated tmux and worktree safety. '
                     'Native desktop tests remain opt-in.')
    section_text = _stage_plan_text(policy, include_workflow=False)
    if section_text:
        parts.append(section_text)
    if policy.get('instructions'):
        parts.append('Custom workflow Markdown (takes precedence over behavior preferences and model-stage guidance):\n' + policy['instructions'])
    return '\n\n'.join(parts)


def _model_stage_text(policy, tool='codex'):
    selected = model_stages(policy)
    plan, review = (stage_settings(policy, stage, tool) for stage in SEPARATE_STAGES)
    main_model = main_session_settings(policy, tool).get('model') or 'the current native model'
    main_effort = main_session_settings(policy, tool).get('effort')
    main_reasoning = main_effort or 'the current native reasoning setting'
    planning = ('medium for straightforward additions, high for substantial features, '
                'and xhigh or higher for complex architecture or new applications') if plan['effort'] == 'auto' else plan['effort']
    reviewing = review['effort']
    if review['effort'] == 'auto':
        reviewing = ('low for straightforward reviews, medium for ordinary changes, '
                     'and high or higher for complex changes or substantial risk')
    if 'planning' in selected:
        planner = f'{plan["model"]} sub-agent' if plan['model'] else 'sub-agent using the current session model'
        plan_text = (f'Plan with a bounded {planner}; reasoning effort: {planning}. '
                     'Choose a concrete supported effort before delegation. Require its handoff '
                     'to include the actual model and concrete reasoning effort used; if those '
                     'settings cannot be verified, report that limitation explicitly. ')
    else:
        plan_text = (f'Plan in the main conversation with {main_model}; reasoning effort: '
                     f'{main_reasoning}. ')
    if pr_review_skipped(policy):
        finish_text = ('Finish delivery in the main conversation. Skip the pre-PR agent review pass; '
                       'run neither a main-session review pass nor a review worker solely from this workflow. '
                       'Own correctness, selected tests and previews, fixes, '
                       'PR timing and state, merge conflicts and required CI through completion under '
                       'repository policy, required external approvals, selected delivery preferences '
                       'and existing authorization. Honor higher-priority task and repository instructions, '
                       'including explicit review requirements.')
    elif 'review' in selected:
        reviewer = f'{review["model"]} sub-agent' if review['model'] else 'sub-agent using the current session model'
        review_text = (f'Review with a bounded {reviewer}; reasoning effort: {reviewing}. '
                       'Choose a concrete supported effort before delegation. ')
    else:
        review_text = (f'Review in the main conversation with {main_model}; reasoning effort: '
                       f'{main_reasoning}. ')
    if not pr_review_skipped(policy):
        finish_text = (review_text + 'Review the actual diff and validation against the plan and report findings. '
                       'The main conversation owns fixes, rechecks, PR updates, merge conflicts and required CI '
                       'through completion under the repository merge policy, selected delivery preferences '
                       'and existing authorization.')
    header = (f'Keep the main conversation on {main_model} for routine discussion, coding and '
            f'follow-ups; default reasoning effort: '
            f'{main_effort or "the native session default"}. '
            f'For new features, updated designs and new buildouts, use these bounded stages. '
            f'Routine questions and small maintenance edits do not require the complete stage sequence.\n')
    roles = {
        'planning': plan_text + 'Produce an actionable plan, acceptance criteria and validation before implementation.',
        'review': finish_text,
    }
    active = [entry for entry in stage_plan(policy, 'workflow') if stage_enabled(entry)]
    if any(isinstance(entry, dict) for entry in active):
        header += ('Ordinary custom stages inherit the lead model and effort and run when their selected trigger occurs. '
                   'For stages at the same trigger, follow the numbered order.\n')
    ordered = []
    for number, entry in enumerate(active, 1):
        body = (roles[entry] if isinstance(entry, str) else
                _custom_stage_text(entry, stage_timing_label('workflow', entry['when'])))
        ordered.append(f'{number}. {body}')
    text = header + '\n'.join(ordered or ['No execution stages selected.'])
    if pr_review_skipped(policy) and 'review' not in active:
        text += '\n' + finish_text
    text += ('\nThe main conversation carries out the work between selected stages, using the plan, '
             'repository instructions and acceptance criteria, and runs appropriate checks.')
    workers = [role for role in selected if role in active
               and (role != 'review' or not pr_review_skipped(policy))]
    if not workers:
        return text
    stage_names = ('When naming Codex worker tasks, use the corresponding stage ID: ' +
                   ', '.join(f'`{role}`' for role in workers) + '. ' if tool == 'codex' else '')
    delegation = (f'This workflow authorizes sub-agent delegation with explicit model and concrete '
            f'reasoning settings. Do not blindly inherit the parent model. When model overrides '
            f'require fresh context, use it with a concise handoff containing the plan, relevant '
            f'repository instructions, acceptance criteria and implementation evidence. '
            f'{stage_names}'
            f'Unless an explicit stage speed is configured, each sub-agent should inherit the parent agent\'s current speed/service tier '
            f'(including Fast or Ultrafast), independently of its model and reasoning effort. '
            f'Check the parent\'s current speed at delegation and at any supported subsequent-turn boundary; '
            f'use exposed speed controls or documented inheritance when available. '
            f'If speed selection or inheritance is unsupported or cannot be verified, disclose '
            f'that limitation; never claim a verified tier or an immediate speed switch during '
            f'an active turn without runtime support. '
            f'If a model or model switching is unavailable, disclose that limitation and the actual '
            f'model used; never claim a stage ran with a model it did not. '
            f'These instructions do not enforce model selection or switch an active conversation.')
    return text + '\n' + delegation


def shared_instructions():
    return ('Agent workflow preferences supplied by t. These defaults supersede older general staged-model preferences; repository-specific rules remain authoritative. ' + PRECEDENCE +
            ' The host instruction hierarchy is unchanged. These preferences never switch an active model.\n\n'
            'Browser previews: By default, send the verified preview link in chat. Open it in a browser only if the user explicitly requests it or the active workflow enables automatic opening. Follow applicable tool access settings.')


def unactivated_context():
    return ('No saved workflow is active. '
            + BEHAVIORS['computer_use']['choices'][BEHAVIOR_DEFAULTS['computer_use']][1])


def fallback(tool='codex'):
    return BEGIN + '\n' + shared_instructions() + '\n' + (
        'At session start, resume, or after compaction, if no resolved t workflow context was supplied, '
        f'run `t workflow context --tool {tool}` from the current working directory. '
        'Load only that resolved workflow; do not enumerate other repository policies. '
        'If resolution fails, report it and follow the task and repository rules without guessing a scope.') + (
        '\n\nFor an enabled resolved workflow, follow this session-discovery guidance:\n'
        + discovery_guidance(tool)) + '\n' + END


def resolve_context(document, cwd=None, tool='codex', common_dir=None, *, git_timeout=5):
    """Resolve Git identity without confusing a failed probe with outside Git."""
    document = tool_document(document, tool)
    cwd = Path(cwd or os.getcwd()).absolute()
    repository = None
    if common_dir is None:
        result = subprocess.run(['git', '-C', str(cwd), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                                capture_output=True, text=True, timeout=git_timeout)
        if result.returncode:
            if not cwd.is_dir() or 'not a git repository' not in result.stderr.lower() or any(
                    (parent / '.git').exists() or (parent / '.git').is_symlink() for parent in (cwd, *cwd.parents)):
                raise ValueError('cannot verify repository identity for workflow context')
        else:
            common_dir = result.stdout.strip()
    if common_dir is not None:
        common = Path(common_dir)
        if not common.is_absolute() or not common.is_dir():
            raise ValueError('invalid common Git directory for workflow context')
        repository = next((scope for scope in (*document['repositories'], *runner_routes(document))
                           if (Path(scope) / '.git').resolve() == common.resolve()), None)
    policy = effective(document, repository)
    return {'tool': tool, 'repository': repository, 'scope': repository or 'global',
            'workflow': policy, 'enabled': policy['enabled'],
            'text': render(document, tool, repository=repository)}


def render(document, tool='codex', design_source=None, repository=None, *, name=None):
    """Render exactly one resolved policy; never concatenate the catalogue."""
    document = tool_document(document, tool)
    design_source = design_source or document['repositories'].get(repository, {}).get('design_system')
    return (BEGIN + '\n' + shared_instructions() + '\n\n' +
            _stage_text(scoped(document, name=name) if name is not None else effective(document, repository),
                        tool, design_source) + '\n' + END)


def legacy_issue_body(text):
    starts, ends = text.count(ISSUE_BEGIN), text.count(ISSUE_END)
    if (starts, ends) not in ((0, 0), (1, 1)) or (starts and text.index(ISSUE_END) < text.index(ISSUE_BEGIN)):
        raise ValueError('malformed t public-issues markers; repair them before saving')
    return text[text.index(ISSUE_BEGIN) + len(ISSUE_BEGIN):text.index(ISSUE_END)].strip() if starts else ''


def merge(before, block, legacy_instructions="", replace_legacy=False):
    body = legacy_issue_body(before)
    if ISSUE_BEGIN in before:
        # A customized block not imported by this caller must never be lost.
        preserved = body if not replace_legacy and body and body != issue_policy() and body not in block and body not in legacy_instructions else ''
        before = before[:before.index(ISSUE_BEGIN)] + preserved + before[before.index(ISSUE_END) + len(ISSUE_END):]
    starts, ends = before.count(BEGIN), before.count(END)
    if (starts, ends) not in ((0, 0), (1, 1)) or (starts and before.index(END) < before.index(BEGIN)):
        raise ValueError('malformed t agent-workflow markers; repair them before saving')
    if starts:
        return before[:before.index(BEGIN)] + block + before[before.index(END) + len(END):]
    return before + ('\n\n' if before else '') + block + '\n'


def native_paths():
    home = Path.home()
    codex = Path(os.environ.get('CODEX_HOME') or home / '.codex').expanduser()
    claude = Path(os.environ.get('CLAUDE_CONFIG_DIR') or home / '.claude').expanduser()
    paths = [codex / 'AGENTS.md', claude / 'CLAUDE.md']
    override = codex / 'AGENTS.override.md'
    if override.exists() or override.is_symlink():
        paths.append(override)
    return paths


def native_changes(document):
    paths = native_paths()
    override = paths[0].with_name('AGENTS.override.md')
    changes = []
    legacy_snapshots = getattr(document, 'legacy_snapshots', {})
    for path in paths:
        tool = 'claude' if path == paths[1] else 'codex'
        scoped_document = tool_document(document, tool)
        policies = [*scoped_document['workflows'].values(),
                    *(entry['inline'] for entry in scoped_document['repositories'].values() if 'inline' in entry)]
        legacy_instructions = '\n'.join(policy.get('instructions', '') for policy in policies)
        before = snapshot(path)
        if path in legacy_snapshots and before != legacy_snapshots[path]:
            raise ValueError(f'{path}: native instructions changed while editing; retry')
        if path == override and before and not before[0].strip():
            continue  # An empty override must not begin masking the base file.
        changes.append((path, before, merge(before[0] if before else '', fallback(tool), legacy_instructions, path in legacy_snapshots)))
    return changes


def publish(changes):
    """Preflight every destination, then publish; restore prior files on a failure.

    Atomic replaces protect each file. Identity checks avoid overwriting edits made
    by other processes; rollback never overwrites a subsequent external change.
    """
    changes = [(Path(p), b, a) for p, b, a in changes if b is None or b[0] != a]
    prepared, applied = [], []
    try:
        for path, before, after in changes:
            if snapshot(path) != before:
                raise ValueError(f'{path}: changed while updating; retry')
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                             prefix='.t-workflow-', delete=False) as stream:
                pending = Path(stream.name)
                prepared.append((path, before, pending))
                stream.write(after)
                stream.flush()
                os.fchmod(stream.fileno(), stat.S_IMODE(before[1][2]) if before else 0o600)
        for path, before, pending in prepared:
            if snapshot(path) != before:
                raise ValueError(f'{path}: changed while updating; retry')
        for path, before, pending in prepared:
            if snapshot(path) != before:
                raise ValueError(f'{path}: changed while updating; retry')
            os.replace(pending, path)
            applied.append((path, before, snapshot(path)))
    except BaseException:
        for path, before, published in reversed(applied):
            if snapshot(path) != published:
                raise ValueError(f'{path}: changed during rollback; inspect workflow and native instructions')
            if before is None:
                path.unlink()
            else:
                with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                                 prefix='.t-workflow-', delete=False) as stream:
                    rollback = Path(stream.name)
                    try:
                        stream.write(before[0])
                        os.fchmod(stream.fileno(), stat.S_IMODE(before[1][2]))
                        stream.flush()
                        os.replace(rollback, path)
                    finally:
                        rollback.unlink(missing_ok=True)
        raise
    finally:
        for _, _, pending in prepared:
            pending.unlink(missing_ok=True)


def propagation():
    return __import__('runpy').run_path(str(Path(__file__).with_name('t_workflow_sync.py')))


def refresh_sessions():
    socket = os.environ.get('TMUX', '').rsplit(',', 2)[0]
    try:
        subprocess.Popen([sys.executable, str(Path(__file__).with_name('t_session_appearance.py')),
                          'refresh-registered', socket or 'default'], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def save(document, before, extra=(), preserve_storage=False, propagation_context=None, propagate=True, main_settings=None, refresh_source=False):
    """Publish explicit preferences and native instruction updates under one lock."""
    document = validate(document)
    routes = document.pop('runner_routes', {})
    routes_before = getattr(document, 'routes_before', None)
    routes_changed = routes != (decode(routes_before[0]) if routes_before else {})
    previous = validate(decode(before[0])) if before else None
    document = _ensure_claude_catalogue(document, previous)
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix('.lock')
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'r+') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        if snapshot(path) != before:
            raise ValueError('workflow configuration changed while editing; retry')
        if snapshot(runner_routes_path()) != routes_before:
            raise ValueError('runner routes changed while editing; retry')
        routes_only = routes_changed and before is not None and previous == document
        publication = [*([] if routes_only else native_changes(document)), *extra,
                       (path, before, before[0] if (preserve_storage or routes_only) and before else encode(document))]
        if routes_changed:
            publication.append((runner_routes_path(), routes_before, encode(routes)))
        workflow_changed = before is None or (not routes_only and decode(before[0]) != document)
        reconcile = propagate and not preserve_storage and (workflow_changed or bool(main_settings) or refresh_source)
        helper = propagation() if reconcile else None
        if helper:
            # Intent and preferences publish together; journal failures roll back
            # the native files too. Runtime work begins only after both locks exit.
            with helper['locked']():
                previous = validate(decode(before[0]), migrate=False) if before else defaults()
                state = helper['desired'](previous, document, settings=main_settings, context=propagation_context)
                journal = helper['state_path']()
                publish([*publication, (journal, snapshot(journal), encode(state))])
        else:
            publish(publication)
    if routes_changed or not preserve_storage and previous != document:
        refresh_sessions()
    if helper:
        try:
            helper['retry']()
        except (OSError, ValueError):
            print('t workflow: preferences saved; propagation pending; automatic retry on session start', file=sys.stderr)


def sync():
    """Install editable defaults once, migrate old policies, and honor later edits."""
    document, before = load()
    unchanged = before is not None and decode(before[0]) == {k: v for k, v in document.items() if k != 'runner_routes'}
    save(document, before, preserve_storage=unchanged)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(sync())
    except (OSError, ValueError, UnicodeError) as error:
        print(f't install: agent workflow: {error}', file=sys.stderr)
        sys.exit(1)
