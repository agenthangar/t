#!/usr/bin/env bash
# Smoke-test the built or downloaded release in an empty environment.
set -euo pipefail
out="$(cd "$1" && pwd -P)"
tag=${2:?pass the prerelease tag}
baseline=${3:?pass the stable baseline commit}
home=$(mktemp -d)
cache_started=0
cleanup() {
    if [ "$cache_started" = 1 ]; then
        sandbox "$beta" agent background stop cache || true
    fi
    rm -rf "$home"
}
trap cleanup EXIT
sandbox() {
    env -i PATH="$PATH" HOME="$home" ZDOTDIR="$home" TERM=dumb SHELL=/bin/zsh \
        skip_global_compinit=1 TMUX_TMPDIR="$home/stable" CI=1 "$@"
}
(
    cd "$out"
    shasum -a 256 --check SHA256SUMS
)
mkdir "$home/bin" "$home/stable"
printf 'stable t\n' > "$home/bin/t"
printf '# account startup\n' > "$home/.zshrc"
installer="$out/install-beta.py"
beta="$home/.local/share/t-beta/bin/t-beta"
sandbox python3 "$installer" --archive "$out/t-beta.tar.gz"
version=$(sandbox "$beta" --version)
test "${version%%$'\n'*}" = "t $tag"
test "$(sandbox "$beta" version)" = "$version"
sandbox "$beta" --help | grep 'USAGE' >/dev/null
sandbox "$beta" repo list
git init -q "$home/config/t"
sandbox "$beta" config setup --dry-run > "$home/proposals"
grep -F 'DEV_REPOS[t]' "$home/proposals" >/dev/null
test ! -e "$home/.config/t/local.zsh"
sandbox "$beta" workflow list
sandbox "$beta" workflow list --tool opencode --json > "$home/opencode.json"
sandbox python3 -c 'import json,sys; assert "opencode_inference" not in json.load(open(sys.argv[1]))["workflow"]' "$home/opencode.json"
sandbox "$beta" help workflow open | grep -F 't workflow open standard inference --tool opencode' >/dev/null
sandbox "$beta" __opencode-inference </dev/null | grep '^T-OPENCODE-1 ' >/dev/null
sandbox "$beta" models usage --json > "$home/models.json"
sandbox python3 -c 'import json,sys; assert isinstance(json.load(open(sys.argv[1]))["models"], list)' "$home/models.json"
cache_started=1
sandbox "$beta" agent background start cache
sandbox "$beta" agent background status cache | grep 'Running' >/dev/null
sandbox "$beta" mcp --call list_sessions '{}' > "$home/list.json"
sandbox python3 -c 'import json,sys; row=json.load(open(sys.argv[1])); assert not row["freshness"].get("unavailable") and not row["sessions"]' "$home/list.json"
sandbox "$beta" agent background stop cache
cache_started=0
sandbox "$beta" agent background status cache | grep 'Stopped' >/dev/null
sandbox python3 "$installer" --rollback
test ! -L "$beta"
test ! -e "$beta"
test "$(cat "$home/bin/t")" = "stable t"
test "$(cat "$home/.zshrc")" = "# account startup"
printf 'Verified installation, read-only commands and rollback for %s\n' "$tag"

python3 "$(dirname "$0")/check_beta_session.py" "$out" "$tag" "$baseline"
