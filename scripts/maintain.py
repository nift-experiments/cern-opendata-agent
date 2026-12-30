#!/usr/bin/env python3
"""Exact incremental metadata maintenance for the CERN Open Data Nift project.

Applies add/update/delete record changes to an existing generated catalogue and
reconciles dependency-affected records, documents, facets, global indexes,
search, sitemap and tracked registrations so output matches a clean rebuild.
"""
from __future__ import annotations
import argparse, gzip, hashlib, json, os, re, subprocess, sys, time
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import prepare as P
from cernlib import read_json, write_json_if_changed, write_text_if_changed, esc, attr
ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT / 'generated'; PUBLIC = ROOT / 'public'; NIFT = '/home/nick/.local/bin/nift'
FACETS = ('type', 'experiment', 'collection', 'category', 'license')


def facet_values(ctx):
    out = set()
    if not ctx:
        return out
    if ctx.get('type_primary'):
        out.add(('type', P.slug(ctx['type_primary'])))
    for e in ctx.get('experiments') or []:
        out.add(('experiment', P.slug(e)))
    for c in ctx.get('collections') or []:
        out.add(('collection', P.slug(c)))
    for c in ctx.get('categories') or []:
        out.add(('category', P.slug(c)))
    if ctx.get('license'):
        out.add(('license', P.slug(ctx['license'])))
    return out


def meta_from_ctx(ctx):
    return {'title': ctx.get('title', ''), 'type': ctx.get('type_primary', ''),
            'experiments': ctx.get('experiments', []), 'doi': ctx.get('doi', ''),
            'license': ctx.get('license', ''), 'files_count': ctx.get('files_count', 0),
            'size': ctx.get('size', 0)}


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
    if not needed:
        return {}
    out = {}
    with gzip.open(path, 'rt', encoding='utf-8') as fh:
        for line in fh:
            i = line.find('\t')
            if i < 0:
                continue
            rid = line[:i]
            if rid in needed:
                out[rid] = json.loads(line[i + 1:])
    return out


def maintain(changes_path: Path, build=True):
    t0 = time.perf_counter()
    raw_changes = json.loads(Path(changes_path).read_text(encoding='utf-8'))
    changes = raw_changes.get('changes', []) if isinstance(raw_changes, dict) else raw_changes
    manifest = P.load_manifest(ROOT)
    if not P.KNOWN_RECIDS and (GEN / 'recids.json').exists():
        P.KNOWN_RECIDS = set(read_json(GEN / 'recids.json', []) or [])
    known_before = set(P.KNOWN_RECIDS)
    known = set(known_before)
    meta = read_json(GEN / 'records-meta.json', {}) or {}
    facets_state = read_json(GEN / 'facets-state.json', {}) or {}
    deps_doc = read_json(GEN / 'deps.json', {}) or {}
    rec_deps = dict(deps_doc.get('records', {}))
    doc_deps = dict(deps_doc.get('docs', {}))
    old_rec_deps = dict(rec_deps)
    old_doc_deps = dict(doc_deps)
    docs_meta = read_json(GEN / 'docs-meta.json', []) or []
    P.KNOWN_DOCS = {str(d.get('slug')) for d in docs_meta}
    idx_path = GEN / 'indexes-data.json'
    cache_path = GEN / 'search-cache.json'
    # Baseline contexts for all touched records.
    touched_ids = {str(ch.get('recid')) for ch in changes}
    old_ctx = {}
    for rid in touched_ids:
        rf = GEN / 'routes' / 'record' / rid / 'index.json'
        if rf.exists():
            try: old_ctx[rid] = json.loads(rf.read_text(encoding='utf-8'))
            except Exception: pass
    # Apply operation semantics to membership and metadata order first.
    touched = {}
    for ch in changes:
        rid = str(ch['recid']); op = ch.get('op', 'update')
        if op == 'delete':
            known.discard(rid); touched[rid] = None; meta.pop(rid, None)
        else:
            rec = ch.get('record')
            if rec is None:
                raise ValueError('change for ' + rid + ' missing raw record')
            known.add(rid); touched[rid] = rec
            if rid not in meta:
                meta[rid] = {}
    P.KNOWN_RECIDS = known
    new_ctx = {}
    changed_routes = []
    changed_record_routes = []
    route_ctx = {}
    # Re-render directly changed records with the post-batch known set.
    for rid, rec in touched.items():
        rf = GEN / 'routes' / 'record' / rid / 'index.json'
        if rec is None:
            if rf.exists(): rf.unlink()
            outp = PUBLIC / 'record' / rid / 'index.html'
            if outp.exists(): outp.unlink()
            stale = ROOT / '.nift' / 'generated' / 'routes' / 'record' / rid
            if stale.exists(): __import__('shutil').rmtree(stale)
            rec_deps.pop(rid, None); meta.pop(rid, None)
            changed_routes.append(f'record/{rid}/index')
            changed_record_routes.append(f'record/{rid}/index')
            continue
        ctx = P.make_record(rec)
        new_ctx[rid] = ctx
        if write_json_if_changed(rf, ctx, compact=True):
            changed_routes.append(ctx['name']); route_ctx[ctx['name']] = ctx
        changed_record_routes.append(ctx['name'])
        rec_deps[rid] = P.ctx_record_deps(ctx)
        meta[rid] = meta_from_ctx(ctx)
    # Persist raw source for directly changed records that have dependencies.
    raw_lines = []
    for rid, rec in touched.items():
        if rec is not None and rec_deps.get(rid):
            raw_lines.append(rid + '\t' + json.dumps(rec, ensure_ascii=False, separators=(',', ':')))
    raw_path = GEN / 'record-raw.jsonl.gz'
    if raw_lines:
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        with open(raw_path, 'ab') as fh:
            fh.write(gzip.compress(('\n'.join(raw_lines) + '\n').encode(), compresslevel=3, mtime=0))
    write_json_if_changed(GEN / 'recids.json', sorted(known), compact=True)
    write_json_if_changed(GEN / 'records-meta.json', {k: meta[k] for k in sorted(meta, key=lambda x: (len(x), x))}, compact=True)
    # Reverse dependencies over the pre-batch rendered graph.
    reverse_rec = defaultdict(set); reverse_doc = defaultdict(set)
    for rid, refs in old_rec_deps.items():
        for ref in refs: reverse_rec[ref].add(rid)
    for slug, refs in old_doc_deps.items():
        for ref in refs: reverse_doc[ref].add(slug)
    membership_changed = known_before ^ known
    rerender_rids = set(); rerender_docs = set()
    for ref in membership_changed:
        for rid in reverse_rec.get(ref, ()):
            if rid in known and rid not in touched:
                rerender_rids.add(rid)
        for slug in reverse_doc.get(ref, ()):
            rerender_docs.add(slug)
    if rerender_rids:
        raw_map = load_raw_for(raw_path, rerender_rids)
        missing = rerender_rids - set(raw_map)
        if missing:
            raise RuntimeError('missing raw dependency records: ' + ','.join(sorted(missing)[:8]))
        for rid in sorted(rerender_rids):
            rec = raw_map[rid]
            ctx = P.make_record(rec)
            new_ctx[rid] = ctx
            rf = GEN / 'routes' / 'record' / rid / 'index.json'
            if write_json_if_changed(rf, ctx, compact=True):
                changed_routes.append(ctx['name']); route_ctx[ctx['name']] = ctx
            rec_deps[rid] = P.ctx_record_deps(ctx)
            meta[rid] = meta_from_ctx(ctx)
    if rerender_docs:
        sources = read_json(GEN / 'doc-sources.json', {}) or {}
        for slug in sorted(rerender_docs):
            src = sources.get(slug)
            if not src:
                raise RuntimeError('missing doc source for dependency rerender: ' + slug)
            ctx = P.make_doc(src['meta'], src['md_text'], slug, src.get('source_path', ''))
            rf = GEN / 'routes' / 'docs' / slug / 'index.json'
            if write_json_if_changed(rf, ctx, compact=True):
                changed_routes.append(ctx['name']); route_ctx[ctx['name']] = ctx
            doc_deps[slug] = sorted(P.html_record_deps(ctx.get('body', '')))
    write_json_if_changed(GEN / 'records-meta.json', {k: meta[k] for k in sorted(meta, key=lambda x: (len(x), x))}, compact=True)
    write_json_if_changed(GEN / 'deps.json', {
        'records': {k: rec_deps[k] for k in sorted(rec_deps)},
        'docs': {k: doc_deps[k] for k in sorted(doc_deps)},
    }, compact=True)
    # Facet memberships and affected filter pages (patched in place for speed).
    facet_ops = {}
    def fop(f, k):
        return facet_ops.setdefault((f, k), {'add': [], 'remove': [], 'rename': []})
    for rid in touched_ids:
        oldc = old_ctx.get(rid)
        newc = new_ctx.get(rid)
        oldf = facet_values(oldc) if oldc else set()
        newf = facet_values(newc) if newc else set()
        for f, k in oldf - newf:
            if oldc: fop(f, k)['remove'].append(rid)
        for f, k in newf - oldf:
            if newc: fop(f, k)['add'].append((rid, newc.get('title', rid)))
        if oldc and newc and oldc.get('title') != newc.get('title'):
            for f, k in oldf & newf:
                fop(f, k)['rename'].append((rid, newc.get('title', rid)))
    affected_filters = set(facet_ops)
    filter_routes_touched = set()
    for f, k in sorted(facet_ops):
        ops = facet_ops[(f, k)]
        fmap = facets_state.setdefault(f, {})
        route = f'records/{f}/{k}/index'
        rf = GEN / 'routes' / (route + '.json')
        filter_routes_touched.add(route)
        if rf.exists():
            ctx = json.loads(rf.read_text(encoding='utf-8'))
            ids = list(ctx.get('ids', []))
            html_s = ctx.get('list_html', '')
            changed = False
            for rid in ops['remove']:
                if rid in ids:
                    ids = [x for x in ids if x != rid]; changed = True
                pat = re.escape(attr(rid)); sp = re.escape(esc(rid))
                newhtml = re.sub(r'<li><a href="/record/' + pat + r'/".*?</a> <span class="rid">#' + sp + r'</span></li>', '', html_s, count=1, flags=re.S)
                if newhtml != html_s: html_s = newhtml
            for rid, title in ops['rename']:
                if rid not in ids: continue
                snippet = f'<li><a href="/record/{attr(rid)}/">{esc(title)}</a> <span class="rid">#{esc(rid)}</span></li>'
                pat = re.escape(attr(rid)); sp = re.escape(esc(rid))
                newhtml = re.sub(r'<li><a href="/record/' + pat + r'/".*?</a> <span class="rid">#' + sp + r'</span></li>', lambda m: snippet, html_s, count=1, flags=re.S)
                if newhtml != html_s: html_s = newhtml; changed = True
            for rid, title in ops['add']:
                if rid in ids: continue
                ids.append(rid); ids.sort(key=lambda x: (len(x), x)); changed = True
                key = (len(rid), rid)
                pos = next((i for i, x in enumerate(ids) if (len(x), x) > key), None)
                snippet = f'<li><a href="/record/{attr(rid)}/">{esc(title)}</a> <span class="rid">#{esc(rid)}</span></li>'
                if pos is None or pos >= len(ids):
                    html_s = html_s.replace('</ul>', snippet + '</ul>', 1)
                else:
                    nxt = ids[pos]
                    needle = f'<li><a href="/record/{attr(nxt)}/"'
                    idx = html_s.find(needle)
                    html_s = html_s[:idx] + snippet + html_s[idx:] if idx >= 0 else html_s.replace('</ul>', snippet + '</ul>', 1)
            if not ids:
                fmap.pop(k, None)
                if rf.exists(): rf.unlink()
                outp = PUBLIC / 'records' / f / k / 'index.html'
                if outp.exists(): outp.unlink()
                stale = ROOT / '.nift' / 'generated' / 'routes' / 'records' / f / k
                if stale.exists(): __import__('shutil').rmtree(stale)
                changed_routes.append(route)
                continue
            fmap[k] = ids
            if changed:
                ctx['ids'] = ids; ctx['count'] = len(ids); ctx['list_html'] = html_s
                ctx['description'] = f'{len(ids)} CERN Open Data records for {f} {k}'
                if write_json_if_changed(rf, ctx, compact=True):
                    changed_routes.append(route); route_ctx[route] = ctx
        else:
            # New facet value: its members can only come from records touched in this batch/state additions.
            ids = sorted(set(x[0] for x in ops['add']), key=lambda x: (len(x), x))
            if not ids:
                continue
            fmap[k] = ids
            ctx = filter_ctx(f, k, ids, meta)
            if write_json_if_changed(rf, ctx, compact=True):
                changed_routes.append(route); route_ctx[route] = ctx
    facets_canon = {f: {k: facets_state.get(f, {})[k] for k in sorted(facets_state.get(f, {}))} for f in FACETS if f in facets_state}
    write_json_if_changed(GEN / 'facets-state.json', facets_canon, compact=True)
    # Recompute global indexes from persistent state (canonical order).
    links = {}
    for facet in FACETS:
        fmap = facets_canon.get(facet, {})
        links[facet] = [{'title': f'{facet.title()}: {key}', 'url': f'/records/{facet}/{key}/', 'count': len(fmap[key])} for key in sorted(fmap)]
    idxdata = {
        'record_count': len(meta),
        'filter_count': sum(len(facets_canon.get(f, {})) for f in FACETS),
        'type_links': links['type'], 'experiment_links': links['experiment'],
        'collection_links': links['collection'][:24], 'category_links': links['category'][:24],
        'total_files': sum(int(m.get('files_count') or 0) for m in meta.values()),
        'total_size': sum(int(m.get('size') or 0) for m in meta.values()),
        'facets': links,
    }
    write_json_if_changed(idx_path, idxdata, compact=True)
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
    # Update public search index directly (entries keyed by public URL).
    pub_search = PUBLIC / 'search-index.json'
    prev_pub = read_json(pub_search, {}) or {'docs': []}
    by_u = {e.get('u'): e for e in prev_pub.get('docs', []) if e.get('u')}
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
    for route in sorted(set(changed_routes)):
        rf = GEN / 'routes' / (route + '.json')
        if not rf.exists():
            by_u.pop(route_url(route), None)
            continue
        ctx = route_ctx.get(route)
        if ctx is None:
            try: ctx = json.loads(rf.read_text(encoding='utf-8'))
            except Exception: continue
        ent = P.search_entry(route, ctx)
        if ent: by_u[ent['u']] = ent
    docs_out = sorted(by_u.values(), key=lambda e: e['u'])
    write_text_if_changed(pub_search, json.dumps({'version': 1, 'docs': docs_out}, ensure_ascii=False, separators=(',', ':')))
        # Exact record/DOI lookup index for the static client.
    rec_map = {rid: f'/record/{rid}/' for rid in sorted(meta)}
    doi_map = {str(meta[rid].get('doi', '')).lower(): f'/record/{rid}/' for rid in sorted(meta) if meta[rid].get('doi')}
    write_json_if_changed(PUBLIC / 'search-exact.json', {'records': rec_map, 'dois': doi_map}, compact=True)
    # Tracked registry rebuilt canonically from state.
    tracked_entries = {}
    for rid, m in meta.items():
        route = f'record/{rid}/index'
        tracked_entries[route] = {'name': route, 'title': m.get('title', rid), 'template': 'templates/record.html'}
    for d in docs_meta:
        route = f'docs/{d["slug"]}/index'
        tracked_entries[route] = {'name': route, 'title': d.get('title', route), 'template': 'templates/doc.html'}
    for facet in FACETS:
        for key in facets_canon.get(facet, {}):
            route = f'records/{facet}/{key}/index'
            tracked_entries[route] = {'name': route, 'title': f'{facet.title()}: {key}', 'template': 'templates/filter.html'}
    for route, tpl in (('index', 'templates/home.html'), ('docs/index', 'templates/doc-index.html'), ('records/index', 'templates/record-index.html')):
        rf = GEN / 'routes' / (route + '.json')
        title = route
        if rf.exists():
            try: title = json.loads(rf.read_text(encoding='utf-8')).get('title', route)
            except Exception: pass
        tracked_entries[route] = {'name': route, 'title': title, 'template': tpl}
    tracked = [tracked_entries[k] for k in sorted(tracked_entries)]
    write_json_if_changed(ROOT / '.nift' / 'tracked.json', {'tracked': tracked})
    # Sitemap rebuilt canonically from state.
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
    # Manifest update for later prepare runs.
    rec_hash = manifest.setdefault('records', {}).setdefault('hash', {})
    for rid, rec in touched.items():
        if rec is None:
            rec_hash.pop(rid, None)
        else:
            rec_hash[rid] = hashlib.sha256(json.dumps(rec, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    manifest['records']['count'] = len(known); manifest['records_sha'] = None
    P.save_manifest(ROOT, manifest)
    build_secs = 0.0; rebuilt = 0
    if build:
        names = sorted({r for r in (set(changed_routes) | filter_routes_touched) if (GEN / 'routes' / (r + '.json')).exists()})
        t = time.perf_counter()
        if names:
            p = subprocess.run([NIFT, 'build'] + names, cwd=ROOT, text=True, capture_output=True)
        else:
            p = subprocess.run([NIFT, 'build'], cwd=ROOT, text=True, capture_output=True)
        build_secs = time.perf_counter() - t
        if p.returncode != 0:
            raise RuntimeError(p.stdout + p.stderr)
        m = re.search(r'(\d+) files? (?:were )?(?:re)?built', p.stdout)
        if m: rebuilt = int(m.group(1))
        elif 'specified files built successfully' in p.stdout:
            m2 = re.search(r'all (\d+) specified', p.stdout); rebuilt = int(m2.group(1)) if m2 else 0
    return {'changes': len(changes), 'changed_record_routes': len(changed_record_routes),
            'deleted': len([1 for r in touched.values() if r is None]),
            'affected_facets': len(affected_filters), 'changed_routes': len(set(changed_routes)) + len(filter_routes_touched),
            'rebuilt': rebuilt, 'build_seconds': round(build_secs, 3),
            'write_seconds': round(time.perf_counter() - t0 - build_secs, 3),
            'total_seconds': round(time.perf_counter() - t0, 3)}


if __name__ == '__main__':
    ap = argparse.ArgumentParser(); ap.add_argument('--changes', required=True); ap.add_argument('--no-build', action='store_true')
    a = ap.parse_args()
    print(json.dumps(maintain(Path(a.changes), build=not a.no_build)))
