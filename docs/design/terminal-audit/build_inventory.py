#!/usr/bin/env python3
"""Rebuild the read-only terminal audit inventory; no application imports."""
import ast
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def build():
    raw = (ROOT / 'ui/command-contract.json').read_bytes()
    contract = json.loads(raw)
    surfaces = []
    groups = [('command', contract['commands']), ('entrypoint', contract['entrypoints']),
              ('companion', contract['standalone_commands']), ('hook', contract['integration_hooks'])]
    for kind, entries in groups:
        for name, entry in entries.items():
            for mode, spec in entry.get('modes', {'default': entry}).items():
                patterns = spec.get('patterns', entry.get('patterns', []))
                disposition = ('Preserve machine output; test absence of chrome' if 'machine' in patterns
                               else 'Preserve delegated UI; audit t-owned boundary' if patterns == ['passthrough']
                               else 'Review against approved shared design')
                surfaces.append(dict(kind=kind, command=name, mode=mode, patterns=patterns,
                    renderer=spec.get('renderer', entry.get('renderer', 'not specified')),
                    argv=spec.get('argv', []), read_only=spec.get('read_only'),
                    tests=sorted(set(entry.get('tests', []) + spec.get('tests', []))),
                    disposition=disposition, validation='Static inventory only; rendered acceptance pending'))
    sites, literals = [], []
    methods = {'pick', 'frame', 'page', 'intro', 'done', 'cooked_input', 'prompt_int', 'prompt_ssid'}
    for path in [ROOT / 'bin/t', *sorted((ROOT / 'libexec').glob('*.py'))]:
        source = path.read_text()
        tree = ast.parse(source)
        class Visit(ast.NodeVisitor):
            def __init__(self):
                self.scope = []
            def visit_FunctionDef(self, node):
                self.scope.append(node.name)
                self.generic_visit(node)
                self.scope.pop()
            visit_AsyncFunctionDef = visit_FunctionDef
            def visit_ClassDef(self, node):
                self.scope.append(node.name)
                self.generic_visit(node)
                self.scope.pop()
            def visit_Call(self, node):
                if isinstance(node.func, ast.Attribute) and node.func.attr in methods:
                    receiver = ast.unparse(node.func.value)
                    if any(word in receiver.lower() for word in ('ui', 'rail')):
                        title = next((arg.value for arg in node.args if isinstance(arg, ast.Constant)
                                      and isinstance(arg.value, str)), '(dynamic title)')
                        sites.append(dict(path=str(path.relative_to(ROOT)), line=node.lineno,
                            owner='.'.join(self.scope), primitive=node.func.attr, title=title[:160],
                            disposition='Trace to command and add rendered scenario; shared helper call is not visual proof'))
                self.generic_visit(node)
        Visit().visit(tree)
    for path in [ROOT / 'bin/t', *sorted((ROOT / 'libexec').glob('*.py')),
                 *sorted((ROOT / 'zsh').glob('*.zsh')), ROOT / 'ui/fzf.sh', ROOT / 't.plugin.zsh']:
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r'\\(?:033|x1b|e)\[[^\n]*?m|--color[=\s]', line):
                literals.append(dict(path=str(path.relative_to(ROOT)), line=number, source=line.strip()[:220],
                    disposition='Review candidate: distinguish SGR styling from control handling and external options'))
    return dict(schema_version=1, issue='https://github.com/agenthangar/t/issues/404',
        contract_sha256=hashlib.sha256(raw).hexdigest(),
        method='Static contract and AST discovery, not an executed screen audit. Dynamic titles and indirect/custom renderers require manual tracing.',
        counts=dict(commands=len(contract['commands']), modes=len(surfaces),
                    rendering_sites=len(sites), styling_candidates=len(literals),
                    renderers=dict(Counter(s['renderer'] for s in surfaces))),
        surfaces=surfaces, rendering_sites=sites, styling_candidates=literals)


if __name__ == '__main__':
    data = build()
    (HERE / 'inventory.json').write_text(json.dumps(data, indent=2) + '\n')
    (HERE / 'inventory.js').write_text('window.T_AUDIT = ' + json.dumps(data).replace('<', '\\u003c') + ';\n')
    print(json.dumps(data['counts'], indent=2))
