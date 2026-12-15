"""Literal full-identity search for the shared model picker; private snapshot only."""
import json
from pathlib import Path
import sys


def search(rows, query):
    needle=query.casefold()
    return '\n'.join(row['line'] for row in rows if needle in (row['model']+' '+row['provider']).casefold())


if __name__=='__main__':
    try:
        path=Path(sys.argv[1])
        if path.stat().st_size > 8*1024*1024:
            raise ValueError('oversized picker snapshot')
        output=search(json.loads(path.read_text()),sys.argv[2])
        sys.stdout.write(output+'\n' if output else '')
    except (OSError,ValueError,KeyError,IndexError,TypeError):
        raise SystemExit(1)
