"""Serve the rnnr design reference on loopback with verified setup and optional remote CLI installation."""
import argparse
import ipaddress
import json
import mimetypes
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
VERIFY = '/design-preview/setup-verify'
SSH_OPTIONS = ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5',
               '-o', 'StrictHostKeyChecking=yes', '-o', 'UpdateHostKeys=no',
               '-o', 'ForwardAgent=no', '-o', 'ForwardX11=no', '-o', 'PermitLocalCommand=no',
               '-o', 'ClearAllForwardings=yes', '-o', 'ControlPath=none']


class CheckError(ValueError):
    pass


def run(args, timeout=12, env=None, input_text=None):
    try:
        stdin = subprocess.DEVNULL if input_text is None else None
        return subprocess.run(args, cwd='/', stdin=stdin, input=input_text, capture_output=True,
                              text=True, errors='replace', timeout=timeout, env=env, check=False)
    except subprocess.TimeoutExpired as exc:
        raise CheckError('Verification timed out. Check the target and retry.') from exc
    except OSError as exc:
        raise CheckError('The verification tool is unavailable on this Mac.') from exc


def valid_host(host):
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return len(host) <= 253 and all(
            re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9])?', label)
            for label in host.rstrip('.').split('.'))


def check_host(target):
    user, at, host = target.rpartition('@')
    if (not valid_host(host) or (at and not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', user))):
        raise CheckError('Enter an SSH hostname or user@host.')
    # Keep the repository's remote login-shell contract. Never interpolate input in this command.
    probe = ('if (( $+commands[rn] )); then print -r -- RNNR_VERSION_OUTPUT; command rn --version; '
             'elif whence rn >/dev/null 2>&1; then exit 1; '
             'else print -r -- RNNR_CLI_MISSING; exit 42; fi')
    result = run(['ssh', '-T', *SSH_OPTIONS, '--', target, 'zsh -lic ' + shlex.quote(probe)])
    if result.returncode == 255:
        raise CheckError('SSH login failed. Check the hostname, access and trusted host key.')
    if result.returncode == 42 and 'RNNR_CLI_MISSING' in result.stdout.splitlines():
        return {'value': target, 'missing': True}
    _, marker, output = result.stdout.rpartition('RNNR_VERSION_OUTPUT\n')
    if result.returncode or not marker or not re.match(r'^(?:t|rn|rnnr) v?\d+\.\d+\.\d+\b', output):
        raise CheckError('SSH connected, but rnnr could not run. Check rn on the host.')
    return {'value': target}


def install_host(target):
    # The POST may be retried or called directly. Check again immediately before
    # modifying this account, and only act on the explicit absent-CLI result.
    checked = check_host(target)
    if not checked.get('missing'):
        return checked
    installer = Path(__file__).with_name('install-release.py').read_text()
    command = "zsh -lic 'command python3 - --rn-only'"
    result = run(['ssh', '-T', *SSH_OPTIONS, '--', target, command],
                 input_text=installer, timeout=150)
    if result.returncode:
        reason = next((line.removeprefix('t release install: ') for line in result.stderr.splitlines()
                       if line.startswith('t release install: ')), '')
        if reason:
            raise CheckError('Install failed. ' + reason[:240])
        raise CheckError('Remote install failed. Check Python 3, GitHub access and account permissions.')
    verified = check_host(target)
    if verified.get('missing'):
        raise CheckError('Installed the runtime, but rn is unavailable in a fresh SSH login. Check the remote PATH.')
    return verified


def git_env():
    env = {k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never', GIT_OPTIONAL_LOCKS='0')
    return env


def checkout_root(value):
    path = Path(value).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise CheckError('Enter the full path to an existing Git checkout.')
    root = path.resolve()
    if (root / '.git').exists():
        git = run(['git', '-C', str(root), 'rev-parse', '--is-inside-work-tree', '--show-toplevel'],
                  env=git_env())
        lines = git.stdout.rstrip('\n').split('\n', 1)
        if git.returncode == 0 and len(lines) == 2 and lines[0] == 'true' and Path(lines[1]).resolve() == root:
            return str(root)
    raise CheckError('Choose the root folder of a Git checkout.')


def remote_repo(url):
    # Restrict the transport and remote path before passing them to Git.
    scp = re.fullmatch(r'([A-Za-z0-9_][\w.-]*)@([A-Za-z0-9.-]+):([\w./~%-]+)', url, re.ASCII)
    if scp:
        valid = valid_host(scp[2]) and not scp[3].startswith('-')
    else:
        try:
            parsed = urlsplit(url)
            valid = (parsed.scheme in ('https', 'ssh') and valid_host(parsed.hostname or '')
                     and parsed.password is None and not parsed.query and not parsed.fragment
                     and (parsed.username is None or (parsed.scheme == 'ssh' and
                          re.fullmatch(r'[A-Za-z0-9_][\w.-]*', parsed.username, re.ASCII)))
                     and re.fullmatch(r'/[\w./~%-]+', parsed.path, re.ASCII))
            # urllib validates the port when this property is read.
            _ = parsed.port
        except ValueError:
            valid = False
    if not valid:
        raise CheckError('Enter an HTTPS or SSH Git repository URL.')
    env = git_env()
    env.update(GIT_ALLOW_PROTOCOL='https:ssh', GIT_SSH_COMMAND=shlex.join(['ssh', *SSH_OPTIONS]))
    result = run(['git', 'ls-remote', '--', url, 'HEAD'], env=env, timeout=15)
    if result.returncode:
        raise CheckError('Git could not access this repository. Check the URL and your access.')
    return {'value': url}


def pick_directory():
    if sys.platform != 'darwin':
        raise CheckError('Enter a checkout path. The folder picker requires macOS.')
    result = run(['/usr/bin/osascript', '-e', 'POSIX path of (choose folder)'], timeout=180)
    if result.returncode:
        if '(-128)' in result.stderr:
            return None
        raise CheckError('The folder picker could not open.')
    return Path(result.stdout.rstrip('\n')).resolve()


def verify(operation, value):
    if not isinstance(value, str) or len(value) > 4096 or any(not ch.isprintable() for ch in value):
        raise CheckError('Enter a valid target.')
    codex_actions = {'codex-detect': 'detect', 'codex-connect': 'connect',
                     'codex-install': 'install', 'codex-migrate': 'migrate'}
    if isinstance(operation, str) and operation in codex_actions and not value:
        helper = ROOT / 'apps/rnnr/integration.py'
        if not helper.is_file():
            helper = Path(__file__).with_name('integration.py')
        runtime = Path('/Applications/rnnr.app/Contents/Resources/backend/bin/rn')
        if operation != 'codex-detect' and not os.access(runtime, os.X_OK):
            raise CheckError('Install the rnnr app to connect Codex on this Mac.')
        result = run([sys.executable, str(helper), 'codex', codex_actions[operation], str(runtime)],
                     timeout=280 if operation == 'codex-install' else 45)
        if result.returncode:
            raise CheckError('Codex setup could not finish. Check again.')
        return {'state': json.loads(result.stdout)}
    if operation == 'host':
        return check_host(value)
    if operation == 'install-host':
        return install_host(value)
    if operation == 'remote':
        return remote_repo(value)
    if operation == 'local':
        return {'value': checkout_root(value)}
    if operation not in ('pick', 'discover', 'folder') or (value and operation != 'folder'):
        raise CheckError('Unknown verification request.')
    folder = Path(value).expanduser() if value else pick_directory()
    if folder is None:
        return {'cancelled': True}
    if not folder.is_absolute() or not folder.is_dir():
        raise CheckError('Enter the full path to an existing folder.')
    folder = folder.resolve()
    if operation == 'pick' or (operation == 'folder' and (folder / '.git').exists()):
        return {'value': checkout_root(folder)}
    found = []
    for count, (current, directories, files) in enumerate(os.walk(folder, followlinks=False)):
        if count >= 5000:
            raise CheckError('Choose a smaller folder to finish discovery.')
        if '.git' in directories or '.git' in files:
            try:
                found.append(checkout_root(current))
                directories.clear()
                continue
            except CheckError:
                pass
        directories[:] = [d for d in directories if not d.startswith('.') and d not in ('node_modules', 'vendor')]
    return {'folder': str(folder), 'paths': sorted(found)}


def verification_post(handler):
    address = '127.0.0.1:' + str(handler.server.server_port)
    if (handler.headers.get('Host') != address or handler.headers.get('Origin') != 'http://' + address
            or handler.headers.get('Sec-Fetch-Site') != 'same-origin'
            or handler.headers.get_content_type() != 'application/json'):
        handler.send_error(403)
        return
    try:
        length = int(handler.headers.get('Content-Length', '0'))
        if not 0 < length <= 8192:
            raise CheckError('Invalid verification request.')
        request = json.loads(handler.rfile.read(length))
        if not isinstance(request, dict):
            raise CheckError('Invalid verification request.')
        result = verify(request.get('operation'), request.get('value', ''))
        status = 200
    except (ValueError, OSError, RuntimeError) as exc:
        result = {'error': str(exc) if isinstance(exc, CheckError) else 'Verification could not finish.'}
        status = 422
    data = json.dumps(result).encode()
    handler.send_response(status)
    handler.send_header('Content-Type', 'application/json')
    handler.send_header('Cache-Control', 'no-store')
    handler.send_header('Content-Length', str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


class PreviewHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path == VERIFY:
            verification_post(self)
        else:
            self.send_error(404)

    def do_GET(self):
        if self.headers.get('Host') != f'127.0.0.1:{self.server.server_port}':
            self.send_error(403)
            return
        path = (ROOT / urlsplit(self.path).path.lstrip('/')).resolve()
        if not ((path.is_relative_to(ROOT / 'design-preview') or path == ROOT / 'apps/rnnr/Resources/fox-31.png')
                and path.suffix in ('.html','.css','.js','.png','.svg','.json') and path.is_file()):
            self.send_error(404)
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', mimetypes.guess_type(path)[0] or 'application/octet-stream')
        self.send_header('Content-Security-Policy', "frame-ancestors 'self'")
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8000)
    args = parser.parse_args()
    ThreadingHTTPServer(('127.0.0.1', args.port), PreviewHandler).serve_forever()
