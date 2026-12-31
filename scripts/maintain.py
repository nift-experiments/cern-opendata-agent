#!/usr/bin/env python3
"""Exact, optimised incremental maintenance for the CERN Open Data catalogue.

Explicit reverse-dependency invalidation, canonical facets/indexes, orjson state
IO, parallel record rendering and full page rebuilds for large filter changes
keep incremental output identical to clean reconstruction.
"""
from __future__ import annotations
import argparse, gzip, hashlib, json, os, re, shutil, subprocess, sys, time
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import prepare as P
from cernlib import read_json, write_json_if_changed, write_json_direct, write_text_if_changed, esc, attr, loads_json, dumps_json, dumps_json_bytes, record_key, sha256_file
from prepare import STATE_DIGEST_FILES
ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT / 'generated'; PUBLIC = ROOT / 'public'; NIFT = os.environ.get('NIFT_BIN') or shutil.which('nift') or '/home/nick/.local/bin/nift'
FACETS = ('type', 'experiment', 'collection', 'category', 'license')


def facet_values_mini(m):
    out = set()
    if not m: return out
    if m.get('type_primary'): out.add(('type', P.slug(m['type_primary'])))
    for e in m.get('experiments') or []: out.add(('experiment', P.slug(e)))
    for c in m.get('collections') or []: out.add(('collection', P.slug(c)))
    for c in m.get('categories') or []: out.add(('category', P.slug(c)))
    if m.get('license'): out.add(('license', P.slug(m['license'])))
    return out


def filter_ctx(facet, key, ids, meta):
    items = ''.join(f'<li><a href="/record/{attr(rid)}/">{esc(meta.get(rid, {}).get("title", rid))}</a> <span class="rid">#{esc(rid)}</span></li>' for rid in ids)
    title = f'{facet.title()}: {key}'
    route = f'records/{facet}/{key}/index'
    return {'kind': 'filter', 'facet': facet, 'key': key, 'title': title, 'count': len(ids),
            'name': route, 'url': f'/records/{facet}/{key}/',
            'canonical': f'https://opendata.cern.ch/search?{facet}={key}',
            'description': f'{len(ids)} CERN Open Data records for {facet} {key}',
            'list_html': '<ul class="record-list">' + items + '</ul>', 'ids': ids}


def load_raw_for(path, needed):
    if not needed: return {}
    out = {}; latest = {}
    with gzip.open(path, 'rt', encoding='utf-8') as fh:
        for line in fh:
            i = line.find('\t')
            if i < 0: continue
            rid = line[:i]
            if rid not in needed: continue
            latest[rid] = loads_json(line[i + 1:])
    for rid, val in latest.items():
        if val is not None: out[rid] = val
    return out


def route_url(route):
    if route == 'index': return '/'
    if route == 'docs/index': return '/docs/'
    if route == 'records/index': return '/records/'
    m = re.match(r'^record/(.+)/index$', route)
    if m: return f'/record/{m.group(1)}/'
    m = re.match(r'^docs/(.+)/index$', route)
    if m: return f'/docs/{m.group(1)}/'
    m = re.match(r'^records/([^/]+)/([^/]+)/index$', route)
    if m: return f'/records/{m.group(1)}/{m.group(2)}/'
    return '/' + route + '.html'


def render_jobs(jobs, workers):
    if not jobs: return []
    if workers > 1 and len(jobs) > 8:
        import multiprocessing
        from concurrent.futures import ProcessPoolExecutor
        ctxmp = multiprocessing.get_context('fork')
        with ProcessPoolExecutor(max_workers=workers, mp_context=ctxmp) as ex:
            return list(ex.map(P.maintain_render_job, jobs, chunksize=max(1, min(256, len(jobs) // (workers * 4) or 1))))
    return [P.maintain_render_job(j) for j in jobs]


def _apply_changes_to_source(records, changes):
    recs = [r for r in records]
    index = {str(r.get('recid')): i for i, r in enumerate(recs)}
    for ch in changes:
        rid = str(ch.get('recid')); op = ch.get('op', 'update')
        if op == 'delete':
            i = index.get(rid)
            if i is not None:
                recs[i] = None
        else:
            rec = ch.get('record')
            if rec is None:
                raise ValueError('change for ' + rid + ' missing raw record')
            if rid in index and recs[index[rid]] is not None:
                recs[index[rid]] = rec
            else:
                index[rid] = len(recs); recs.append(rec)
    return [r for r in recs if r is not None]


def clean_rebuild(changes, records_path: Path, docs_dir: Path | None, reason: str, estimates: dict):
    t0 = time.perf_counter()
    import tempfile
    src_records = gzip.open(records_path, 'rt', encoding='utf-8').read() if str(records_path).endswith('.gz') else Path(records_path).read_text(encoding='utf-8')
    raw = loads_json(src_records)
    recs = raw.get('records') if isinstance(raw, dict) and 'records' in raw else raw
    modified = _apply_changes_to_source(recs, changes)
    fd, tmp_name = tempfile.mkstemp(prefix='nift-adaptive-', suffix='.json', dir=os.environ.get('TMPDIR', '/tmp'))
    os.close(fd)
    tmp_path = Path(tmp_name)
    tmp_path.write_bytes(dumps_json_bytes({'records': modified}))
    write_t = time.perf_counter() - t0
    final_count = len(modified)
    try:
        # Release the large source record graphs before spawning a separate clean preparation process.
        del src_records, raw, recs, modified
        import gc; gc.collect()
        # Complete clean reconstruction: remove derived state and Nift publication state (keep configs)
        import shutil
        for d in (GEN, PUBLIC, ROOT / 'state'):
            shutil.rmtree(d, ignore_errors=True)
        nift_dir = ROOT / '.nift'
        if nift_dir.exists():
            for x in list(nift_dir.iterdir()):
                if not x.name.startswith('config'):
                    if x.is_dir(): shutil.rmtree(x, ignore_errors=True)
                    else:
                        try: x.unlink()
                        except FileNotFoundError: pass
        tprep = time.perf_counter()
        prep_cmd = [sys.executable, str(ROOT / 'scripts' / 'prepare.py'), '--records', str(tmp_path), '--stage', 'all', '--force', '--prepare-only']
        if docs_dir or docs_dir == Path(''):
            prep_cmd += ['--docs-dir', str(docs_dir)]
        p = subprocess.run(prep_cmd, cwd=ROOT, text=True, capture_output=True)
        prep_wall = time.perf_counter() - tprep
        if p.returncode != 0:
            raise RuntimeError(p.stdout + p.stderr)
        tbuild = time.perf_counter()
        p = subprocess.run([NIFT, 'build', '--all'], cwd=ROOT, text=True, capture_output=True)
        build_wall = time.perf_counter() - tbuild
        if p.returncode != 0:
            raise RuntimeError(p.stdout + p.stderr)
        m = re.search(r'(\d+) files? (?:were )?(?:re)?built', p.stdout)
        rebuilt = int(m.group(1)) if m else (0 if 'up to date' in p.stdout.lower() else 0)
    finally:
        try: tmp_path.unlink()
        except FileNotFoundError: pass
    ops = [ch.get('op', 'update') for ch in changes]
    touched_ids = {str(ch.get('recid')) for ch in changes}
    out = {'changes': len(changes), 'applied_operations': len(changes),
           'additions': sum(1 for x in ops if x == 'add'), 'updates': sum(1 for x in ops if x not in ('add', 'delete')),
           'deletions': sum(1 for x in ops if x == 'delete'), 'unique_affected_record_ids': len(touched_ids),
           'final_record_count': final_count, 'changed_record_routes': len(touched_ids), 'deleted': 0,
           'affected_facets': 0, 'changed_routes': 0, 'rebuilt': rebuilt,
           'build_seconds': round(build_wall, 3), 'write_seconds': round(write_t + prep_wall, 3),
           'total_seconds': round(time.perf_counter() - t0, 3), 'strategy': 'clean_reconstruction',
           'strategy_reason': reason, 'strategy_estimates': estimates, 'clean_source_records': final_count}
    return out


def maintain(changes_path: Path, build=True, strategy='auto', records_path=None, docs_dir=None):
    t0 = time.perf_counter()
    raw_changes = loads_json(Path(changes_path).read_bytes())
    changes = raw_changes.get('changes', []) if isinstance(raw_changes, dict) else raw_changes
    manifest = P.load_manifest(ROOT)
    # Strict integrity gate before any mutation: missing/corrupt state must fail clearly.
    digests = manifest.get('state_digests') if isinstance(manifest, dict) else None
    if not isinstance(digests, dict) or not digests:
        raise RuntimeError('state integrity manifest missing; run a full clean prepare to recover')
    required = {'generated/records-meta.json','generated/deps.json','generated/facets-state.json','generated/recids.json','generated/record-raw.jsonl.gz','generated/docs-meta.json','generated/doc-sources.json','public/search-index.json','public/search-exact.json','public/sitemap.xml','.nift/tracked.json'}
    for rel in sorted(required):
        fp = ROOT / rel
        if not fp.exists():
            raise RuntimeError(f'required state artifact missing: {rel}; run a full clean prepare to recover')
        if rel not in digests:
            raise RuntimeError(f'state digest missing for {rel}; run a full clean prepare to recover')
        if sha256_file(fp) != digests[rel]:
            raise RuntimeError(f'corrupt or stale state artifact detected: {rel}; run a full clean prepare to recover')
    if not P.KNOWN_RECIDS and (GEN / 'recids.json').exists():
        P.KNOWN_RECIDS = set(read_json(GEN / 'recids.json', []) or [])
    known_before = set(P.KNOWN_RECIDS); known = set(known_before)
    meta = read_json(GEN / 'records-meta.json', {}) or {}
    facets_state = read_json(GEN / 'facets-state.json', {}) or {}
    deps_doc = read_json(GEN / 'deps.json', {}) or {}
    rec_deps = dict(deps_doc.get('records', {})); doc_deps = dict(deps_doc.get('docs', {}))
    old_rec_deps = dict(rec_deps); old_doc_deps = dict(doc_deps)
    docs_meta = read_json(GEN / 'docs-meta.json', []) or []
    P.KNOWN_DOCS = {str(d.get('slug')) for d in docs_meta}
    workers = int(os.environ.get('NIFT_CERN_WORKERS', str(min(4, os.cpu_count() or 1))))
    touched_ids = {str(ch.get('recid')) for ch in changes}
    old_titles = {rid: meta[rid].get('title', '') for rid in touched_ids if rid in meta}
    old_dois = {rid: str(meta[rid].get('doi', '')) for rid in touched_ids if rid in meta}
    old_facets = {rid: set() for rid in touched_ids}
    for f, keys in facets_state.items():
        for k, ids in keys.items():
            for rid in ids:
                if rid in old_facets: old_facets[rid].add((f, k))
    touched = {}
    for ch in changes:
        rid = str(ch['recid']); op = ch.get('op', 'update')
        if op == 'delete':
            known.discard(rid); touched[rid] = None; meta.pop(rid, None)
        else:
            rec = ch.get('record')
            if rec is None: raise ValueError('change for ' + rid + ' missing raw record')
            known.add(rid); touched[rid] = rec
            if rid not in meta: meta[rid] = {}
    P.KNOWN_RECIDS = known
    changed_routes = []; changed_record_routes = []; search_entries = {}; route_ctx = {}; mini_map = {}
    # Deleted records and stale Nift state
    for rid, rec in touched.items():
        rf = GEN / 'routes' / 'record' / rid / 'index.json'
        if rec is None:
            if rf.exists(): rf.unlink()
            outp = PUBLIC / 'record' / rid / 'index.html'
            if outp.exists(): outp.unlink()
            for d in (rf.parent, outp.parent):
                try: d.rmdir()
                except OSError: pass
            stale = ROOT / '.nift' / 'generated' / 'routes' / 'record' / rid
            if stale.exists(): shutil.rmtree(stale)
            rec_deps.pop(rid, None); meta.pop(rid, None)
            changed_routes.append(f'record/{rid}/index'); changed_record_routes.append(f'record/{rid}/index')
    # Early reverse dependency closure and adaptive strategy planning.
    membership_changed = known_before ^ known
    reverse_rec = defaultdict(set); reverse_doc = defaultdict(set)
    for rid, refs in old_rec_deps.items():
        for ref in refs: reverse_rec[ref].add(rid)
    for slug, refs in old_doc_deps.items():
        for ref in refs: reverse_doc[ref].add(slug)
    rerender_rids = set(); rerender_docs = set()
    for ref in membership_changed:
        for rid in reverse_rec.get(ref, ()):
            if rid in known and rid not in touched: rerender_rids.add(rid)
        for slug in reverse_doc.get(ref, ()): rerender_docs.add(slug)
    affected_est = len(touched_ids) + len(rerender_rids)
    total_est = max(1, len(known_before), len(known))
    frac = affected_est / total_est
    # Calibrated from the Round 6 measured crossover (affected = unique direct + reverse closure):
    # targeted incremental scales ~0.9 ms/record; batched full publication ~13.5 s + 0.7 ms/record;
    # complete clean reconstruction is ~55-72 s including full source re-preparation.
    est_targeted = 0.6 + 0.0009 * affected_est
    est_batched = 13.5 + 0.0007 * affected_est
    est_clean = (55.0 + 0.0002 * affected_est) if records_path else float('inf')
    estimates = {'affected_records': affected_est, 'total_records': total_est, 'affected_fraction': round(frac, 4),
                 'targeted_seconds': round(est_targeted, 2), 'batched_seconds': round(est_batched, 2),
                 'clean_seconds': (round(est_clean, 2) if records_path else None)}
    if strategy == 'auto':
        if records_path and est_clean < min(est_targeted, est_batched):
            chosen = 'clean'
            why = f'clean reconstruction estimated cheapest for {affected_est} affected records ({est_clean:.1f}s vs batched {est_batched:.1f}s / targeted {est_targeted:.1f}s) with source records available'
        elif affected_est > 8000 and est_batched < est_targeted:
            chosen = 'batched'
            why = f'batched full publication estimated cheaper than targeted for {affected_est} affected records ({est_batched:.1f}s vs {est_targeted:.1f}s)'
        else:
            chosen = 'targeted'
            why = f'targeted incremental estimated cheapest for {affected_est} affected records'
    else:
        chosen = strategy
        why = 'forced strategy: ' + strategy
    if chosen == 'clean':
        if not records_path:
            raise RuntimeError('clean strategy requires --records and --docs-dir for source reconstruction')
        return clean_rebuild(changes, Path(records_path), Path(docs_dir) if docs_dir else None, why, estimates)
    # Parallel rendering of directly changed records
    jobs = [(rid, rec, f'record/{rid}/index') for rid, rec in touched.items() if rec is not None]
    for rid, changed, m, deps, ent, mini in render_jobs(jobs, workers):
        route = f'record/{rid}/index'
        meta[rid] = m; rec_deps[rid] = deps; mini_map[rid] = mini
        if ent: search_entries[route] = ent
        if changed: changed_routes.append(route)
        changed_record_routes.append(route)
    raw_lines = []
    for rid, rec in touched.items():
        if rec is not None and rec_deps.get(rid):
            raw_lines.append(rid.encode() + b'\t' + dumps_json_bytes(rec) + b'\n')
        else:
            raw_lines.append(rid.encode() + b'\t' + b'null\n')
    raw_path = GEN / 'record-raw.jsonl.gz'
    if raw_lines:
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        with open(raw_path, 'ab') as fh:
            fh.write(gzip.compress(b''.join(raw_lines), compresslevel=1, mtime=0))
    write_json_if_changed(GEN / 'recids.json', sorted(known), compact=True)
    # Reverse dependency closure was computed before strategy planning.
    if rerender_rids:
        raw_map = load_raw_for(raw_path, rerender_rids)
        missing = rerender_rids - set(raw_map)
        if missing: raise RuntimeError('missing raw dependency records: ' + ','.join(sorted(missing)[:8]))
        rjobs = [(rid, raw_map[rid], f'record/{rid}/index') for rid in sorted(rerender_rids)]
        for rid, changed, m, deps, ent, mini in render_jobs(rjobs, workers):
            route = f'record/{rid}/index'
            meta[rid] = m; rec_deps[rid] = deps
            if ent: search_entries[route] = ent
            if changed: changed_routes.append(route)
    if rerender_docs:
        sources = read_json(GEN / 'doc-sources.json', {}) or {}
        for slug in sorted(rerender_docs):
            src = sources.get(slug)
            if not src: raise RuntimeError('missing doc source for dependency rerender: ' + slug)
            ctx = P.make_doc(src['meta'], src['md_text'], slug, src.get('source_path', ''))
            rf = GEN / 'routes' / 'docs' / slug / 'index.json'
            if write_json_if_changed(rf, ctx, compact=True):
                changed_routes.append(ctx['name']); route_ctx[ctx['name']] = ctx; search_entries[ctx['name']] = P.search_entry(ctx['name'], ctx)
            doc_deps[slug] = sorted(P.html_record_deps(ctx.get('body', '')))
    write_json_if_changed(GEN / 'records-meta.json', {k: meta[k] for k in sorted(meta, key=lambda x: (len(x), x))}, compact=True)
    write_json_if_changed(GEN / 'deps.json', {'records': {k: rec_deps[k] for k in sorted(rec_deps)},
                                               'docs': {k: doc_deps[k] for k in sorted(doc_deps)}}, compact=True)
    # Facet updates (incremental HTML patching for small changes, full rebuild for large)
    facet_membership_changed = bool(membership_changed)
    facet_ops = {}
    def fop(f, k): return facet_ops.setdefault((f, k), {'add': [], 'remove': [], 'rename': []})
    for rid in touched_ids:
        oldf = old_facets.get(rid, set())
        mini = mini_map.get(rid)
        newf = facet_values_mini(mini) if mini else set()
        if oldf != newf:
            facet_membership_changed = True
        for f, k in oldf - newf: fop(f, k)['remove'].append(rid)
        for f, k in newf - oldf: fop(f, k)['add'].append((rid, (mini or {}).get('title', rid)))
        if mini and old_titles.get(rid, '') != mini.get('title', ''):
            for f, k in oldf & newf: fop(f, k)['rename'].append((rid, mini.get('title', rid)))
    filter_routes_touched = set()
    for f, k in sorted(facet_ops):
        ops = facet_ops[(f, k)]; fmap = facets_state.setdefault(f, {})
        route = f'records/{f}/{k}/index'; rf = GEN / 'routes' / (route + '.json')
        filter_routes_touched.add(route)
        n_ops = len(ops['add']) + len(ops['remove']) + len(ops['rename'])
        if rf.exists():
            ctx = loads_json(rf.read_bytes())
            if n_ops > 8:
                ids = set(ctx.get('ids', []))
                for rid in ops['remove']: ids.discard(rid)
                for rid, _ in ops['add']: ids.add(rid)
                ids = sorted(ids, key=lambda x: (len(x), x))
                if not ids:
                    fmap.pop(k, None); rf.unlink()
                    outp = PUBLIC / 'records' / f / k / 'index.html'
                    if outp.exists(): outp.unlink()
                    for d in (rf.parent, outp.parent):
                        try: d.rmdir()
                        except OSError: pass
                    stale = ROOT / '.nift' / 'generated' / 'routes' / 'records' / f / k
                    if stale.exists(): shutil.rmtree(stale)
                    changed_routes.append(route); continue
                fmap[k] = ids
                newctx = filter_ctx(f, k, ids, meta)
                if write_json_if_changed(rf, newctx, compact=True):
                    changed_routes.append(route); route_ctx[route] = newctx
                continue
            ids = list(ctx.get('ids', [])); html_s = ctx.get('list_html', ''); changed = False
            for rid in ops['remove']:
                if rid in ids: ids = [x for x in ids if x != rid]; changed = True
                pat = re.escape(attr(rid)); sp = re.escape(esc(rid))
                nh = re.sub(r'<li><a href="/record/' + pat + r'/".*?</a> <span class="rid">#' + sp + r'</span></li>', '', html_s, count=1, flags=re.S)
                if nh != html_s: html_s = nh
            for rid, title in ops['rename']:
                if rid not in ids: continue
                snippet = f'<li><a href="/record/{attr(rid)}/">{esc(title)}</a> <span class="rid">#{esc(rid)}</span></li>'
                pat = re.escape(attr(rid)); sp = re.escape(esc(rid))
                nh = re.sub(r'<li><a href="/record/' + pat + r'/".*?</a> <span class="rid">#' + sp + r'</span></li>', lambda m: snippet, html_s, count=1, flags=re.S)
                if nh != html_s: html_s = nh; changed = True
            for rid, title in ops['add']:
                if rid in ids: continue
                ids.append(rid); ids.sort(key=lambda x: (len(x), x)); changed = True
                key = (len(rid), rid)
                pos = next((i for i, x in enumerate(ids) if (len(x), x) > key), None)
                snippet = f'<li><a href="/record/{attr(rid)}/">{esc(title)}</a> <span class="rid">#{esc(rid)}</span></li>'
                if pos is None or pos >= len(ids): html_s = html_s.replace('</ul>', snippet + '</ul>', 1)
                else:
                    nxt = ids[pos]; needle = f'<li><a href="/record/{attr(nxt)}/"'
                    idx = html_s.find(needle)
                    html_s = html_s[:idx] + snippet + html_s[idx:] if idx >= 0 else html_s.replace('</ul>', snippet + '</ul>', 1)
            if not ids:
                fmap.pop(k, None); rf.unlink()
                outp = PUBLIC / 'records' / f / k / 'index.html'
                if outp.exists(): outp.unlink()
                for d in (rf.parent, outp.parent):
                    try: d.rmdir()
                    except OSError: pass
                stale = ROOT / '.nift' / 'generated' / 'routes' / 'records' / f / k
                if stale.exists(): shutil.rmtree(stale)
                changed_routes.append(route); continue
            fmap[k] = ids
            if changed:
                ctx['ids'] = ids; ctx['count'] = len(ids); ctx['list_html'] = html_s
                ctx['description'] = f'{len(ids)} CERN Open Data records for {f} {k}'
                if write_json_if_changed(rf, ctx, compact=True):
                    changed_routes.append(route); route_ctx[route] = ctx
        else:
            ids = sorted(set(x[0] for x in ops['add']), key=lambda x: (len(x), x))
            if not ids: continue
            fmap[k] = ids; newctx = filter_ctx(f, k, ids, meta)
            if write_json_if_changed(rf, newctx, compact=True):
                changed_routes.append(route); route_ctx[route] = newctx
    facets_canon = {f: {k: facets_state.get(f, {})[k] for k in sorted(facets_state.get(f, {}))} for f in FACETS if f in facets_state}
    if facet_membership_changed:
        write_json_if_changed(GEN / 'facets-state.json', facets_canon, compact=True)
    mfilters = manifest.setdefault('filters', {})
    for f, k in facet_ops:
        route = f'records/{f}/{k}/index'
        ids = facets_canon.get(f, {}).get(k)
        if ids is None:
            mfilters.pop(route, None)
        else:
            mfilters[route] = P.sha256_bytes((json.dumps(ids) + f'{f.title()}: {k}').encode())
    # Global indexes
    links = {}
    for facet in FACETS:
        fmap = facets_canon.get(facet, {})
        links[facet] = [{'title': f'{facet.title()}: {key}', 'url': f'/records/{facet}/{key}/', 'count': len(fmap[key])} for key in sorted(fmap)]
    idxdata = {'record_count': len(meta), 'filter_count': sum(len(facets_canon.get(f, {})) for f in FACETS),
               'type_links': links['type'], 'experiment_links': links['experiment'],
               'collection_links': links['collection'][:24], 'category_links': links['category'][:24],
               'total_files': sum(int(m.get('files_count') or 0) for m in meta.values()),
               'total_size': sum(int(m.get('size') or 0) for m in meta.values()), 'facets': links}
    write_json_if_changed(GEN / 'indexes-data.json', idxdata, compact=True)
    home = {'kind': 'home', 'name': 'index', 'url': '/', 'title': 'CERN Open Data Portal — metadata catalogue',
            'canonical': 'https://opendata.cern.ch/', 'description': 'Unofficial Nift migration of the CERN Open Data Portal metadata catalogue.',
            'record_count': idxdata['record_count'], 'doc_count': len(docs_meta), 'filter_count': idxdata['filter_count'],
            'type_links': idxdata['type_links'], 'experiment_links': idxdata['experiment_links'],
            'collection_links': idxdata['collection_links'], 'category_links': idxdata['category_links'],
            'docs': [{'slug': d['slug'], 'title': d['title'], 'url': d['url'], 'description': d.get('description', '')} for d in docs_meta[:12]],
            'total_files': idxdata['total_files'], 'total_size_h': P.fmt_size(idxdata['total_size']),
            'provenance': f"Pinned cernopendata/opendata.cern.ch data/records compact extraction @ {P.META.get('commit','')}; no scientific data files downloaded or mirrored."}
    if write_json_if_changed(GEN / 'routes' / 'index.json', home, compact=True):
        changed_routes.append('index'); route_ctx['index'] = home
    records_idx = {'kind': 'record-index', 'name': 'records/index', 'url': '/records/', 'title': 'Records',
                   'canonical': 'https://opendata.cern.ch/search', 'description': 'Browse CERN Open Data records by facet',
                   'record_count': idxdata['record_count'], 'filter_count': idxdata['filter_count'],
                   'facets': [{'facet': facet, 'items': idxdata['facets'].get(facet, [])} for facet in FACETS]}
    if write_json_if_changed(GEN / 'routes' / 'records' / 'index.json', records_idx, compact=True):
        changed_routes.append('records/index'); route_ctx['records/index'] = records_idx
    # Public search index
    pub_search = PUBLIC / 'search-index.json'
    prev_pub = read_json(pub_search, {}) or {'docs': []}
    by_u = {e.get('u'): e for e in prev_pub.get('docs', []) if e.get('u')}
    for route in sorted(set(changed_routes)):
        rf = GEN / 'routes' / (route + '.json')
        if not rf.exists(): by_u.pop(route_url(route), None); continue
        ent = search_entries.get(route)
        if ent is None:
            ctx = route_ctx.get(route)
            if ctx is None:
                try: ctx = loads_json(rf.read_bytes())
                except Exception: continue
            ent = P.search_entry(route, ctx)
        if ent: by_u[ent['u']] = ent
    docs_out = sorted(by_u.values(), key=lambda e: e['u'])
    write_text_if_changed(pub_search, dumps_json({'version': 1, 'docs': docs_out}))
    doi_changed = any(old_dois.get(rid, '') != str(meta.get(rid, {}).get('doi', '')) for rid in touched_ids)
    if membership_changed or doi_changed or not (PUBLIC / 'search-exact.json').exists():
        rec_map = {rid: f'/record/{rid}/' for rid in sorted(meta)}
        doi_map = {str(meta[rid].get('doi', '')).lower(): f'/record/{rid}/' for rid in sorted(meta) if meta[rid].get('doi')}
        write_json_if_changed(PUBLIC / 'search-exact.json', {'records': rec_map, 'dois': doi_map}, compact=True)
    # Tracked registry
    tracked_entries = {}
    for rid, m in meta.items():
        route = f'record/{rid}/index'; tracked_entries[route] = {'name': route, 'title': m.get('title', rid), 'template': 'templates/record.html'}
    for d in docs_meta:
        route = f'docs/{d["slug"]}/index'; tracked_entries[route] = {'name': route, 'title': d.get('title', route), 'template': 'templates/doc.html'}
    for facet in FACETS:
        for key in facets_canon.get(facet, {}):
            route = f'records/{facet}/{key}/index'; tracked_entries[route] = {'name': route, 'title': f'{facet.title()}: {key}', 'template': 'templates/filter.html'}
    for route, tpl in (('index', 'templates/home.html'), ('docs/index', 'templates/doc-index.html'), ('records/index', 'templates/record-index.html')):
        rf = GEN / 'routes' / (route + '.json'); title = route
        if rf.exists():
            try: title = loads_json(rf.read_bytes()).get('title', route)
            except Exception: pass
        tracked_entries[route] = {'name': route, 'title': title, 'template': tpl}
    titles_changed = doc_title_changed = any(old_titles.get(rid, '') != str(meta.get(rid, {}).get('title', '')) for rid in touched_ids)
    if membership_changed or titles_changed or facet_membership_changed or not (ROOT / '.nift' / 'tracked.json').exists():
        tracked = [tracked_entries[k] for k in sorted(tracked_entries)]
        write_json_if_changed(ROOT / '.nift' / 'tracked.json', {'tracked': tracked})
    # Sitemap (membership changes only)
    if membership_changed or facet_membership_changed or not (PUBLIC / 'sitemap.xml').exists():
        route_set = {'index', 'docs/index', 'records/index'}
        route_set.update(f'record/{rid}/index' for rid in meta)
        route_set.update(f'docs/{d["slug"]}/index' for d in docs_meta)
        route_set.update(f'records/{f}/{k}/index' for f in FACETS for k in facets_canon.get(f, {}))
        urls = []
        for r in sorted(route_set):
            if r == 'index': url = '/'
            elif r.endswith('/index'): url = '/' + r[:-len('index')]
            else: url = '/' + r + '.html'
            urls.append(f'<url><loc>https://opendata.cern.ch{attr(url)}</loc></url>')
        write_text_if_changed(PUBLIC / 'sitemap.xml', '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + ''.join(urls) + '</urlset>\n')
    if P.MODE == 'agent':
        ridx = [{'recid': rid, 'title': meta[rid].get('title', ''), 'type': meta[rid].get('type', ''),
                 'experiment': meta[rid].get('experiments', []), 'doi': meta[rid].get('doi', ''),
                 'license': meta[rid].get('license', '')} for rid in sorted(meta, key=lambda x: (len(x), x))]
        write_json_if_changed(PUBLIC / 'data' / 'records-index.json', ridx, compact=True)
    # Manifest
    rec_hash = manifest.setdefault('records', {}).setdefault('hash', {})
    for rid in touched:
        if touched[rid] is None: rec_hash.pop(rid, None)
        else: rec_hash[rid] = record_key(touched[rid])
    manifest['records']['count'] = len(known)
    manifest['state_digests'] = P.state_digests()
    P.save_manifest(ROOT, manifest)
    build_secs = 0.0; rebuilt = 0
    build_mode = 'none'
    if build:
        names = sorted({r for r in (set(changed_routes) | filter_routes_touched) if (GEN / 'routes' / (r + '.json')).exists()})
        use_full = (chosen == 'batched') or (not names)
        build_mode = 'full_all' if chosen == 'batched' else ('full_incremental' if use_full else 'targeted')
        t = time.perf_counter()
        cmd = [NIFT, 'build'] + (['--all'] if chosen == 'batched' else names)
        p = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True)
        build_secs = time.perf_counter() - t
        if p.returncode != 0: raise RuntimeError(p.stdout + p.stderr)
        m = re.search(r'(\d+) files? (?:were )?(?:re)?built', p.stdout)
        if m: rebuilt = int(m.group(1))
        elif 'specified files built successfully' in p.stdout:
            m2 = re.search(r'all (\d+) specified', p.stdout); rebuilt = int(m2.group(1)) if m2 else 0
    _ops = [ch.get('op', 'update') for ch in changes]
    return {'changes': len(changes), 'applied_operations': len(changes),
            'additions': sum(1 for x in _ops if x == 'add'),
            'updates': sum(1 for x in _ops if x not in ('add', 'delete')),
            'deletions': sum(1 for x in _ops if x == 'delete'),
            'unique_affected_record_ids': len(touched_ids), 'final_record_count': len(known),
            'changed_record_routes': len(changed_record_routes),
            'deleted': len([1 for r in touched.values() if r is None]),
            'affected_facets': len(facet_ops), 'changed_routes': len(set(changed_routes)) + len(filter_routes_touched),
            'rebuilt': rebuilt, 'build_seconds': round(build_secs, 3),
            'write_seconds': round(time.perf_counter() - t0 - build_secs, 3),
            'total_seconds': round(time.perf_counter() - t0, 3),
            'strategy': ('batched_incremental_reconstruction' if chosen == 'batched' else 'targeted_incremental'),
            'strategy_requested': strategy, 'strategy_reason': why, 'strategy_estimates': estimates,
            'build_mode': build_mode, 'clean_fallback': False}


if __name__ == '__main__':
    ap = argparse.ArgumentParser(); ap.add_argument('--changes', required=True); ap.add_argument('--no-build', action='store_true')
    ap.add_argument('--strategy', default='auto', choices=('auto', 'targeted', 'batched', 'clean'))
    ap.add_argument('--records', default=''); ap.add_argument('--docs-dir', default='')
    a = ap.parse_args()
    print(json.dumps(maintain(Path(a.changes), build=not a.no_build, strategy=a.strategy,
                              records_path=a.records or None, docs_dir=a.docs_dir or None)))
