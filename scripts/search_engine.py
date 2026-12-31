#!/usr/bin/env python3
"""Static-catalogue search engine: exact lookups + tuned SQLite FTS5 index.

Builds a read-optimised SQLite database from the published search-index.json
and search-exact.json artifacts. Exact record IDs and DOIs use dedicated
primary-key tables; text queries use FTS5 with BM25 weighting over title,
headings and body.
"""
from __future__ import annotations
import argparse, json, os, re, sqlite3, sys, time
from pathlib import Path

TOKEN_RE = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.:/-]*')
DOI_RE = re.compile(r'^10\.\d{4,9}/\S+$')


def build_db(index_path: Path, exact_path: Path | None, db_path: Path):
    t0 = time.perf_counter()
    data = json.loads(Path(index_path).read_text(encoding='utf-8'))
    docs = data.get('docs', [])
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_name(db_path.name + f'.building.{os.getpid()}')
    try: tmp_path.unlink()
    except FileNotFoundError: pass
    con = sqlite3.connect(tmp_path)
    con.execute('PRAGMA journal_mode=OFF')
    con.execute('PRAGMA synchronous=OFF')
    con.execute('PRAGMA temp_store=MEMORY')
    con.execute('CREATE TABLE docs(id INTEGER PRIMARY KEY, u TEXT NOT NULL, t TEXT, h TEXT, x TEXT)')
    con.execute('CREATE VIRTUAL TABLE fts USING fts5(t, h, x, content="docs", content_rowid="id", tokenize="unicode61")')
    con.execute('CREATE TABLE exact_rec(id TEXT PRIMARY KEY, doc_id INTEGER NOT NULL)')
    con.execute('CREATE TABLE exact_doi(doi TEXT PRIMARY KEY, doc_id INTEGER NOT NULL)')
    rows = []
    by_u = {}
    for i, d in enumerate(docs):
        u = d.get('u', '')
        by_u[u] = i
        rows.append((i, u, d.get('t', ''), ' '.join(d.get('h') or []), d.get('x', '')))
    con.executemany('INSERT INTO docs(id,u,t,h,x) VALUES(?,?,?,?,?)', rows)
    con.execute('INSERT INTO fts(rowid,t,h,x) SELECT id,t,h,x FROM docs')
    if exact_path and Path(exact_path).exists():
        ex = json.loads(Path(exact_path).read_text(encoding='utf-8'))
    else:
        ex = {}
    rec_rows = []
    rec_seen = {}
    for rid, u in (ex.get('records') or {}).items():
        if u in by_u:
            key = str(rid).strip()
            if key in rec_seen and rec_seen[key] != u:
                raise ValueError(f'ambiguous duplicate record id {key!r}: {rec_seen[key]} vs {u}')
            rec_seen[key] = u; rec_rows.append((key, by_u[u]))
    doi_rows = []
    doi_seen = {}
    for doi, u in (ex.get('dois') or {}).items():
        if u in by_u:
            key = str(doi).strip().lower()
            if key in doi_seen and doi_seen[key] != u:
                raise ValueError(f'ambiguous duplicate DOI {key!r}: {doi_seen[key]} vs {u}')
            doi_seen[key] = u; doi_rows.append((key, by_u[u]))
    # fall back to URLs for exact record identifiers when the lookup file is absent
    if not rec_rows:
        for i, d in enumerate(docs):
            m = re.match(r'^/record/([^/]+)/$', d.get('u', ''))
            if m: rec_rows.append((m.group(1), i))
    con.executemany('INSERT OR IGNORE INTO exact_rec(id,doc_id) VALUES(?,?)', rec_rows)
    con.executemany('INSERT OR IGNORE INTO exact_doi(doi,doc_id) VALUES(?,?)', doi_rows)
    con.execute('CREATE INDEX docs_u ON docs(u)')
    con.commit()
    con.execute('INSERT INTO fts(fts) VALUES("optimize")')
    con.commit()
    integ = con.execute('PRAGMA integrity_check').fetchone()
    if not integ or integ[0] != 'ok':
        con.close(); tmp_path.unlink(missing_ok=True)
        raise RuntimeError('search database integrity check failed: ' + repr(integ))
    con.close()
    os.replace(tmp_path, db_path)
    return {'build_seconds': round(time.perf_counter() - t0, 3), 'docs': len(docs),
            'db_bytes': db_path.stat().st_size, 'record_exact': len(rec_rows), 'doi_exact': len(doi_rows)}


def connect(db_path: Path):
    con = sqlite3.connect(f'file:{Path(db_path).resolve()}?mode=ro', uri=True, check_same_thread=False)
    con.execute('PRAGMA mmap_size=1073741824')
    con.execute('PRAGMA cache_size=-131072')
    con.execute('PRAGMA query_only=ON')
    return con


def _fts_expr(q: str, prefix_last=True):
    """Query semantics: unquoted tokens are AND-ed; final unquoted token is
    prefix-matched when >=3 chars. A double-quoted segment is an exact token
    phrase. Punctuation is tokenised by the Unicode61 tokenizer."""
    q = q.strip().lower()
    if not q:
        return ''
    parts = []
    raw = re.findall(r'"([^"]*)"|([^\s]+)', q)
    for i, (phrase, word) in enumerate(raw):
        if phrase:
            toks = TOKEN_RE.findall(phrase)
            if toks:
                parts.append('"' + ' '.join(toks) + '"')
        else:
            toks = TOKEN_RE.findall(word)
            for j, t in enumerate(toks):
                is_last = (i == len(raw) - 1 and j == len(toks) - 1)
                parts.append(f'"{t}"' + ('*' if prefix_last and is_last and len(t) >= 3 else ''))
    return ' AND '.join(parts)


def _rows_to_docs(con, rows):
    if not rows:
        return []
    ids = [r[0] for r in rows]
    placeholders = ','.join('?' * len(ids))
    got = {r[0]: r for r in con.execute(f'SELECT id,u,t,h,x FROM docs WHERE id IN ({placeholders})', ids)}
    out = []
    for r in rows:
        d = got.get(r[0])
        if not d: continue
        out.append({'id': d[0], 'u': d[1], 't': d[2], 'h': json.loads(d[3]) if d[3].startswith('[') else (d[3].split(' || ') if d[3] else []), 'x': d[4] or '', 'score': r[1] if len(r) > 1 else 0})
    return out


def search(con, query: str, limit=50, prefix_last=True):
    q = (query or '').strip()
    if not q:
        return []
    ql = q.lower()
    row = None
    if re.fullmatch(r'\d+', ql):
        row = con.execute('SELECT d.id,d.u,d.t,d.h,d.x FROM exact_rec e JOIN docs d ON d.id=e.doc_id WHERE e.id=?', (ql,)).fetchone()
        if row:
            return [{'id': row[0], 'u': row[1], 't': row[2], 'h': json.loads(row[3]) if row[3].startswith('[') else (row[3].split(' || ') if row[3] else []), 'x': row[4] or '', 'score': 1.0}]
    if DOI_RE.match(ql):
        row = con.execute('SELECT d.id,d.u,d.t,d.h,d.x FROM exact_doi e JOIN docs d ON d.id=e.doc_id WHERE e.doi=?', (ql,)).fetchone()
        if row:
            return [{'id': row[0], 'u': row[1], 't': row[2], 'h': json.loads(row[3]) if row[3].startswith('[') else (row[3].split(' || ') if row[3] else []), 'x': row[4] or '', 'score': 1.0}]
    expr = _fts_expr(ql, prefix_last=prefix_last)
    if not expr:
        return []
    try:
        rows = con.execute('SELECT fts.rowid, bm25(fts, 8.0, 4.0, 1.0) AS score, d.u FROM fts JOIN docs d ON d.id=fts.rowid WHERE fts MATCH ? ORDER BY score, d.u LIMIT ?', (expr, limit)).fetchall()
    except sqlite3.OperationalError:
        return []
    # BM25 returns smaller (more negative) values for stronger matches; keep that order.
    out = _rows_to_docs(con, rows)
    for o in out:
        o['score'] = float(o.get('score') or 0)
    return out


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('build')
    b.add_argument('--index', required=True); b.add_argument('--exact', default=''); b.add_argument('--db', required=True)
    s = sub.add_parser('query')
    s.add_argument('--db', required=True); s.add_argument('--query', required=True); s.add_argument('--limit', type=int, default=10)
    a = ap.parse_args()
    if a.cmd == 'build':
        print(json.dumps(build_db(Path(a.index), Path(a.exact) if a.exact else None, Path(a.db)), indent=1))
    else:
        con = connect(Path(a.db))
        rows = search(con, a.query, a.limit)
        print(json.dumps(rows, indent=1)[:4000]); con.close()


if __name__ == '__main__':
    main()

class NativeSearch:
    """Thin ctypes wrapper over the compiled read-only search helper."""
    def __init__(self, lib_path: Path):
        import ctypes
        self.lib = ctypes.CDLL(str(lib_path))
        self.lib.search_open.argtypes = [ctypes.c_char_p]
        self.lib.search_open.restype = ctypes.c_void_p
        self.lib.search_close.argtypes = [ctypes.c_void_p]
        self.lib.search_query.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        self.lib.search_query.restype = ctypes.c_int
        self.db_path = None
    def open(self):
        h = self.lib.search_open(str(self.db_path).encode())
        if not h: raise RuntimeError('cannot open search db ' + str(self.db_path))
        return h
    def close(self, h):
        self.lib.search_close(h)
    def query(self, h, q, limit=50):
        import ctypes
        buf = ctypes.create_string_buffer(65536)
        n = self.lib.search_query(h, q.encode('utf-8'), int(limit), buf, len(buf))
        if n <= 0: return []
        raw = buf.raw[:n]
        parts = raw.split(b'\x00')
        out = []
        i = 0
        while i + 1 < len(parts) and len(out) < limit:
            if parts[i] == b'' and parts[i+1] == b'': break
            try:
                u = parts[i].decode('utf-8', 'replace'); t = parts[i+1].decode('utf-8', 'replace')
            except Exception:
                break
            out.append({'u': u, 't': t})
            i += 2
        return out
