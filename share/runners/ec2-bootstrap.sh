#!/bin/bash
# Ubuntu 24.04 EC2 user data. Only public configuration belongs here.
set -euo pipefail
umask 022
trap 'echo "Runner bootstrap failed; stopping" >&2; systemctl poweroff --no-block' ERR
cat >/etc/systemd/system/t-runner-guard.service <<'UNIT'
[Service]
Type=oneshot
ExecStart=/usr/bin/systemctl poweroff --no-block
UNIT
cat >/etc/systemd/system/t-runner-guard.timer <<'UNIT'
[Timer]
OnActiveSec=15min
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now t-runner-guard.timer
systemctl disable --now ssh.socket ssh.service
install -d -m 0755 /etc/t-runners /etc/ssh/sshd_config.d
cat >/etc/ssh/sshd_config.d/01-t-runners.conf <<'SSHD'
AllowUsers tjob
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
DisableForwarding yes
PermitTunnel no
AuthorizedKeysFile /etc/t-runners/authorized_keys
SSHD
printf '%s\n' '@PUBLIC_KEY@' >/etc/t-runners/authorized_keys
export DEBIAN_FRONTEND=noninteractive
apt-get -o Acquire::Retries=2 update
apt-get -o Acquire::Retries=2 install -y --no-install-recommends \
  ca-certificates curl gcc libc6-dev lsof git iptables python3-boto3 python3-venv rsync shellcheck tmux zsh
curl -fsSL --retry 2 --max-time 60 https://github.com/junegunn/fzf/releases/download/v0.74.5/fzf-0.74.5-linux_amd64.tar.gz -o /run/fzf.tgz
echo 'd47d7f882972c7d674dbbba998ffa4116e68379616ffac7695d0671e9a722c5f  /run/fzf.tgz' | sha256sum -c -
tar -xzf /run/fzf.tgz -C /usr/local/bin fzf
useradd --create-home --shell /usr/bin/zsh tjob
runner=/home/tjob/.local/share/t/runners
runuser -u tjob -- mkdir -p "$runner"
runuser -u tjob -- python3 -m venv "$runner/venv"
runuser -u tjob -- "$runner/venv/bin/pip" install --disable-pip-version-check --no-cache-dir \
  'pytest==9.2.0' 'pytest-cov>=5,<7'
echo '{"capacity":@SLOTS@,"cache_bytes":0,"source_bytes":0}' > "$runner/limits.json"
cat >/usr/local/sbin/t-runner-idle <<'PY'
#!/usr/bin/python3
"""A root-owned monotonic clock survives a controller/network disconnect."""
from pathlib import Path
import pwd
import subprocess
import time

stamp = Path('/run/t-runner/active')
uid = pwd.getpwnam('tjob').pw_uid
now = int(time.monotonic())

def busy():
    # Includes authentication, uploads, queued helpers and orphan commands.
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            if proc.stat().st_uid == uid:
                return True
        except FileNotFoundError:
            continue
    return False

if busy() or not stamp.exists():
    stamp.write_text(str(now))
elif now - int(stamp.read_text()) >= @IDLE@:
    # Close the entry point before the final check. KillMode=process preserves
    # sessions accepted between the initial scan and the listener stopping.
    subprocess.run(['systemctl', 'stop', 'ssh.socket', 'ssh.service'], check=True)
    if busy():
        stamp.write_text(str(now))
        subprocess.run(['systemctl', 'start', 'ssh.socket'], check=True)
    else:
        subprocess.run(['systemctl', 'poweroff', '--no-block'], check=True)
PY
cat >/usr/local/sbin/t-runner-ready <<'READY'
#!/bin/bash
set -euo pipefail
trap 'systemctl poweroff --no-block' ERR
install -d -m 0700 /run/t-runner
install -d -m 0755 /run/sshd
iptables -I OUTPUT 1 -d 169.254.169.254/32 -m owner ! --uid-owner 0 -j REJECT
sshd -t
systemctl start t-runner-idle.timer
systemctl start ssh.socket
/usr/bin/python3 - <<'PY'
import boto3
from pathlib import Path
import urllib.request as u

base = 'http://169.254.169.254/latest/'
token = u.urlopen(u.Request(base+'api/token', method='PUT',
    headers={'X-aws-ec2-metadata-token-ttl-seconds':'60'}), timeout=5).read().decode()
host = u.urlopen(u.Request(base+'meta-data/instance-id',
    headers={'X-aws-ec2-metadata-token':token}), timeout=5).read().decode()
key = ' '.join(Path('/etc/ssh/ssh_host_ed25519_key.pub').read_text().split()[:2])
boto3.client('ssm', region_name='@REGION@').put_parameter(
    Name='/@POOL@/ready', Type='String', Value=host+' '+key, Overwrite=True)
PY
systemctl stop t-runner-guard.timer
READY
chmod 0755 /usr/local/sbin/t-runner-ready /usr/local/sbin/t-runner-idle
cat >/etc/systemd/system/t-runner-idle.service <<'UNIT'
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/t-runner-idle
UNIT
cat >/etc/systemd/system/t-runner-idle.timer <<'UNIT'
[Timer]
OnActiveSec=1s
OnUnitActiveSec=15s
AccuracySec=1s
UNIT
cat >/etc/systemd/system/t-runner-ready.service <<'UNIT'
[Unit]
Wants=network-online.target
After=network-online.target t-runner-guard.timer
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/t-runner-ready
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now t-runner-ready.service
