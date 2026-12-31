#!/bin/bash
# EC2 macOS Init: Sequoia, Intel and Apple silicon.
set -Eeuo pipefail
umask 022
export PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME=/var/root
exec >>/var/log/t-runner.log 2>&1
trap '/opt/t-runner/report bootstrap "$LINENO" "$?" || :; shutdown -h now' ERR
# macOS bash 3.2 ignores a failed [[ ]] or (( )) under set -e: end each with || false.
slots='@SLOTS@' idle='@IDLE@' region='@REGION@' pool='@POOL@' key='@PUBLIC_KEY@'
int='^[1-9][0-9]{0,4}$' place='^[a-z]{2}-[a-z]+-[0-9]$' name='^t-runners-(mac-)?[0-9a-f]{16}$'
ed25519='^ssh-ed25519 [A-Za-z0-9+/]{68}$'
[[ $slots =~ $int && $idle =~ $int && $region =~ $place && $pool =~ $name && $key =~ $ed25519 ]] || false
(( slots <= 64 && idle >= 60 )) || false
install -d -m 0755 /opt/t-runner /var/db/t-runner /etc/t-runners
job() { # LABEL PATH EXTRA-XML ARG...: a root launchd job that starts when loaded
  local label=$1 path=$2 extra=$3 args='' arg
  shift 3
  for arg; do args+="<string>$arg</string>"; done
  printf '<?xml version="1.0"?><plist version="1.0"><dict><key>Label</key><string>%s</string>%s<key>RunAtLoad</key><true/><key>StandardErrorPath</key><string>/var/log/t-runner.log</string><key>ProgramArguments</key><array>%s</array></dict></plist>\n' \
    "$label" "$extra" "$args" >"$path"
  plutil -lint -s "$path"
}
# Power off if this bootstrap, or readiness on a later boot, stalls.
job t-runner.guard /Library/LaunchDaemons/t-runner.guard.plist '' /bin/sh -c 'sleep 2400; /sbin/shutdown -h now'
launchctl bootstrap system /Library/LaunchDaemons/t-runner.guard.plist
# Check the AMI's CLI before downloading the toolchain. launchd has a different PATH.
aws=$(PATH=/usr/local/bin:/opt/homebrew/bin:/usr/local/aws-cli/v2/current/bin command -v aws)
"$aws" --version
ln -s "$aws" /opt/t-runner/aws
# Keep a bounded diagnostic after disk deletion. Never send log contents.
cat >/opt/t-runner/report <<'REPORT'
#!/bin/bash
[ ! -f /var/db/t-runner/published ] || exit 0
url=http://169.254.169.254/latest
t=$(curl -fsS -m5 -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' "$url/api/token") || exit 1
id=$(curl -fsS -m5 -H "X-aws-ec2-metadata-token: $t" "$url/meta-data/instance-id") || exit 1
AWS_MAX_ATTEMPTS=1 /opt/t-runner/aws ssm put-parameter --region @REGION@ --name /@POOL@/ready \
  --type String --overwrite --value "$id failed $1:$2:$3" --cli-connect-timeout 5 --cli-read-timeout 5
REPORT
chmod 0700 /opt/t-runner/report

# Only tjob, only the pinned key, only while this boot's admission gate is open.
printf '%s\n' "$key" >/etc/t-runners/authorized_keys
cat >/etc/ssh/sshd_config.d/000-t-runners.conf <<'SSHD'
AllowUsers tjob
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
DisableForwarding yes
PermitTunnel no
AuthorizedKeysFile none
AuthorizedKeysCommand /opt/t-runner/gate keys %u
AuthorizedKeysCommandUser nobody
SetEnv PATH=/opt/t-runner/python/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
SSHD
rm -f /etc/ssh/ssh_host_ed25519_key /etc/ssh/ssh_host_ed25519_key.pub
ssh-keygen -q -t ed25519 -N '' -C '' -f /etc/ssh/ssh_host_ed25519_key
uid=$(dscl . -list /Users UniqueID | awk '{u[$2]} END {for (i = 600; i in u; i++); print i}')
u() { dscl . -create /Users/tjob "$@"; }
u; u UniqueID "$uid"; u PrimaryGroupID 20; u UserShell /bin/zsh; u NFSHomeDirectory /Users/tjob
u RealName tjob; u Password '*'
dscacheutil -flushcache
install -d -o "$uid" -g 20 -m 0700 /Users/tjob
[[ " $(id -Gn tjob) " != *' admin '* ]] || false

# Pinned upstream builds. Homebrew no longer builds Intel bottles.
w=$(mktemp -d /private/var/tmp/t-runner.XXXXXX)
cpus=$(sysctl -n hw.ncpu)
case $(uname -m) in
  arm64) a=arm64 b=aarch64 o=arm64
    py=608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255
    fz=ada808c7401b9949ce8842274ac16a6b6193fd32dcada396884a6a9a89e5985a
    sc=c014f7e5f766d68c9ce6f2cd322f8c2b7e531dc7ad7f008b30ec76b6d606a307
    rg=5a145656d5067144001bfce6648767fd3254599aa736f1ffdb7fb907760b8ca1
    oc=f24bb17c7176a9064827b5098d953583aed4df89b01432ae99abfe3e6068e5ca
    nd=3c50870c74752340f1413be9b5005f1b1d71dbbe8e1a890a9425568614a75b5b ;;
  x86_64) a=amd64 b=x86_64 o=x64
    py=c6383b7e07bfda82bde259e716b1a66b57e794601bc883c4a60a14d5685fa995
    fz=aca6cab692e6c069e724a43070a448e18586c7c0fdd1139f6d487ec1680599ed
    sc=5d7d970bb3b1f4bbc085bb832931732628969873df9e13678cd0204ab540fc65
    rg=aa9183b0e0bfac03c5818895ad18b75001c402d230063898abfe5a58cd413caa
    oc=efc0f085c91830c1de26c9022b1e0f4e620695a66f0ff4dc6070afa0236d14a2
    nd=c31d8e8e0312aa534472f9bbc08745cc00df11ec32038a29a52c34a486478741 ;;
  *) false ;;
esac
get() { # URL SHA256: a verified download at $w/pkg
  curl -fsSL --retry 3 --connect-timeout 20 --max-time 900 -o "$w/pkg" "$1"
  echo "$2  $w/pkg" | shasum -a 256 -c - >/dev/null
}
untar() { tar -xzf "$w/pkg" --no-same-owner "$@"; }
gh=https://github.com
get "$gh/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.12.16%2B20261215-$b-apple-darwin-install_only_stripped.tar.gz" "$py"
untar -C /opt/t-runner
chmod -R go-w /opt/t-runner/python
mkdir -p /usr/local/bin
get "$gh/junegunn/fzf/releases/download/v0.74.5/fzf-0.74.5-darwin_$a.tar.gz" "$fz"
untar -C /usr/local/bin fzf
get "$gh/koalaman/shellcheck/releases/download/v0.12.0/shellcheck-v0.12.0.darwin.$b.tar.gz" "$sc"
untar -C /usr/local/bin --strip-components 1 shellcheck-v0.12.0/shellcheck
get "$gh/BurntSushi/ripgrep/releases/download/16.0.0/ripgrep-16.0.0-$b-apple-darwin.tar.gz" "$rg"
untar -C /usr/local/bin --strip-components 1 "ripgrep-16.0.0-$b-apple-darwin/rg"
# Native OpenCode V2 and Node for the assignment tests. OpenCode searches with rg.
get "$gh/anomalyco/opencode/releases/download/v2.5.1/opencode-darwin-$o.zip" "$oc"
unzip -q -o "$w/pkg" opencode -d /usr/local/bin
get "https://nodejs.org/dist/v22.24.0/node-v22.24.0-darwin-$o.tar.gz" "$nd"
install -d /opt/t-runner/node
untar -C /opt/t-runner/node --strip-components 1
ln -sf /opt/t-runner/node/bin/node /opt/t-runner/node/bin/npm /opt/t-runner/node/bin/npx /usr/local/bin/
# tmux requires utf8proc on macOS. Link both libraries statically.
src() { get "$@"; rm -rf "$w/src"; mkdir "$w/src"; untar -C "$w/src" --strip-components 1; cd "$w/src"; }
t=/opt/t-runner/tmux
src "$gh/libevent/libevent/releases/download/release-2.1.13-stable/libevent-2.1.13-stable.tar.gz" \
  f7e9383b8c0baa81b687e5b5eecc01beefaf1b19b64151d95ed61647fe7a315c
./configure -q --prefix="$t" --disable-shared --disable-openssl --disable-samples --disable-libevent-regress
make -s -j"$cpus" install
src "$gh/JuliaStrings/utf8proc/releases/download/v2.12.0/utf8proc-2.12.0.tar.gz" \
  a393fbef160835fb315bc3e91ba8d86f7a73a7cec9e6198b6c60b848b498bfeb
make -s -j"$cpus" install prefix="$t"
rm -f "$t"/lib/libutf8proc*.dylib
src "$gh/tmux/tmux/releases/download/3.8b/tmux-3.8b.tar.gz" \
  689bbbcd98b9c70fdca7b40227548ee4d55bf158899a29e9002bdbe011e10e88
./configure -q --prefix="$t" --disable-jemalloc CPPFLAGS="-I$t/include" LDFLAGS="-L$t/lib"
make -s -j"$cpus" install
cd /
ln -sf "$t/bin/tmux" /usr/local/bin/tmux

runner=/Users/tjob/.local/share/t/runners
sudo -u tjob -H mkdir -p "$runner"
sudo -u tjob -H /opt/t-runner/python/bin/python3 -m venv "$runner/venv"
sudo -u tjob -H "$runner/venv/bin/pip" install -q --disable-pip-version-check --no-cache-dir \
  'pytest==9.2.0' 'pytest-cov>=5,<7'
echo "{\"capacity\":$slots,\"cache_bytes\":0,\"source_bytes\":0}" >"$runner/limits.json"
# macOS path_helper moves /usr/bin ahead of sshd's PATH during zsh -lic.
cat >/Users/tjob/.zprofile <<'PROFILE'
export PATH=/opt/t-runner/python/bin:$PATH
PROFILE
sudo -u tjob -H /bin/zsh -lic '[[ $(whence -p python3) == /opt/t-runner/python/bin/python3 ]]'
# Check the toolchain as a job sees it, including the macOS network sandbox.
home=$(sudo -u tjob mktemp -d /private/tmp/t-runner.XXXXXX)
check() { sudo -u tjob env -i HOME="$home" PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin "$@"; }
[[ $(check fzf --version) == 0.74.5* && $(check opencode --version) == *2.5.1* ]] || false
[[ $(check node --version) == v22.24.0 ]] || false
check npm --version
check git --version; check cc --version; check tmux -V; check shellcheck --version; check rg --version
check zsh -fc 'print -r zsh'
check "$runner/venv/bin/python" -c 'import pytest, pytest_cov'
check sandbox-exec -p '(version 1)(allow default)(deny network*)' /opt/t-runner/python/bin/python3 -Ic \
  'import errno, socket; raise SystemExit(socket.socket().connect_ex(("192.0.2.1", 443)) != errno.EPERM)'
rm -rf "$home" "$w"

cat >/opt/t-runner/gate <<'PY'
#!/opt/t-runner/python/bin/python3 -IS
"""Root-owned SSH gate and idle clock."""
import json
import math
import os
import pwd
import subprocess
import sys
import time
import urllib.request

STATE, KEY = '/var/db/t-runner', '/etc/t-runners/authorized_keys'
IMDS = 'http://169.254.169.254/latest/'
IDLE, DAY, HOUR = @IDLE@, 86400, 3600
# launchd starts Apple's per-user agents (cfprefsd, distnoted, ...) for any
# account that runs a command. They outlive the session and are not work.
AGENTS = ('/System/', '/usr/libexec/', '/usr/sbin/')


def run(*args):
    return subprocess.run(args, capture_output=True, text=True, check=True, timeout=30).stdout


def boot():
    return run('/usr/sbin/sysctl', '-n', 'kern.bootsessionuuid').strip()


def processes():
    rows = [line.split(None, 2) for line in run('/bin/ps', '-axo', 'uid=,ppid=,comm=').splitlines()]
    return [(int(row[0]), int(row[1]), row[2] if len(row) > 2 else '') for row in rows if row]


def busy(rows, uid):
    # launchd starts sshd per connection.
    return any(os.path.basename(command).startswith('sshd')
               or user == uid and not (parent == 1 and command.startswith(AGENTS))
               for user, parent, command in rows)


def admitted(state, ident):
    try:
        with open(os.path.join(state, 'admit')) as stream:
            return stream.read().strip() == ident
    except FileNotFoundError:
        return False


def write(path, text, mode=0o600):
    with open(path + '.new', 'w') as stream:
        stream.write(text)
    os.chmod(path + '.new', mode)
    os.replace(path + '.new', path)


def admit(state, ident):
    write(os.path.join(state, 'admit'), ident, 0o644)


def close(state):
    try:
        os.unlink(os.path.join(state, 'admit'))
    except FileNotFoundError:
        pass


def keys(user, state, ident, path=KEY):
    if user != 'tjob' or not admitted(state, ident):
        return ''
    with open(path) as stream:
        return stream.read()


def release_after():
    """The Dedicated Host release time (Unix seconds) the dispatcher tags."""
    imds = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    token = imds.open(urllib.request.Request(IMDS + 'api/token', method='PUT', headers={
        'X-aws-ec2-metadata-token-ttl-seconds': '60'}), timeout=2).read().decode()
    return imds.open(urllib.request.Request(IMDS + 'meta-data/tags/instance/RunnerReleaseAfter', headers={
        'X-aws-ec2-metadata-token': token}), timeout=2).read().decode()


def released(release, first, wall):
    # The dispatcher launches only onto a host allocated less than a day ago,
    # so a genuine threshold falls within a day after launch (first boot).
    try:
        text = release()
    except (OSError, ValueError):
        return False
    return (text.isascii() and text.isdigit() and len(text) <= 12
            and first - HOUR < int(text) <= first + DAY + HOUR and wall >= int(text))


def tick(state, now, wall, ident, rows, uid, stop, release):
    """Wait for the release tag or one day of uptime, then require idle."""
    path = os.path.join(state, 'idle.json')
    try:
        with open(path) as stream:
            last = json.load(stream)
        clock, alive, active, first = (float(last[k]) for k in ('clock', 'alive', 'active', 'first'))
        if not all(map(math.isfinite, (clock, alive, active, first))):
            raise ValueError(path)
    except (OSError, ValueError, TypeError, KeyError):
        # Unknown history: count from this boot.
        last, clock, alive, active, first = {}, 0, 0, now, wall - now
    same = last.get('boot') == ident
    alive += max(0, now - clock) if same else now
    if not same or busy(rows(), uid):
        active = now
    if now - active < IDLE or alive < DAY and not released(release, first, wall):
        write(path, json.dumps(dict(boot=ident, clock=now, alive=alive, active=active, first=first)))
        return 'wait'
    # Refuse new sessions, then check again. A session that authenticated
    # before the gate closed still has an sshd process.
    was = admitted(state, ident)
    close(state)
    if busy(rows(), uid):
        write(path, json.dumps(dict(boot=ident, clock=now, alive=alive, active=now, first=first)))
        if was:
            admit(state, ident)
        return 'busy'
    stop()
    return 'stop'


if __name__ == '__main__':
    action, *args = sys.argv[1:] or ['']
    if action == 'keys' and len(args) == 1:
        sys.stdout.write(keys(args[0], STATE, boot()))
    elif action == 'open' and not args:
        admit(STATE, boot())
    elif action == 'tick' and not args:
        tick(STATE, time.monotonic(), time.time(), boot(), processes, pwd.getpwnam('tjob').pw_uid,
             lambda: run('/sbin/shutdown', '-h', 'now'), release_after)
    else:
        sys.exit('usage: gate keys USER | open | tick')
PY
cat >/opt/t-runner/ready <<'READY'
#!/bin/bash
# Verify this boot before admitting tjob. Publish once per instance.
set -Eeuo pipefail
umask 022
export PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME=/var/root
trap '/opt/t-runner/report ready "$LINENO" "$?" || :; shutdown -h now' ERR
[ -f /var/db/t-runner/installed ]
imds=http://169.254.169.254/latest
token() { curl -fsS --max-time 5 -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' "$imds/api/token"; }
for _ in $(seq 60); do token >/dev/null && break; sleep 5; done
pfctl -E
pfctl -f /opt/t-runner/pf.conf
token >/dev/null
if sudo -u tjob curl -fsS --max-time 5 -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' "$imds/api/token" >/dev/null; then
  false
fi
conf=/etc/ssh/sshd_config.d/000-t-runners.conf
sshd -t
# Session Manager tunnels to Remote Login on port 22.
launchctl print system/com.openssh.sshd >/dev/null
# OpenSSH versions differ in keyword case and may omit AuthorizedKeysFile none.
# Preserve case-sensitive usernames, paths and command arguments.
cfg=$(sshd -T -C user=tjob,host=localhost,addr=127.0.0.1 |
  awk '{print tolower($1) substr($0,length($1)+1)}' | grep -vx 'authorizedkeysfile none')
if grep -q '^authorizedkeysfile ' <<<"$cfg"; then false; fi
while read -r name value; do
  [ "$name" = AuthorizedKeysFile ] || grep -qxF "$(tr '[:upper:]' '[:lower:]' <<<"$name") $value" <<<"$cfg"
done <"$conf"
launchctl print system/t-runner.idle >/dev/null 2>&1 || launchctl bootstrap system /Library/LaunchDaemons/t-runner.idle.plist
guard=system/t-runner.guard
if launchctl print "$guard" >/dev/null 2>&1; then
  launchctl bootout "$guard" || [ "$?" -eq 36 ]
  for i in $(seq 15); do
    launchctl print "$guard" >/dev/null 2>&1 || break
    [ "$i" -lt 15 ]
    sleep 1
  done
fi
/opt/t-runner/gate open
if [ ! -f /var/db/t-runner/published ]; then
  id=$(curl -fsS --max-time 5 -H "X-aws-ec2-metadata-token: $(token)" "$imds/meta-data/instance-id")
  host="$id $(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)"
  re='^i-[0-9a-f]{17} ssh-ed25519 [A-Za-z0-9+/]{68}$'
  [[ $host =~ $re ]] || false
  /opt/t-runner/aws ssm put-parameter --region @REGION@ --name /@POOL@/ready --type String --overwrite \
    --value "$host" --cli-connect-timeout 10 --cli-read-timeout 20 >/dev/null
  touch /var/db/t-runner/published
fi
READY
chmod 0755 /opt/t-runner/gate /opt/t-runner/ready
echo 'block return out quick proto { tcp udp } to { 169.254.169.254 fd00:ec2::254 } user != 0' >/opt/t-runner/pf.conf
job t-runner.idle /Library/LaunchDaemons/t-runner.idle.plist '<key>StartInterval</key><integer>15</integer>' /opt/t-runner/gate tick
job t-runner.ready /Library/LaunchDaemons/t-runner.ready.plist '' /opt/t-runner/ready
touch /var/db/t-runner/installed
exec /opt/t-runner/ready
