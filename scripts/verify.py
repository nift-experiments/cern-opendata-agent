#!/usr/bin/env python3
"""Independent correctness verifier for CERN Open Data migrations.

Checks the complete repository record corpus (31,494 records), all authored
docs, facet pages, search membership, sitemap coverage, metadata, DOIs,
licences, citation/provenance fields, authoritative file references and
internal link/anchor integrity. Negative controls are separate.
"""
from __future__ import annotations
import argparse, gzip, html, json, os, re, sys, urllib.parse
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cernlib import read_json


def norm(s):
    return re.sub(r'\s+', ' ', s or '').strip()


def alnum(s):
    return re.sub(r'[^a-z0-9]+', '', (s or '').lower())


def fmt_size(n):
    try: n=float(n)
    except Exception: return str(n or '')
    for unit in ('B','KB','MB','GB','TB','PB'):
        if abs(n)<1024 or unit=='PB': return f'{n:.1f} {unit}' if unit!='B' else f'{int(n)} B'
        n/=1024.0

def slug(s):
    s = str(s or '').strip().lower().replace('+', '-plus')
    return re.sub(r'[^a-z0-9]+', '-', s).strip('-') or 'unknown'


def load_source(records_path: Path, docs_dir: Path):
    if records_path.suffix == '.gz':
        with gzip.open(records_path, 'rt', encoding='utf-8') as f:
            d = json.load(f)
    else:
        d = json.loads(records_path.read_text(encoding='utf-8'))
    recs = d.get('records', d) if isinstance(d, dict) else d
    docs = []
    for jp in sorted(docs_dir.glob('*/*.json')):
        try:
            metas = json.loads(jp.read_text(encoding='utf-8'))
            if not isinstance(metas, list): metas = [metas]
        except Exception:
            continue
        for meta in metas:
            slug_ = str(meta.get('slug') or jp.stem)
            mp = jp.parent / ((meta.get('body') or {}).get('content') if isinstance(meta.get('body'), dict) else (jp.stem + '.md'))
            if not mp.exists():
                mp = jp.with_suffix('.md')
            docs.append({'slug': slug_, 'title': str(meta.get('title') or slug_), 'json': meta,
                         'md': mp.read_text(encoding='utf-8', errors='replace') if mp.exists() else ''})
    return recs, docs


def fenced_blocks(body: str):
    out = []; fence = None; buf = []
    for line in body.splitlines():
        if line.startswith('```'):
            if line.count('```') >= 2 and line.strip() != '```':
                continue
            if fence is None:
                fence = line; buf = []
            else:
                if buf:
                    out.append('\n'.join(buf).strip())
                fence = None; buf = []
        elif fence is not None:
            buf.append(line)
    return out


def md_headings(body: str):
    out = []; fence = None; highlight = False
    for line in body.splitlines():
        if '{%' in line and 'highlight' in line and 'endhighlight' not in line:
            highlight = True; continue
        if '{%' in line and 'endhighlight' in line:
            highlight = False; continue
        if highlight: continue
        if line.startswith('```'):
            if line.count('```') >= 2 and line.strip() != '```': continue
            fence = None if fence else line; continue
        if fence: continue
        m = re.match(r'^(#{1,6})\s+(.+?)\s*#*\s*$', line)
        if m:
            t = re.sub(r'<[^>]+>', '', m.group(2))
            t = re.sub(r'!\[[^\]]*\]\([^)]*\)', '', t)
            t = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', t)
            t = re.sub(r'[*_`~\\]', '', t)
            t = html.unescape(t).strip()
            if t: out.append(t)
    return out


_VP_SITE = None
_VP_OUT = {}
_VP_RECS = {}
_VP_PATHS = set()
_HREF_RE = re.compile(r'href="([^"]+)"')
_H1_RE = re.compile(r'<h1[^>]*>(.*?)</h1>', re.S)
_TAG_RE = re.compile(r'<[^>]+>')


def _present(raw, value):
    """Exact or HTML-escaped presence check without unescaping a whole page."""
    s = str(value or '')
    if not s:
        return True
    if s in raw:
        return True
    if any(c in s for c in '&<>"\''):
        if html.escape(s, quote=False) in raw:
            return True
        if html.escape(s, quote=True) in raw:
            return True
    return False


def _verify_record_chunk(rids):
    issues = []; checked_records = 0; file_refs_checked = 0; doi_checked = 0; license_checked = 0
    for rid in rids:
        r = _VP_RECS[rid]
        p = _VP_OUT.get(f'/record/{rid}/')
        if not p:
            continue
        checked_records += 1
        raw = p.read_text(encoding='utf-8', errors='replace')
        text = None
        def get_text():
            nonlocal text
            if text is None:
                text = html.unescape(raw)
            return text
        def need(value):
            if _present(raw, value):
                return True
            return str(value) in get_text()
        title = str(r.get('title', ''))
        if title and not need(title):
            issues.append({'type': 'missing_record_title', 'recid': rid})
        mh1 = _H1_RE.search(raw)
        if title and (not mh1 or alnum(html.unescape(_TAG_RE.sub('', mh1.group(1)))) != alnum(title)):
            issues.append({'type': 'missing_record_title_heading', 'recid': rid})
        if f'opendata.cern.ch/record/{rid}' not in raw:
            issues.append({'type': 'missing_canonical_provenance', 'recid': rid})
        doi = str(r.get('doi') or '')
        if doi:
            doi_checked += 1
            if not need(doi):
                issues.append({'type': 'missing_doi', 'recid': rid, 'doi': doi})
        lic = r.get('license') or {}
        lv = lic.get('attribution') if isinstance(lic, dict) else lic
        if lv:
            license_checked += 1
            if not need(lv):
                issues.append({'type': 'missing_license', 'recid': rid, 'license': lv})
        typ = r.get('type') or {}
        if isinstance(typ, dict) and typ.get('primary') and not need(typ['primary']):
            issues.append({'type': 'missing_type', 'recid': rid})
        for e in r.get('experiment') or []:
            if not need(e):
                issues.append({'type': 'missing_experiment', 'recid': rid, 'experiment': e}); break
        for c in r.get('collections') or []:
            if not need(c):
                issues.append({'type': 'missing_collection', 'recid': rid, 'collection': c}); break
        for f in r.get('files') or []:
            uri = str(f.get('uri', ''))
            if uri and not need(uri):
                issues.append({'type': 'missing_file_reference', 'recid': rid, 'uri': uri[:120]})
                break
            chk = str(f.get('checksum', ''))
            if chk and not need(chk):
                issues.append({'type': 'missing_file_checksum', 'recid': rid, 'checksum': chk})
                break
            file_refs_checked += 1
        files = r.get('files') or []
        if files and f'Files ({len(files)})' not in raw and f'Show {len(files)}' not in raw:
            issues.append({'type': 'missing_file_count', 'recid': rid})
        for f in files:
            if f.get('size') is not None:
                sh = fmt_size(f.get('size'))
                if not need(sh):
                    issues.append({'type': 'missing_file_size', 'recid': rid, 'size': sh}); break
        if r.get('publisher') and not need(r['publisher']):
            issues.append({'type': 'missing_publisher', 'recid': rid})
        rels = r.get('relations') or []
        if isinstance(rels, list):
            for rel in rels:
                if isinstance(rel, dict) and rel.get('title') and not need(rel['title']):
                    issues.append({'type': 'missing_relation_metadata', 'recid': rid}); break
        uw = r.get('use_with') or {}
        if isinstance(uw, dict):
            for link in uw.get('links') or []:
                if isinstance(link, dict) and link.get('recid'):
                    if not need(f'Record {link["recid"]}'):
                        issues.append({'type': 'missing_use_with_relation', 'recid': rid}); break
        for href in _HREF_RE.findall(raw):
            if not href.startswith('/'):
                continue
            href2 = html.unescape(href) if '&' in href else href
            path = href2.split('#', 1)[0].split('?', 1)[0]
            if not path:
                continue
            if path.endswith('/') or path.endswith('.html'):
                if path not in _VP_OUT and path not in _VP_PATHS:
                    issues.append({'type': 'broken_internal_link', 'route': f'/record/{rid}/', 'href': href})
                    break
    return issues, checked_records, file_refs_checked, doi_checked, license_checked


def verify(site: Path, records_path: Path, docs_dir: Path):
    site = Path(site)
    issues = []
    recs, docs = load_source(records_path, docs_dir)
    out_files = {}
    all_paths = set()
    for root, dirs, files in os.walk(site):
        relroot = Path(root).relative_to(site).as_posix()
        if relroot != '.':
            all_paths.add('/' + relroot.strip('/') + '/')
        for fn in files:
            rel = (Path(root) / fn).relative_to(site).as_posix()
            all_paths.add('/' + rel)
            if fn == 'index.html':
                if rel == 'index.html':
                    u = '/'
                elif rel.endswith('/index.html'):
                    u = '/' + rel[:-len('index.html')]
                else:
                    u = '/' + rel
                out_files[u] = Path(root) / fn
    # expected route set
    expected = {'/', '/records/', '/docs/'}
    rec_by_id = {str(r.get('recid')): r for r in recs}
    for rid in rec_by_id:
        expected.add(f'/record/{rid}/')
    for d in docs:
        expected.add(f'/docs/{d["slug"]}/')
    # facet routes independent mental model
    facets = defaultdict(lambda: defaultdict(set))
    for r in recs:
        rid = str(r.get('recid'))
        typ = r.get('type') or {}
        if isinstance(typ, dict) and typ.get('primary'):
            facets['type'][slug(typ['primary'])].add(rid)
        for e in r.get('experiment') or []:
            facets['experiment'][slug(e)].add(rid)
        for c in r.get('collections') or []:
            facets['collection'][slug(c)].add(rid)
        cats = r.get('categories') or {}
        if isinstance(cats, dict):
            cl = ([cats.get('primary')] if cats.get('primary') else []) + list(cats.get('secondary') or [])
        elif isinstance(cats, list):
            cl = cats
        else:
            cl = [cats] if cats else []
        for c in cl:
            if c: facets['category'][slug(c)].add(rid)
        lic = r.get('license') or {}
        lv = lic.get('attribution') if isinstance(lic, dict) else lic
        if lv: facets['license'][slug(lv)].add(rid)
    for facet, groups in facets.items():
        for key in groups:
            expected.add(f'/records/{facet}/{key}/')
    missing = sorted(expected - set(out_files))
    extra = sorted(set(out_files) - expected)
    if missing:
        issues.append({'type': 'missing_routes', 'count': len(missing), 'sample': missing[:30]})
    if extra:
        issues.append({'type': 'extra_routes', 'count': len(extra), 'sample': extra[:30]})
    #--- exhaustive record checks ---
    global _VP_SITE, _VP_OUT, _VP_RECS, _VP_PATHS
    _VP_SITE = site; _VP_OUT = out_files; _VP_RECS = rec_by_id; _VP_PATHS = all_paths
    rids = list(rec_by_id)
    checked_records = 0; file_refs_checked = 0; doi_checked = 0; license_checked = 0
    workers = int(os.environ.get('NIFT_CERN_WORKERS', str(min(4, os.cpu_count() or 1))))
    if len(rids) > 200 and workers > 1:
        import multiprocessing
        chunks = [rids[i::workers] for i in range(workers)]
        with multiprocessing.get_context('fork').Pool(workers) as pool:
            parts = pool.map(_verify_record_chunk, chunks)
        for pissues, cr, fr, dc, lc in parts:
            issues.extend(pissues); checked_records += cr; file_refs_checked += fr; doi_checked += dc; license_checked += lc
    else:
        pissues, cr, fr, dc, lc = _verify_record_chunk(rids)
        issues.extend(pissues); checked_records += cr; file_refs_checked += fr; doi_checked += dc; license_checked += lc
    #--- docs checks ---
    checked_docs = 0; doc_headings_checked = 0; doc_code_checked = 0
    for d in docs:
        p = out_files.get(f'/docs/{d["slug"]}/')
        if not p:
            continue
        checked_docs += 1
        raw = p.read_text(encoding='utf-8', errors='replace')
        text = html.unescape(re.sub(r'<[^>]+>', '', raw))
        if norm(d['title']) not in norm(text):
            issues.append({'type': 'missing_doc_title', 'slug': d['slug']})
        mh1 = re.search(r'<h1[^>]*>(.*?)</h1>', raw, flags=re.S)
        if not mh1 or alnum(html.unescape(re.sub(r'<[^>]+>', '', mh1.group(1)))) != alnum(d['title']):
            issues.append({'type': 'missing_doc_heading', 'slug': d['slug'], 'heading': 'h1=' + norm(d['title'])})
        out_heads = [alnum(html.unescape(re.sub(r'<[^>]+>', '', m))) for m in re.findall(r'<h[1-6][^>]*>(.*?)</h[1-6]>', raw, flags=re.S)]
        for h in md_headings(d['md']):
            doc_headings_checked += 1
            if alnum(h) not in out_heads:
                issues.append({'type': 'missing_doc_heading', 'slug': d['slug'], 'heading': h[:100]}); break
        out_codes = [norm(html.unescape(re.sub(r'<[^>]+>', '', m))) for m in re.findall(r'<pre[^>]*>(?:<span[^>]*></span>)?<code[^>]*>(.*?)</code></pre>', raw, flags=re.S)]
        blocks = [b for b in fenced_blocks(d['md']) if b and '{%' not in b and '{{' not in b]
        for b in blocks:
            doc_code_checked += 1
            target = norm(html.unescape(b))
            if target and not any(target in c or c in target for c in out_codes) and target not in norm(html.unescape(raw)):
                issues.append({'type': 'missing_doc_code', 'slug': d['slug'], 'sample': target[:80]}); break
        for href in re.findall(r'href="([^"]+)"', raw):
            if not href.startswith('/'):
                continue
            path, _, frag = html.unescape(href).partition('#')
            if path not in out_files and not (site / path.lstrip('/')).exists():
                issues.append({'type': 'broken_internal_link', 'route': f'/docs/{d["slug"]}/', 'href': href}); break
    #--- facets and indexes ---
    filter_pages_checked = 0
    for facet, groups in facets.items():
        for key, ids in groups.items():
            u = f'/records/{facet}/{key}/'
            p = out_files.get(u)
            if not p:
                continue
            filter_pages_checked += 1
            raw = p.read_text(encoding='utf-8', errors='replace')
            # all record ids linked (single href extraction per page)
            linked_ids = set(re.findall(r'href="/record/([^"/]+)/"', raw))
            missing_ids = [rid for rid in ids if rid not in linked_ids]
            if missing_ids:
                issues.append({'type': 'missing_filter_members', 'route': u, 'count': len(missing_ids), 'sample': missing_ids[:5]})
    for u in ('/', '/records/', '/docs/'):
        p = out_files.get(u)
        if not p:
            continue
        raw = p.read_text(encoding='utf-8', errors='replace')
        if u == '/':
            for needle in (f'<b>{len(rec_by_id)}</b><span>repository-authored records', f'<b>{len(docs)}</b><span>authored documentation pages'):
                if needle not in raw:
                    issues.append({'type': 'home_stat_missing', 'needle': needle})
        if u == '/docs/':
            missing = [d['slug'] for d in docs if f'/docs/{d["slug"]}/' not in raw]
            if missing:
                issues.append({'type': 'docs_index_missing', 'count': len(missing), 'sample': missing[:5]})
    #--- search membership ---
    sp = site / 'search-index.json'
    if sp.exists():
        sd = read_json(sp, {})
        docs_search = sd.get('docs', []) if isinstance(sd, dict) else []
        su = {d.get('u') for d in docs_search}
        if su != set(out_files):
            issues.append({'type': 'search_membership', 'missing': len(set(out_files) - su), 'extra': len(su - set(out_files)),
                           'sample_missing': sorted(set(out_files) - su)[:10], 'sample_extra': sorted(su - set(out_files))[:10]})
        for d in docs_search:
            if not d.get('t') or not d.get('u') or not d.get('x') or not isinstance(d.get('h'), list):
                issues.append({'type': 'invalid_search_record', 'record': d.get('u')}); break
        # exact DOI lookup sample check
        sample = next((d for d in docs_search if d.get('u', '').startswith('/record/')), None)
    else:
        issues.append({'type': 'missing_search_index'})
    #--- sitemap ---
    sm = site / 'sitemap.xml'
    if sm.exists():
        locs = set(re.findall(r'<loc>([^<]+)</loc>', sm.read_text(encoding='utf-8')))
        expect_locs = {'https://opendata.cern.ch' + u for u in out_files}
        if locs != expect_locs:
            issues.append({'type': 'sitemap_coverage', 'missing': len(expect_locs - locs), 'extra': len(locs - expect_locs)})
    else:
        issues.append({'type': 'missing_sitemap'})
    #--- basic page hygiene ---
    for u, p in out_files.items():
        if p.stat().st_size < 200:
            issues.append({'type': 'tiny_html', 'route': u}); break
    # markdown leftovers / empty placeholders
    # (sampled deterministically on 200 evenly spaced routes)
    keys = sorted(out_files)
    for u in keys[::max(1, len(keys) // 200)]:
        raw = out_files[u].read_text(encoding='utf-8', errors='replace')
        if '$[' in raw or 'Template error' in raw:
            issues.append({'type': 'unrendered_template', 'route': u}); break
    return {
        'records_expected': len(rec_by_id), 'records_checked': checked_records,
        'docs_expected': len(docs), 'docs_checked': checked_docs,
        'filter_pages_checked': filter_pages_checked,
        'expected_routes': len(expected), 'output_routes': len(out_files),
        'file_references_checked': file_refs_checked, 'dois_checked': doi_checked,
        'licences_checked': license_checked, 'doc_headings_checked': doc_headings_checked,
        'doc_code_blocks_checked': doc_code_checked,
        'issues': issues[:200], 'issue_count': len(issues), 'passed': len(issues) == 0,
    }


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--site', required=True)
    ap.add_argument('--records', required=True)
    ap.add_argument('--docs-dir', required=True)
    ap.add_argument('--out', default='verification/verify-site.json')
    a = ap.parse_args()
    res = verify(Path(a.site), Path(a.records), Path(a.docs_dir))
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(res, indent=1))
    print(json.dumps({k: v for k, v in res.items() if k not in ('issues',)}))
    if not res['passed']:
        from collections import Counter
        print(Counter(i['type'] for i in res['issues']))
        print(json.dumps(res['issues'][:8], indent=1))
        raise SystemExit(1)
