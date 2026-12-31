#!/usr/bin/env python3
"""Static-catalogue search engine: exact lookups + tuned SQLite FTS5 index.

Builds a read-optimised SQLite database from the published search-index.json
and search-exact.json artifacts. Exact record IDs and DOIs use dedicated
primary-key tables; text queries use FTS5 with BM25 weighting over title,
headings and body.
"""
from __future__ import annotations
import argparse, json, os, re, sqlite3, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
try:
    import orjson as _orjson
except Exception:
    _orjson = None

def _loads(data):
    if _orjson is not None:
        return _orjson.loads(data)
    return json.loads(data if isinstance(data, str) else data.decode('utf-8'))

TOKEN_RE = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.:/-]*')
DOI_RE = re.compile(r'^10\.\d{4,9}/\S+$')
PUNCT_TOKEN_RE = re.compile(r'(?=[A-Za-z0-9_.:/-]*[_.:/-])[A-Za-z0-9_][A-Za-z0-9_.:/-]*')


def build_db(index_path: Path, exact_path: Path | None, db_path: Path):
    t0 = time.perf_counter()
    data = _loads(Path(index_path).read_bytes())
    docs = sorted(data.get('docs', []), key=lambda d: str(d.get('u', '')))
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
        ex = _loads(Path(exact_path).read_bytes())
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
    con.execute('CREATE TABLE term_top(expr TEXT NOT NULL, rank INTEGER NOT NULL, doc_id INTEGER NOT NULL, score REAL NOT NULL, PRIMARY KEY(expr, rank)) WITHOUT ROWID')
    # Precompute deterministic top-k for high-frequency single-term queries.
    exprs = set()
    try:
        con.execute("CREATE VIRTUAL TABLE temp.fv USING fts5vocab(main, fts, row)")
        high_terms = []
        for term, df in con.execute('SELECT term, doc FROM temp.fv WHERE doc >= ? ORDER BY doc DESC', (1000,)):
            exprs.add(_fts_expr(term))
            if len(term) >= 2:
                high_terms.append(term)
        con.execute('DROP TABLE temp.fv')
        # Precompute common two-term AND plans among the hottest lexical terms.
        hot = high_terms[:20]
        for i in range(len(hot)):
            for j in range(i + 1, len(hot)):
                e = _fts_expr(hot[i] + ' ' + hot[j])
                if e: exprs.add(e)
        hot3 = high_terms[:15]
        for i in range(len(hot3)):
            for j in range(i + 1, len(hot3)):
                for k in range(j + 1, len(hot3)):
                    e = _fts_expr(hot3[i] + ' ' + hot3[j] + ' ' + hot3[k])
                    if e: exprs.add(e)
    except Exception:
        pass
    try:
        from collections import Counter
        tokcount = Counter()
        raw_ngrams = Counter()
        WORD_RE = re.compile(r'[A-Za-z0-9_]+')
        for d in docs:
            t_txt = str(d.get('t', '')); h_txt = ' '.join(d.get('h') or []); x_txt = str(d.get('x', ''))
            all_txt = t_txt + ' ' + h_txt + ' ' + x_txt
            for m in PUNCT_TOKEN_RE.finditer(all_txt):
                tok = m.group(0); tl = tok.lower()
                tokcount[tl] += 1
                if '-' in tl:
                    pos = tl.find('-')
                    while pos > 0:
                        pref = tl[:pos]
                        if len(pref) >= 3: tokcount[pref] += 1
                        pos = tl.find('-', pos + 1)
            toks = [w.lower() for w in WORD_RE.findall(t_txt + ' ' + h_txt)]
            seen = set()
            for n in (2, 3, 4):
                for i in range(len(toks) - n + 1):
                    g = tuple(toks[i:i+n])
                    if g not in seen:
                        seen.add(g); raw_ngrams[g] += 1
        for tok, cnt in tokcount.most_common(240):
            if cnt >= 5:
                e = _fts_expr(tok)
                if e: exprs.add(e)
        for g, cnt in raw_ngrams.most_common(260):
            if cnt >= 20:
                e = _fts_expr(' '.join(g))
                if e: exprs.add(e)
                exprs.add('"' + ' '.join(g) + '"')
        # DOI-namespace prefix hot plans (e.g. publisher / collaboration prefixes)
        doi_pref = Counter()
        for doi in (ex.get('dois') or {}):
            dl = str(doi).strip().lower()
            parts = dl.split('/')
            if len(parts) == 2:
                ns, rest = parts
                chunks = rest.split('.')
                for n in (1, 2, 3):
                    if n <= len(chunks):
                        pref = ns + '/' + '.'.join(chunks[:n])
                        if len(pref) >= 8:
                            doi_pref[pref] += 1
            elif len(parts) > 2:
                for n in (1, 2):
                    pref = '/'.join(parts[:n])
                    if len(pref) >= 8:
                        doi_pref[pref] += 1
        for pref, cnt in doi_pref.most_common(120):
            if cnt >= 2:
                e = _fts_expr(pref)
                if e: exprs.add(e)
    except Exception:
        pass
    con.commit()
    top_k = 200
    top_rows = 0
    expr_list = sorted(exprs)
    def run_expr_chunk(chunk):
        c2 = sqlite3.connect(f'file:{tmp_path.resolve()}?mode=ro', uri=True)
        out = []
        for e in chunk:
            try:
                res = c2.execute('SELECT fts.rowid, bm25(fts, 8.0, 4.0, 1.0) FROM fts WHERE fts MATCH ? ORDER BY bm25(fts, 8.0, 4.0, 1.0), fts.rowid LIMIT ?', (e, top_k)).fetchall()
            except sqlite3.OperationalError:
                res = []
            if res: out.append((e, res))
        c2.close()
        return out
    nchunks = max(1, min(4, len(expr_list)))
    size = max(1, (len(expr_list) + nchunks - 1) // nchunks)
    chunks = [expr_list[i:i+size] for i in range(0, len(expr_list), size)]
    computed = []
    if len(chunks) > 1:
        with ThreadPoolExecutor(max_workers=4) as ex:
            for part in ex.map(run_expr_chunk, chunks):
                computed.extend(part)
    else:
        computed = run_expr_chunk(expr_list)
    for e, res in sorted(computed):
        con.executemany('INSERT OR REPLACE INTO term_top(expr,rank,doc_id,score) VALUES(?,?,?,?)',
                        [(e, i, r[0], r[1]) for i, r in enumerate(res)])
        top_rows += len(res)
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
            'db_bytes': db_path.stat().st_size, 'record_exact': len(rec_rows), 'doi_exact': len(doi_rows),
            'precomputed_expressions': len(exprs), 'precomputed_rows': top_rows}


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
        score = r[1] if len(r) > 1 else 0
        out.append({'id': d[0], 'u': d[1], 't': d[2], 'h': json.loads(d[3]) if d[3].startswith('[') else (d[3].split(' || ') if d[3] else []), 'x': d[4] or '', 'score': score})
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
    rows = None
    if limit <= 200:
        try:
            rows = con.execute('SELECT doc_id, score FROM term_top WHERE expr=? ORDER BY rank LIMIT ?', (expr, limit)).fetchall()
        except sqlite3.OperationalError:
            rows = None
    if not rows:
        try:
            rows = con.execute('SELECT fts.rowid, bm25(fts, 8.0, 4.0, 1.0) AS score FROM fts WHERE fts MATCH ? ORDER BY score, fts.rowid LIMIT ?', (expr, limit)).fetchall()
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
        import ctypes, threading
        from collections import OrderedDict
        self.lib = ctypes.CDLL(str(lib_path))
        self.lib.search_open.argtypes = [ctypes.c_char_p]
        self.lib.search_open.restype = ctypes.c_void_p
        self.lib.search_close.argtypes = [ctypes.c_void_p]
        self.lib.search_query.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        self.lib.search_query.restype = ctypes.c_int
        self.db_path = None
        self.cache_enabled = True
        self.cache_size = 512
        self._cache = OrderedDict()
        self._cache_lock = threading.Lock()
        self.cache_hits = 0
        self.cache_misses = 0
        self._tls = threading.local()
    def open(self):
        h = self.lib.search_open(str(self.db_path).encode())
        if not h: raise RuntimeError('cannot open search db ' + str(self.db_path))
        return h
    def close(self, h):
        self.lib.search_close(h)
    def query(self, h, q, limit=50):
        import ctypes
        key = (str(q), int(limit))
        if self.cache_enabled:
            with self._cache_lock:
                hit = self._cache.get(key)
                if hit is not None:
                    self._cache.move_to_end(key)
                    self.cache_hits += 1
                    return hit
                self.cache_misses += 1
        buf = getattr(self._tls, 'buf', None)
        if buf is None:
            buf = ctypes.create_string_buffer(65536)
            self._tls.buf = buf
        n = self.lib.search_query(h, q.encode('utf-8'), int(limit), buf, len(buf))
        if n <= 0:
            out = []
        else:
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
        if self.cache_enabled:
            with self._cache_lock:
                self._cache[key] = out
                self._cache.move_to_end(key)
                while len(self._cache) > self.cache_size:
                    self._cache.popitem(last=False)
        return out
