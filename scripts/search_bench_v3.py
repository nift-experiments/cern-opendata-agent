#!/usr/bin/env python3
"""Round 3 search benchmark: exact lookups + FTS5 relevance, latency and concurrency."""
from __future__ import annotations
import argparse, concurrent.futures, json, os, resource, statistics, sys, time
from pathlib import Path

def percentiles(vals):
    vals = sorted(vals); n = len(vals)
    def p(q):
        if n == 1: return vals[0]
        i = (n - 1) * q; lo = int(i); hi = min(lo + 1, n - 1)
        return vals[lo] + (vals[hi] - vals[lo]) * (i - lo)
    return {'n': n, 'p50_ms': round(p(.5) * 1000, 3), 'p95_ms': round(p(.95) * 1000, 3),
            'p99_ms': round(p(.99) * 1000, 3), 'min_ms': round(min(vals) * 1000, 3), 'max_ms': round(max(vals) * 1000, 3)}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--repo', default='/root/cern/repos/cern-opendata')
    ap.add_argument('--out', default='/root/cern/evidence/r3-search-bench.json')
    ap.add_argument('--db', default='')
    ap.add_argument('--samples', type=int, default=50)
    ap.add_argument('--client-queries', type=int, default=80)
    ap.add_argument('--native-lib', default='')
    a = ap.parse_args()
    repo = Path(a.repo)
    sys.path.insert(0, str(repo / 'scripts'))
    import search_engine as SE
    idx = repo / 'public' / 'search-index.json'
    exact = repo / 'public' / 'search-exact.json'
    db = Path(a.db) if a.db else repo / 'public' / 'search.sqlite'
    build = SE.build_db(idx, exact, db)
    native = None
    if a.native_lib:
        native = SE.NativeSearch(Path(a.native_lib)); native.db_path = db
    def open_engine():
        return native.open() if native else SE.connect(db)
    def query_engine(handle, q):
        return native.query(handle, q, 50) if native else SE.search(handle, q, limit=50)
    def close_engine(handle):
        if native: native.close(handle)
        else: handle.close()
    con = open_engine()
    queries = {
        'exact_record_id': ('1000', '/record/1000/'),
        'exact_doi': ('10.7483/OPENDATA.CMS.A342.9982', '/record/1/'),
        'title_phrase': ('BTau primary dataset', '/record/1/'),
        'title_partial': ('BTau prima', '/record/1/'),
        'author': ('Rodriguez Marrero', None),
        'common_term': ('CMS', None),
        'rare_term': ('DELPHI simulation', None),
        'licence_filter': ('CC0-1.0', None),
        'collection_filter': ('CMS-Primary-Datasets', '/records/collection/cms-primary-datasets/'),
        'experiment': ('CMS', None),
        'multi_term': ('CMS Higgs dataset', None),
        'zero_result': ('zzzznotarecordxyz', None),
    }
    res = {'index': build, 'engine': 'native-c-fts5' if native else 'python-sqlite-fts5', 'queries': {}, 'concurrency': {}, 'peak_rss_kb': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
    for label, (q, expected) in queries.items():
        hits = query_engine(con, q)
        samples = []
        nh = native.open() if native else con
        for _ in range(a.samples):
            t = time.perf_counter(); query_engine(nh, q); samples.append(time.perf_counter() - t)
        if native: native.close(nh)
        expected_ok = True
        if label == 'zero_result': expected_ok = len(hits) == 0
        elif expected: expected_ok = any(h['u'] == expected for h in hits)
        else: expected_ok = len(hits) > 0
        if label == 'exact_record_id': expected_ok = len(hits) == 1 and hits[0]['u'] == expected
        if label == 'exact_doi': expected_ok = len(hits) == 1 and hits[0]['u'] == expected
        res['queries'][label] = {'query': q, 'expected': expected, 'expected_ok': expected_ok,
                                 'hits': len(hits), 'top': [{'u': h['u'], 't': h['t']} for h in hits[:3]],
                                 'warm': percentiles(samples)}
    # Concurrency over the realistic query mix (including exact, title, author, facets, zero-result).
    mix = list(queries.items())
    def worker(seed):
        c = open_engine(); lats = []
        for i in range(a.client_queries):
            label, (q, _) = mix[(seed + i) % len(mix)]
            t = time.perf_counter(); query_engine(c, q); lats.append(time.perf_counter() - t)
        close_engine(c); return lats
    for clients in (1, 4, 16, 32, 64):
        t = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=clients) as ex:
            chunks = list(ex.map(worker, range(clients)))
        wall = time.perf_counter() - t
        lats = [x for ch in chunks for x in ch]
        res['concurrency'][str(clients)] = {'clients': clients, 'queries': len(lats),
                                             'wall_s': round(wall, 4), 'qps': round(len(lats) / wall, 1),
                                             'latency': percentiles(lats)}
    if native: native.close(con)
    else: con.close()
    res['peak_rss_kb'] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(res, indent=1) + '\n')
    print(json.dumps({k: v for k, v in res.items() if k not in ('queries',)}, indent=1))
    print(json.dumps({k: {'hits': v['hits'], 'ok': v['expected_ok'], 'p50': v['warm']['p50_ms'], 'p95': v['warm']['p95_ms']} for k, v in res['queries'].items()}, indent=1))

if __name__ == '__main__':
    main()
