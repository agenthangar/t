import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess

ROOT = Path(__file__).resolve().parents[1]
monitor = runpy.run_path(str(ROOT/'libexec/ai_usage.py'))
NOW = 1800000000


def test_usage_layout(tmp_path):
    a = monitor['record'](NOW-50, 'openai', 'one', '/project', (100, 200, 30), None, 2)
    b = monitor['record'](NOW-900, 'openrouter', 'two', '/other', (5, 6, 7), .32)
    snapshot = ([a, b], [(NOW-120, 12), (NOW-5, 10)], [])
    for width in (40, 90):
        lines, keys = monitor['report'](snapshot, NOW, width)
        text = '\n'.join(s for _,s in lines)
        assert all(len(line)<=width for _,line in lines)
        assert all(word in text for word in ('15m','60m','4h','24h','Uncached input','Cached input','Output'))
        tokens, rest = text.split('Cost / USD')
        usd, credits = rest.split('Credits used')
        assert '330' in tokens and '348' in tokens
        assert '$0.32' in usd and ' cr' not in usd and '$' not in credits
        assert '2.00' in credits and '10.00 cr' in credits
        assert keys == [None,a[1],b[1]]
        lines, _ = monitor['report'](snapshot, NOW, width, focus=a[1])
        assert '$0.32' not in str(lines) and 'Observed net use' not in str(lines)
    env = dict(os.environ, HOME=str(tmp_path), XDG_DATA_HOME=str(tmp_path), XDG_STATE_HOME=str(tmp_path),
               CODEX_HOME=str(tmp_path/'codex'), XDG_CONFIG_HOME=str(tmp_path))
    for args in ([], ['--watch'], ['--help']):
        output = subprocess.check_output([ROOT/'bin/ai-usage',*args],env=env,text=True,timeout=15)
        assert ('15m' in output and '24h' in output) and '\x1b' not in output
        if '--help' not in args:
            assert 'No recorded usage' in output


def test_usage_sources(tmp_path):
    stamp = '2026-01-01T00:00:00Z'
    path = tmp_path/'log'
    def write(*rows):
        path.write_text(''.join(json.dumps(dict(timestamp=stamp, **r))+'\n' for r in rows))
    def tokens(n):
        return dict(type='event_msg', payload=dict(type='token_count',
            info=dict(total_token_usage=dict(input_tokens=n, cached_input_tokens=4, output_tokens=3)),
            rate_limits=dict(credits=dict(balance='12.34'))))
    write(dict(type='session_meta',payload=dict(id='one')),tokens(10),tokens(10),tokens(20))
    rows, balances = monitor['transcript'](path,'codex')
    assert balances[-1][1]==12.34
    assert [r[3][:3] for r in rows.values()] == [(6,4,3),(10,0,0)]
    message = dict(type='assistant',sessionId='two',message=dict(id='a',usage=dict(
        input_tokens=7, cache_creation_input_tokens=3, cache_read_input_tokens=6, output_tokens=2)))
    write(message,message)
    rows,_ = monitor['transcript'](path,'claude')
    assert [r[3][:3] for r in rows.values()] == [(10,6,2)]
    db = tmp_path/'opencode.db'
    conn = sqlite3.connect(db)
    conn.execute('create table session_message(session_id,time_created,data)')
    conn.execute('insert into session_message values(?,?,?)',('a',NOW*1000,json.dumps(dict(
        model=dict(providerID='openrouter'),tokens=dict(input=2,output=3,cache=dict(read=4,write=1)),cost=.1))))
    conn.commit()
    conn.close()
    row, = monitor['opencode'](db,NOW)
    assert row[3]==(3,4,3,.1,None)
    for index, seconds in enumerate(monitor['WINDOWS']):
        assert monitor['totals']([row],NOW+seconds)[3][index]==0
        assert monitor['totals']([row],NOW+seconds-1)[3][index]==10


def test_watch_keyboard(tmp_path):
    import fcntl
    import pty
    import select
    import struct
    import termios
    import time
    from datetime import datetime, timezone

    project = tmp_path/'.claude/projects/example'
    project.mkdir(parents=True)
    (project/'usage.jsonl').write_text(json.dumps(dict(timestamp=datetime.now(timezone.utc).isoformat(),
        type='assistant',sessionId='session1',message=dict(id='m',usage=dict(input_tokens=42,output_tokens=1))))+'\n')
    env = dict(os.environ, HOME=str(tmp_path), XDG_DATA_HOME=str(tmp_path), XDG_STATE_HOME=str(tmp_path),
               CODEX_HOME=str(tmp_path/'codex'), XDG_CONFIG_HOME=str(tmp_path), TERM='xterm-256color')
    for key in ('LINES','COLUMNS'):
        env.pop(key,None)
    master, slave = pty.openpty()
    def resize(rows, cols):
        fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',rows,cols,0,0))

    def expect(target):
        out = b''
        deadline = time.monotonic()+10
        while target not in out and time.monotonic()<deadline:
            if select.select([master],[],[],.25)[0]:
                out += os.read(master,65536)
        assert target in out, out[-500:]

    resize(30,96)
    proc = subprocess.Popen([ROOT/'bin/ai-usage','--watch'],stdin=slave,stdout=slave,stderr=slave,env=env)
    try:
        expect(b'Sessions / tokens')
        os.write(master,b'\x1b[B')
        expect(b'> Anthropic session1')
        resize(16,40)
        expect(b'PgUp/Dn')
        os.write(master,b'\x1b[6~')
        expect(b'> Anthropic session1')
        os.write(master,b'p')
        expect(b'No recorded usage')
        os.write(master,b'\x1b')
        expect(b'All providers')
        os.write(master,b'q')
        expect(b"\x1b[?1049l")
        assert proc.wait(timeout=5)==0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        os.close(master)
        os.close(slave)
