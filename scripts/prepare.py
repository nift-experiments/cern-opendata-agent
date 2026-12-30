#!/usr/bin/env python3
"""Deterministic metadata preparation for the CERN Open Data Portal migration.

Reads a pinned compact extraction of cernopendata/opendata.cern.ch records and
docs, and emits Nift route contexts, filter pages, search index, sitemaps and
agent indexes. Authoritative data files remain upstream and are never fetched.
"""
from __future__ import annotations
import argparse, gzip, hashlib, html, json, os, re, sys, time
from pathlib import Path
from collections import Counter, defaultdict

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cernlib import (read_json, write_json_if_changed, write_text_if_changed,
                     write_bytes_if_changed, sha256_file, sha256_bytes,
                     load_manifest, save_manifest, esc, attr, strip_tags)
try:
    import markdown
except Exception as exc:
    raise SystemExit('Python-Markdown required') from exc

ROOT = Path(__file__).resolve().parents[1]
MODE = (read_json(ROOT / 'mode.json', {}) or {}).get('mode', 'faithful')
GEN = ROOT / 'generated'; PUBLIC = ROOT / 'public'
META = read_json(ROOT / 'source' / 'upstream.json', {}) or {}
KNOWN_DOCS = set()
KNOWN_RECIDS = set()
MD_EXT = ['extra', 'toc', 'sane_lists', 'admonition', 'pymdownx.superfences', 'pymdownx.highlight', 'pymdownx.arithmatex', 'attr_list']
MD_CONF = {'toc': {'permalink': False}, 'pymdownx.highlight': {'use_pygments': True, 'guess_lang': False}, 'pymdownx.arithmatex': {'generic': True}}


def fmt_size(n):
    try:
        n = float(n)
    except Exception:
        return str(n or '')
    for unit in ('B', 'KB', 'MB', 'GB', 'TB', 'PB'):
        if abs(n) < 1024 or unit == 'PB':
            return f'{n:.1f} {unit}' if unit != 'B' else f'{int(n)} B'
        n /= 1024.0


def slug(s):
    s = str(s or '').strip().lower()
    s = s.replace('+', '-plus')
    s = re.sub(r'[^a-z0-9]+', '-', s).strip('-')
    return s or 'unknown'


def local_urls(htmltext: str):
    """Give CERN Open Data internal links their published trailing-slash routes."""
    def fix(m):
        tag, q, val = m.group(1), m.group(2), m.group(3)
        # Authoritative file/download endpoints remain on the upstream portal.
        if val.startswith(('/search', '/visualise/', '/getting-started/', '/glossary/', '/doc/', '/VM/')):
            return f'{tag}={q}https://opendata.cern.ch{val}{q}'
        if re.match(r'^/(record|docs)/[^/]+/(files|export|metadata)/', val):
            return f'{tag}={q}https://opendata.cern.ch{val}{q}'
        if val.startswith('/docs/'):
            path, sep, frag = val.partition('#')
            mdoc = re.match(r'^/docs/([^/]+)', path)
            if mdoc and KNOWN_DOCS and mdoc.group(1) not in KNOWN_DOCS:
                return f'{tag}={q}https://opendata.cern.ch{val}{q}'
            if not val.endswith('/') and not path.endswith('/'):
                return f'{tag}={q}{path.rstrip("/")}/{sep + frag}{q}'
            return m.group(0)
        if val.startswith('/record/'):
            path, sep, frag = val.partition('#')
            mrec = re.match(r'^/record/([^/]+)', path)
            if mrec and KNOWN_RECIDS and mrec.group(1) not in KNOWN_RECIDS and path.count('/') <= 2:
                return f'{tag}={q}https://opendata.cern.ch{val}{q}'
            if path.count('/') <= 2:
                if not val.endswith('/'):
                    return f'{tag}={q}{path.rstrip("/")}/{sep + frag}{q}'
                return m.group(0)
            return f'{tag}={q}https://opendata.cern.ch{val}{q}'
        return m.group(0)
    return re.sub(r'\b(href|src)=(["\'])([^"\']*)\2', fix, htmltext)


def load_records(path: Path):
    path = Path(path)
    if path.suffix == '.gz':
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            d = json.load(f)
    else:
        d = json.loads(path.read_text(encoding='utf-8'))
    if isinstance(d, dict) and 'records' in d:
        return d['records'], d
    return d, {'records': d}


def val(v):
    if isinstance(v, dict):
        return v.get('primary') or v.get('name') or v.get('content') or json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return ', '.join(str(val(x)) for x in v)
    return str(v or '')


def rich_html(v, depth=0):
    if v is None or depth > 5:
        return ''
    if isinstance(v, str):
        if v.startswith('/docs/'):
            slug_m = re.match(r'^/docs/([^/]+)', v)
            if slug_m and KNOWN_DOCS and slug_m.group(1) not in KNOWN_DOCS:
                return f'<a href="{attr("https://opendata.cern.ch" + v)}">{esc(v)}</a>'
            u = v if v.endswith('/') else v.rstrip('/') + '/'
            return f'<a href="{attr(u)}">{esc(v)}</a>'
        if v.startswith('/record/'):
            rec_m = re.match(r'^/record/([^/]+)', v)
            if rec_m and KNOWN_RECIDS and rec_m.group(1) not in KNOWN_RECIDS:
                return f'<a href="{attr("https://opendata.cern.ch" + v)}">{esc(v)}</a>'
            if v.count('/') <= 2:
                u = v if v.endswith('/') else v.rstrip('/') + '/'
                return f'<a href="{attr(u)}">{esc(v)}</a>'
            return f'<a href="{attr("https://opendata.cern.ch" + v)}">{esc(v)}</a>'
        if v.startswith(('http://', 'https://')):
            return f'<a href="{attr(v)}">{esc(v)}</a>'
        # escape only if it does not already look like intentional HTML
        if re.search(r'<[a-z][^>]*>', v, flags=re.I):
            return local_urls(v)
        return esc(v)
    if isinstance(v, (int, float)):
        return esc(str(v))
    if isinstance(v, list):
        return '<ul>' + ''.join(f'<li>{rich_html(x, depth + 1)}</li>' for x in v) + '</ul>'
    if isinstance(v, dict):
        if 'recid' in v and len(v) <= 3 and not v.get('title'):
            rid = str(v['recid'])
            if KNOWN_RECIDS and rid not in KNOWN_RECIDS:
                return f'<a href="https://opendata.cern.ch/record/{attr(rid)}">Record {esc(rid)} (upstream)</a>'
            return f'<a href="/record/{attr(rid)}/">Record {esc(rid)}</a>'
        if 'url' in v and len(v) == 1:
            u = str(v['url'])
            return f'<a href="{attr(u)}">{esc(u)}</a>'
        parts = []
        if v.get('description'):
            parts.append(f'<p>{rich_html(v["description"], depth + 1)}</p>')
        if v.get('title'):
            parts.append(f'<p>{esc(str(v["title"]))}</p>')
        for key in ('links', 'files'):
            if isinstance(v.get(key), list):
                parts.append(rich_html(v[key], depth + 1))
        for k, x in v.items():
            if k in ('description', 'links', 'files', 'title'):
                continue
            if isinstance(x, (dict, list)):
                # special handling for relation objects
                if isinstance(x, list) and all(isinstance(e, dict) and 'recid' in e for e in x):
                    def _refl(e):
                        rr = str(e['recid'])
                        if KNOWN_RECIDS and rr not in KNOWN_RECIDS:
                            return f'<a href="https://opendata.cern.ch/record/{attr(rr)}">Record {esc(rr)} (upstream)</a>'
                        return f'<a href="/record/{attr(rr)}/">Record {esc(rr)}</a>'
                    parts.append('<ul>' + ''.join(f'<li>{_refl(e)}</li>' for e in x) + '</ul>')
                elif isinstance(x, str) and x.startswith(('/docs/', '/record/', 'http')):
                    parts.append(f'<p>{esc(k)}: <a href="{attr(x)}">{esc(x)}</a></p>')
                else:
                    parts.append(f'<p><strong>{esc(k)}:</strong> {rich_html(x, depth + 1)}</p>')
            elif x:
                parts.append(f'<p><strong>{esc(k)}:</strong> {rich_html(x, depth + 1)}</p>')
        return ''.join(parts)
    return esc(str(v))


def make_record(rec):
    rid = str(rec.get('recid'))
    title = str(rec.get('title', ''))
    abstract = rec.get('abstract') or {}
    adesc = abstract.get('description', '') if isinstance(abstract, dict) else str(abstract)
    if adesc and not re.search(r'<[a-z][^>]*>', adesc, flags=re.I):
        adesc = '<p>' + esc(adesc) + '</p>'
    adesc = local_urls(adesc)
    typ = rec.get('type') or {}
    if isinstance(typ, dict):
        tprimary = str(typ.get('primary', '')); tsecondary = [str(x) for x in (typ.get('secondary') or [])]
    else:
        tprimary = str(typ); tsecondary = []
    exps = [str(x) for x in (rec.get('experiment') or [])]
    collab = rec.get('collaboration') or {}
    collab_name = collab.get('name', '') if isinstance(collab, dict) else str(collab)
    collab_recid = str(collab.get('recid', '')) if isinstance(collab, dict) else ''
    lic = rec.get('license') or {}
    lic_val = lic.get('attribution', '') if isinstance(lic, dict) else str(lic)
    license_urls = {'CC0-1.0': 'https://creativecommons.org/publicdomain/zero/1.0/', 'GPL-3.0-only': 'https://www.gnu.org/licenses/gpl-3.0.html', 'MIT': 'https://opensource.org/license/mit', 'Apache-2.0': 'https://www.apache.org/licenses/LICENSE-2.0'}
    cats = rec.get('categories') or {}
    if isinstance(cats, dict):
        cat_list = ([str(cats.get('primary'))] if cats.get('primary') else []) + [str(x) for x in (cats.get('secondary') or [])]
    elif isinstance(cats, list):
        cat_list = [str(x) for x in cats]
    else:
        cat_list = [str(cats)] if cats else []
    cols = [str(x) for x in (rec.get('collections') or [])]
    dist = rec.get('distribution') or {}
    dist = dist if isinstance(dist, dict) else {}
    files = []
    for f in rec.get('files') or []:
        if isinstance(f, dict):
            files.append({'uri': str(f.get('uri', '')), 'checksum': str(f.get('checksum', '')), 'size': f.get('size', 0), 'size_h': fmt_size(f.get('size', 0))})
    # related link groups
    relation_blocks = []
    if isinstance(abstract, dict) and abstract.get('links'):
        relation_blocks.append(('Abstract links', rich_html(abstract['links'])))
    if rec.get('usage'):
        relation_blocks.append(('Usage', rich_html(rec['usage'])))
    if rec.get('use_with'):
        relation_blocks.append(('Use with', rich_html(rec['use_with'])))
    if rec.get('relations'):
        relation_blocks.append(('Relations', rich_html(rec['relations'])))
    if rec.get('links'):
        relation_blocks.append(('Links', rich_html(rec['links'])))
    if rec.get('source_code_repository'):
        relation_blocks.append(('Source code repository', rich_html(rec['source_code_repository'])))
    if collab_recid:
        href = f'https://opendata.cern.ch/record/{collab_recid}' if (KNOWN_RECIDS and collab_recid not in KNOWN_RECIDS) else f'/record/{collab_recid}/'
        collab_link = f'<a href="{attr(href)}">#{esc(collab_recid)}</a>'
        relation_blocks.append(('Collaboration', f'<a href="{attr(href)}">Record {esc(collab_recid)}</a>'))
    else:
        collab_link = ''
    known = {'recid', 'title', 'title_additional', 'abstract', 'type', 'experiment', 'collaboration', 'accelerator',
             'date_published', 'date_created', 'date_reprocessed', 'publisher', 'doi', 'license', 'keywords', 'categories',
             'collections', 'distribution', 'files', 'use_with', 'usage', 'links', 'relations', 'source_code_repository'}
    extras = []
    for k in sorted(rec):
        if k in known or rec.get(k) in (None, '', [], {}):
            continue
        extras.append({'label': k.replace('_', ' '), 'html': rich_html(rec[k])})
    authors = rec.get('authors') or []
    citation_parts = []
    if authors:
        names = []
        for a in authors:
            if isinstance(a, dict):
                names.append(str(a.get('name', '')))
            else:
                names.append(str(a))
        citation_parts.append(', '.join(n for n in names if n))
    citation_parts.append(title)
    citation_parts.append(f"CERN Open Data Portal ({rec.get('date_published', '')})")
    if rec.get('doi'):
        citation_parts.append(f"DOI: {rec['doi']}")
    citation = '. '.join(x for x in citation_parts if x)
    jsonld_obj = {
        '@context': 'https://schema.org', '@type': 'Dataset' if tprimary == 'Dataset' else 'CreativeWork',
        'name': title, 'description': strip_tags(adesc)[:500],
        'identifier': rid, 'url': f'https://opendata.cern.ch/record/{rid}',
    }
    if rec.get('doi'):
        jsonld_obj['identifier'] = [rid, f"https://doi.org/{rec['doi']}"]
    if rec.get('license') and lic_val:
        jsonld_obj['license'] = license_urls.get(lic_val, lic_val)
    if rec.get('date_published'):
        jsonld_obj['datePublished'] = str(rec.get('date_published'))
    if authors:
        jsonld_obj['creator'] = [{'@type': 'Person', 'name': (a.get('name') if isinstance(a, dict) else str(a))} for a in authors]
    return {
        'kind': 'record', 'recid': rid, 'title': title, 'title_additional': rec.get('title_additional', ''),
        'type_secondary_html': ' · '.join(esc(t) for t in tsecondary),
        'experiments_html': ', '.join(f'<a href="/records/experiment/{attr(slug(e))}/">{esc(e)}</a>' for e in exps),
        'collections_html': ', '.join(f'<a href="/records/collection/{attr(slug(c))}/">{esc(c)}</a>' for c in cols),
        'categories_html': ', '.join(esc(c) for c in cat_list),
        'keywords_html': ', '.join(esc(k) for k in ([str(x) for x in (rec.get('keywords') or []) if x])),
        'date_created_text': ', '.join(str(x) for x in (rec.get('date_created', []) if isinstance(rec.get('date_created'), list) else [rec.get('date_created')]) if x),
        'formats_text': ', '.join(str(x) for x in (dist.get('formats') or [])),
        'name': f'record/{rid}/index', 'url': f'/record/{rid}/', 'canonical': f'https://opendata.cern.ch/record/{rid}',
        'description': strip_tags(adesc)[:300], 'abstract_html': adesc,
        'type_primary': tprimary, 'type_secondary': tsecondary,
        'experiments': exps, 'collaboration': collab_name, 'collaboration_recid': collab_recid, 'collaboration_html': collab_link,
        'accelerator': str(rec.get('accelerator', '')), 'date_published': str(rec.get('date_published', '')),
        'date_created': rec.get('date_created', []), 'date_reprocessed': str(rec.get('date_reprocessed', '')),
        'publisher': str(rec.get('publisher', 'CERN Open Data Portal')),
        'doi': str(rec.get('doi', '')), 'license': str(lic_val),
        'license_url': license_urls.get(str(lic_val), ''),
        'keywords': [str(x) for x in (rec.get('keywords') or []) if x],
        'categories': cat_list, 'collections': cols,
        'formats': [str(x) for x in (dist.get('formats') or [])],
        'number_events': dist.get('number_events', ''), 'number_files': dist.get('number_files', len(files)),
        'size': dist.get('size', sum(int(f.get('size') or 0) for f in files)), 'size_h': fmt_size(dist.get('size', sum(int(f.get('size') or 0) for f in files))),
        'files': files, 'files_count': len(files),
        'files_checksums': ' '.join(f.get('checksum', '') for f in files[:0]),
        'relation_blocks': [{'label': l, 'html': h} for l, h in relation_blocks],
        'extras': extras, 'authors': authors, 'citation': citation,
        'jsonld': json.dumps(jsonld_obj, ensure_ascii=False).replace('</', '<\\/'),
        'source_url': f"https://github.com/cernopendata/opendata.cern.ch/blob/{META.get('commit','')}/data/records/",
        'record_hash': sha256_bytes(json.dumps(rec, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()),
    }


def convert_docs(docs_dir: Path, cached_routes=None):
    cached_routes = cached_routes or {}
    out = []
    for jp in sorted(docs_dir.glob('*/*.json')):
        try:
            metas = json.loads(jp.read_text(encoding='utf-8'))
        except Exception:
            continue
        if not isinstance(metas, list):
            metas = [metas]
        for meta in metas:
            slug_ = str(meta.get('slug') or jp.stem)
            body_meta = meta.get('body') or {}
            content_name = body_meta.get('content') if isinstance(body_meta, dict) else None
            mp = jp.parent / (content_name or (jp.stem + '.md'))
            if not mp.exists():
                mp = jp.with_suffix('.md')
            md_text = mp.read_text(encoding='utf-8', errors='replace') if mp.exists() else ''
            doc_hash = sha256_bytes((md_text + json.dumps(meta, sort_keys=True)).encode())
            cached = cached_routes.get(slug_)
            if cached and cached.get('doc_hash') == doc_hash and cached.get('body'):
                rec = dict(cached)
                rec['source_path'] = jp.relative_to(docs_dir).as_posix()
                out.append(rec)
                continue
            md = markdown.Markdown(extensions=MD_EXT, extension_configs=MD_CONF)
            body = md.convert(md_text)
            # Repair two malformed upstream link patterns before canonicalising URLs.
            body = re.sub(r'href=/"(/[^"]+)"', r'href="\1"', body)
            body = re.sub(r'href="(/[^"<>\s]+)>', r'href="\1">', body)
            body = local_urls(body)
            title = str(meta.get('title') or slug_)
            out.append({
                'kind': 'doc', 'slug': slug_, 'title': title, 'doc_type': val(meta.get('type', '')),
                'experiments': [str(x) for x in (meta.get('experiment') or [])],
                'tags': [str(x) for x in (meta.get('tags') or [])],
                'author': str(meta.get('author', '')),
                'date_published': str(meta.get('date_published', '')),
                'description': strip_tags(str((meta.get('short_description') or {}).get('content', '') if isinstance(meta.get('short_description'), dict) else meta.get('short_description', '')))[:300],
                'body': body, 'name': f'docs/{slug_}/index', 'url': f'/docs/{slug_}/',
                'canonical': f'https://opendata.cern.ch/docs/{slug_}',
                'source_path': jp.relative_to(docs_dir).as_posix(),
                'doc_hash': doc_hash,
            })
    # de-duplicate same slug (keep newest source path stable sorted)
    dedup = {}
    for d in out:
        dedup[d['slug']] = d
    return list(dedup.values())


def filter_definitions(records):
    facets = {'type': defaultdict(list), 'experiment': defaultdict(list), 'collection': defaultdict(list), 'category': defaultdict(list), 'license': defaultdict(list)}
    for r in records:
        rid = str(r['recid'])
        if r.get('type_primary'):
            facets['type'][slug(r['type_primary'])].append(rid)
        for e in r.get('experiments', []):
            facets['experiment'][slug(e)].append(rid)
        for c in r.get('collections', []):
            facets['collection'][slug(c)].append(rid)
        for c in r.get('categories', []):
            facets['category'][slug(c)].append(rid)
        if r.get('license'):
            facets['license'][slug(r['license'])].append(rid)
    out = []
    for facet, groups in facets.items():
        for key, ids in groups.items():
            ids = sorted(set(ids), key=lambda x: (len(x), x))
            route = f'records/{facet}/{key}/index'
            out.append({'facet': facet, 'key': key, 'ids': ids, 'route': route,
                        'url': f'/records/{facet}/{key}/', 'name': route,
                        'title': f'{facet.title()}: {key}', 'count': len(ids)})
    return out


def prepare(records_path: Path, docs_dir: Path | None, stage='all', force=False):
    steps = ['records', 'docs', 'filters', 'indexes', 'search', 'track', 'extras'] if stage == 'all' else stage.split(',')
    manifest = load_manifest(ROOT)
    result = {}
    t_all = time.perf_counter()
    changed_routes = []
    records = None
    global KNOWN_RECIDS
    t_sha = time.perf_counter()
    records_sha = sha256_file(records_path)
    records_cached = (not force and manifest.get('records_sha') == records_sha and
                      (GEN / 'routes' / 'record').exists() and (GEN / 'recids.json').exists())
    if records_cached:
        KNOWN_RECIDS = set(read_json(GEN / 'recids.json', []) or [])
        result['load'] = {'records': len(KNOWN_RECIDS), 'cached': True, 'seconds': round(time.perf_counter() - t_sha, 3)}
    elif any(s in steps for s in ('records', 'filters', 'indexes', 'search', 'track', 'extras')):
        t0 = time.perf_counter()
        records, rawmeta = load_records(records_path)
        result['load'] = {'records': len(records), 'seconds': round(time.perf_counter() - t0, 3)}
        KNOWN_RECIDS = {str(r.get('recid')) for r in records}
        write_json_if_changed(GEN / 'recids.json', sorted(KNOWN_RECIDS), compact=True)
        manifest['records_sha'] = records_sha
    # Load known docs slugs so links to out-of-scope portal docs stay authoritative upstream.
    global KNOWN_DOCS
    if 'docs' in steps and docs_dir and Path(docs_dir).exists():
        for jp in Path(docs_dir).glob('*/*.json'):
            try:
                metas = json.loads(jp.read_text(encoding='utf-8'))
                if not isinstance(metas, list): metas = [metas]
                for m in metas: KNOWN_DOCS.add(str(m.get('slug') or jp.stem))
            except Exception: pass
    elif (GEN / 'docs-meta.json').exists():
        KNOWN_DOCS = {str(d.get('slug')) for d in (read_json(GEN / 'docs-meta.json', []) or [])}
    if records and 'docs' in steps and docs_dir and not KNOWN_DOCS:
        pass
    if 'records' in steps and not records_cached:
        t0 = time.perf_counter()
        prev = manifest.setdefault('records', {})
        prev_hash = prev.get('hash', {})
        new_hash = {}
        rendered = 0
        for rec in records:
            rid = str(rec.get('recid'))
            key = sha256_bytes(json.dumps(rec, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode())
            new_hash[rid] = key
            rf = GEN / 'routes' / 'record' / rid / 'index.json'
            if not force and prev_hash.get(rid) == key and rf.exists():
                continue
            ctx = make_record(rec)
            if write_json_if_changed(rf, ctx, compact=True):
                changed_routes.append(ctx['name'])
            rendered += 1
        current_ids = {str(r.get('recid')) for r in records}
        deleted_ids = [rid for rid in prev_hash if rid not in current_ids]
        for rid in deleted_ids:
            rf = GEN / 'routes' / 'record' / rid / 'index.json'
            if rf.exists(): rf.unlink()
            out = PUBLIC / 'record' / rid / 'index.html'
            if out.exists(): out.unlink()
            changed_routes.append(f'record/{rid}/index')
        # remove stale record route files if any
        for rf in list((GEN / 'routes' / 'record').glob('*/index.json')):
            rid = rf.parent.name
            if rid not in current_ids:
                rf.unlink(); out = PUBLIC / 'record' / rid / 'index.html'
                if out.exists(): out.unlink()
        prev['hash'] = new_hash; prev['count'] = len(new_hash); prev['deleted'] = deleted_ids
        result['records'] = {'records': len(records), 'rendered': rendered, 'deleted': len(deleted_ids),
                             'changed_routes': len(changed_routes), 'seconds': round(time.perf_counter() - t0, 3)}
    if 'records' in steps and records_cached:
        result['records'] = {'records': len(KNOWN_RECIDS), 'cached': True, 'rendered': 0, 'seconds': 0.0}
    # docs
    docs = []
    if 'docs' in steps:
        t0 = time.perf_counter()
        if docs_dir and Path(docs_dir).exists():
            cached_routes = {}
            for rf in (GEN / 'routes' / 'docs').glob('*/index.json'):
                try:
                    r = read_json(rf)
                    cached_routes[r.get('slug')] = r
                except Exception:
                    pass
            docs = convert_docs(Path(docs_dir), cached_routes)
        else:
            # reuse cached docs route contexts for search/index stages
            docs = [{k: v for k, v in (read_json(p) or {}).items() if k in ('kind','slug','title','url','name','description','doc_hash','doc_type','experiments','tags')}
                    for p in sorted((GEN / 'routes' / 'docs').glob('*/index.json'))]
        prev = manifest.setdefault('docs', {})
        old_h = prev.get('hash', {})
        new_h = {}; rendered = 0
        for d in docs:
            key = d.get('doc_hash') or sha256_bytes(json.dumps(d, sort_keys=True).encode())
            new_h[d['slug']] = key
            rf = GEN / 'routes' / (d['name'] + '.json')
            if not force and old_h.get(d['slug']) == key and rf.exists():
                continue
            if write_json_if_changed(rf, d, compact=True):
                changed_routes.append(d['name'])
            rendered += 1
        deleted = [s for s in old_h if s not in new_h]
        for s in deleted:
            rf = GEN / 'routes' / 'docs' / s / 'index.json'
            if rf.exists(): rf.unlink()
            out = PUBLIC / 'docs' / s / 'index.html'
            if out.exists(): out.unlink()
            changed_routes.append(f'docs/{s}/index')
        prev['hash'] = new_h; prev['count'] = len(new_h)
        result['docs'] = {'docs': len(docs), 'rendered': rendered, 'deleted': len(deleted), 'seconds': round(time.perf_counter() - t0, 3)}
        # cache docs metadata summary for later stages when docs source unavailable
        if docs:
            write_json_if_changed(GEN / 'docs-meta.json', [{k: d.get(k) for k in ('slug','title','url','name','description','doc_type','experiments','tags')} for d in docs], compact=True)
    else:
        docs = read_json(GEN / 'docs-meta.json', []) or []
    # filter pages from records route contexts (compact keys needed)
    filters = []
    rec_summaries = []
    need_rec_summaries = (not records_cached) and ('filters' in steps or 'indexes' in steps)
    if need_rec_summaries:
        for rf in sorted((GEN / 'routes' / 'record').glob('*/index.json')):
            try:
                rec_summaries.append(json.loads(rf.read_text(encoding='utf-8')))
            except Exception:
                pass
    if 'filters' in steps and not records_cached:
        t0 = time.perf_counter()
        filt = filter_definitions(rec_summaries)
        rendered = 0
        titles = {}
        for r in rec_summaries:
            titles[str(r['recid'])] = r.get('title', '')
        prev = manifest.setdefault('filters', {})
        for f in filt:
            # build descending list html of records
            items = ''.join(f'<li><a href="/record/{attr(rid)}/">{esc(titles.get(rid, rid))}</a> <span class="rid">#{esc(rid)}</span></li>' for rid in f['ids'])
            ctx = {'kind': 'filter', 'facet': f['facet'], 'key': f['key'], 'title': f['title'], 'count': f['count'],
                   'name': f['name'], 'url': f['url'], 'canonical': f'https://opendata.cern.ch/search?{f["facet"]}={f["key"]}',
                   'description': f'{f["count"]} CERN Open Data records for {f["facet"]} {f["key"]}',
                   'list_html': '<ul class="record-list">' + items + '</ul>', 'ids': f['ids']}
            digest = sha256_bytes((json.dumps(f['ids']) + f['title']).encode())
            prev_d = prev.get(f['route'])
            if not force and prev_d == digest and (GEN / 'routes' / (f['route'] + '.json')).exists():
                continue
            if write_json_if_changed(GEN / 'routes' / (f['route'] + '.json'), ctx, compact=True):
                changed_routes.append(f['route'])
            prev[f['route']] = digest
            rendered += 1
        filters = filt
        result['filters'] = {'pages': len(filt), 'rendered': rendered, 'seconds': round(time.perf_counter() - t0, 3)}
    else:
        filters = []
    if 'filters' in steps and records_cached:
        result['filters'] = {'cached': True, 'rendered': 0, 'seconds': 0.0}
    # indexes: home, records index, docs index
    if 'indexes' in steps:
        t0 = time.perf_counter()
        idxcache_path = GEN / 'indexes-data.json'
        cached_idx = read_json(idxcache_path, {}) if records_cached else {}
        if cached_idx and cached_idx.get('facets'):
            idxdata = cached_idx
        else:
            types = Counter((r.get('type_primary') or '?') for r in rec_summaries)
            exps = Counter(e for r in rec_summaries for e in r.get('experiments', []))
            filt = filters if filters else filter_definitions(rec_summaries)
            def links_for(facet):
                return [{'title': f['title'], 'url': f['url'], 'count': f['count']} for f in filt if f['facet'] == facet]
            idxdata = {
                'record_count': len(rec_summaries) if rec_summaries else (len(records) if records else manifest.get('records', {}).get('count', 0)),
                'filter_count': len(filt),
                'type_links': links_for('type'), 'experiment_links': links_for('experiment'),
                'collection_links': links_for('collection')[:24], 'category_links': links_for('category')[:24],
                'total_files': sum(int(r.get('files_count') or 0) for r in rec_summaries),
                'total_size': sum(int(r.get('size') or 0) for r in rec_summaries),
                'facets': {facet: links_for(facet) for facet in ('type', 'experiment', 'collection', 'category', 'license')},
            }
            write_json_if_changed(idxcache_path, idxdata, compact=True)
        home = {'kind': 'home', 'name': 'index', 'url': '/', 'title': 'CERN Open Data Portal — metadata catalogue',
                'canonical': 'https://opendata.cern.ch/', 'description': 'Unofficial Nift migration of the CERN Open Data Portal metadata catalogue.',
                'record_count': idxdata['record_count'], 'doc_count': len(docs), 'filter_count': idxdata['filter_count'],
                'type_links': idxdata['type_links'], 'experiment_links': idxdata['experiment_links'],
                'collection_links': idxdata['collection_links'], 'category_links': idxdata['category_links'],
                'docs': [{'slug': d['slug'], 'title': d['title'], 'url': d['url'], 'description': d.get('description', '')} for d in docs[:12]],
                'total_files': idxdata['total_files'], 'total_size_h': fmt_size(idxdata['total_size']),
                'provenance': f"Pinned cernopendata/opendata.cern.ch data/records compact extraction @ {META.get('commit','')}; no scientific data files downloaded or mirrored."}
        if write_json_if_changed(GEN / 'routes' / 'index.json', home, compact=True):
            changed_routes.append('index')
        docs_idx = {'kind': 'doc-index', 'name': 'docs/index', 'url': '/docs/', 'title': 'Documentation',
                    'canonical': 'https://opendata.cern.ch/docs/', 'description': 'CERN Open Data Portal documentation pages',
                    'docs': [{'slug': d['slug'], 'title': d['title'], 'url': d['url'], 'description': d.get('description', ''), 'doc_type': d.get('doc_type', ''), 'experiments': d.get('experiments', [])} for d in sorted(docs, key=lambda x: x['title'].lower())]}
        if write_json_if_changed(GEN / 'routes' / 'docs' / 'index.json', docs_idx, compact=True):
            changed_routes.append('docs/index')
        if not ((GEN / 'routes' / 'records' / 'index.json').exists() and records_cached):
            records_idx = {'kind': 'record-index', 'name': 'records/index', 'url': '/records/', 'title': 'Records',
                           'canonical': 'https://opendata.cern.ch/search', 'description': 'Browse CERN Open Data records by facet',
                           'record_count': idxdata['record_count'], 'filter_count': idxdata['filter_count'],
                           'facets': [{'facet': facet, 'items': idxdata['facets'].get(facet, [])} for facet in ('type', 'experiment', 'collection', 'category', 'license')]}
            if write_json_if_changed(GEN / 'routes' / 'records' / 'index.json', records_idx, compact=True):
                changed_routes.append('records/index')
        result['indexes'] = {'seconds': round(time.perf_counter() - t0, 3)}
    # search
    if 'search' in steps:
        t0 = time.perf_counter()
        cache_path = GEN / 'search-cache.json'
        skip_search = (not force and not changed_routes and cache_path.exists() and (PUBLIC / 'search-index.json').exists())
        if skip_search:
            result['search'] = {'skipped': True, 'parsed': 0, 'seconds': round(time.perf_counter() - t0, 4)}
        else:
            cache = read_json(cache_path, {}) or {'entries': {}}
            entries = dict(cache.get('entries', {}))
            if force or not entries:
                entries = {}
                for rf in sorted((GEN / 'routes').rglob('*.json')):
                    route = rf.relative_to(GEN / 'routes').with_suffix('').as_posix()
                    try:
                        r = json.loads(rf.read_text(encoding='utf-8'))
                    except Exception:
                        continue
                    ent = search_entry(route, r)
                    if ent: entries[route] = ent
                parsed = len(entries)
            else:
                parsed = 0
                for route in changed_routes:
                    rf = GEN / 'routes' / (route + '.json')
                    if not rf.exists():
                        entries.pop(route, None); continue
                    r = json.loads(rf.read_text(encoding='utf-8'))
                    ent = search_entry(route, r)
                    if ent: entries[route] = ent
                    parsed += 1
            docs_out = sorted(entries.values(), key=lambda e: e['u'])
            write_json_if_changed(cache_path, {'entries': entries}, compact=True)
            write_text_if_changed(PUBLIC / 'search-index.json', json.dumps({'version': 1, 'docs': docs_out}, ensure_ascii=False, separators=(',', ':')))
            result['search'] = {'docs': len(docs_out), 'parsed': parsed, 'seconds': round(time.perf_counter() - t0, 3)}
    # track
    docs_slugs_now = sorted(d.get('slug') for d in docs)
    docs_set_changed = docs_slugs_now != sorted(manifest.get('docs_slugs', []))
    if 'track' in steps:
        t0 = time.perf_counter()
        if records_cached and not docs_set_changed and (ROOT / '.nift' / 'tracked.json').exists():
            result['track'] = {'skipped': True, 'seconds': round(time.perf_counter() - t0, 4)}
        else:
            tracked = []
            for rf in sorted((GEN / 'routes').rglob('*.json')):
                route = rf.relative_to(GEN / 'routes').with_suffix('').as_posix()
                try:
                    r = json.loads(rf.read_text(encoding='utf-8'))
                except Exception:
                    continue
                kind = r.get('kind', '')
                tpl = 'templates/record.html' if kind == 'record' else ('templates/doc.html' if kind == 'doc' else ('templates/home.html' if kind == 'home' else ('templates/doc-index.html' if kind == 'doc-index' else ('templates/record-index.html' if kind == 'record-index' else 'templates/filter.html'))))
                tracked.append({'name': route, 'title': r.get('title', route), 'template': tpl})
            write_json_if_changed(ROOT / '.nift' / 'tracked.json', {'tracked': tracked})
            result['track'] = {'tracked': len(tracked), 'seconds': round(time.perf_counter() - t0, 3)}
    manifest['docs_slugs'] = docs_slugs_now
    # extras
    if 'extras' in steps:
        t0 = time.perf_counter()
        docs_sig = sha256_bytes(json.dumps([{k: d.get(k) for k in ('slug','title','url','description','doc_type')} for d in docs], sort_keys=True).encode())
        extras_ok = (records_cached and manifest.get('docs_extras_sig') == docs_sig and (PUBLIC / 'sitemap.xml').exists()
                     and (MODE != 'agent' or ((PUBLIC / 'llms.txt').exists() and (PUBLIC / 'data' / 'records-index.json').exists())))
        if extras_ok:
            result['extras'] = {'skipped': True, 'seconds': round(time.perf_counter() - t0, 4)}
        else:
            for p in sorted((ROOT / 'assets').rglob('*')):
                if p.is_file():
                    rel = p.relative_to(ROOT / 'assets').as_posix()
                    write_bytes_if_changed(PUBLIC / 'assets' / rel, p.read_bytes())
            routes = sorted(p.relative_to(GEN / 'routes').with_suffix('').as_posix() for p in (GEN / 'routes').rglob('*.json'))
            urls = []
            for r in routes:
                if r == 'index': url = '/'
                elif r.endswith('/index'): url = '/' + r[:-len('index')]
                else: url = '/' + r + '.html'
                urls.append(f'<url><loc>https://opendata.cern.ch{attr(url)}</loc></url>')
            write_text_if_changed(PUBLIC / 'sitemap.xml', '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + ''.join(urls) + '</urlset>\n')
            if MODE == 'agent':
                lines = ['# CERN Open Data Portal metadata catalogue', '',
                         'Unofficial Nift migration of CERN Open Data metadata only; authoritative data and files remain at opendata.cern.ch.',
                         f"Upstream: https://github.com/cernopendata/opendata.cern.ch @ {META.get('commit','')}", '',
                         '## Documentation']
                for d in docs:
                    lines.append(f"- [{d['title']}](https://opendata.cern.ch{d['url']})")
                lines += ['', '## Records', 'Record pages: /record/<recid>/', 'Search index: /search-index.json', 'Record index: /data/records-index.json']
                write_text_if_changed(PUBLIC / 'llms.txt', '\n'.join(lines) + '\n')
                if not (records_cached and (PUBLIC / 'data' / 'records-index.json').exists()):
                    if records is None:
                        records, _ = load_records(records_path)
                    ridx = []
                    for rec in records:
                        ridx.append({'recid': str(rec.get('recid')), 'title': str(rec.get('title', '')),
                                     'type': (rec.get('type') or {}).get('primary') if isinstance(rec.get('type'), dict) else str(rec.get('type', '')),
                                     'experiment': rec.get('experiment', []), 'doi': str(rec.get('doi', '')),
                                     'license': (rec.get('license') or {}).get('attribution') if isinstance(rec.get('license'), dict) else str(rec.get('license', ''))})
                    write_json_if_changed(PUBLIC / 'data' / 'records-index.json', ridx, compact=True)
            result['extras'] = {'sitemap_urls': len(urls), 'seconds': round(time.perf_counter() - t0, 3)}
        manifest['docs_extras_sig'] = docs_sig
    save_manifest(ROOT, manifest)
    result['total_seconds'] = round(time.perf_counter() - t_all, 3)
    return result


def search_entry(route, r):
    if r.get('kind') == 'record':
        rid = str(r.get('recid'))
        authors = []
        for a in r.get('authors') or []:
            authors.append(str(a.get('name', '')) if isinstance(a, dict) else str(a))
        return {'u': f'/record/{rid}/', 't': r.get('title', f'Record {rid}'),
                'h': [str(x) for x in (r.get('keywords') or [])][:20] + authors[:10],
                'x': (str(r.get('description', '')) + ' ' + rid + ' ' + str(r.get('doi', '')) + ' ' +
                      ' '.join(r.get('experiments', [])) + ' ' + ' '.join(r.get('collections', [])) + ' ' +
                      ' '.join(r.get('categories', [])) + ' ' + r.get('license', '') + ' ' + ' '.join(authors))[:3000]}
    if r.get('kind') == 'doc':
        heads = [strip_tags(h) for h in re.findall(r'<h[1-3][^>]*>(.*?)</h[1-3]>', r.get('body', ''), flags=re.S)]
        return {'u': r.get('url', route), 't': r.get('title', route), 'h': heads[:40], 'x': (r.get('description', '') + ' ' + strip_tags(r.get('body', ''))[:12000])[:12000]}
    if r.get('kind') == 'filter':
        return {'u': r.get('url', '/' + route + '/'), 't': r.get('title', route), 'h': [],
                'x': (r.get('description', '') + ' ' + ' '.join(str(x) for x in r.get('ids', [])[:500]))[:4000]}
    if r.get('kind') == 'doc-index':
        return {'u': '/docs/', 't': 'Documentation', 'h': [d.get('title', '') for d in r.get('docs', [])][:30],
                'x': ' '.join(d.get('title', '') + ' ' + d.get('description', '') for d in r.get('docs', []))[:12000]}
    if r.get('kind') == 'record-index':
        return {'u': '/records/', 't': 'Records', 'h': [f['facet'] for f in r.get('facets', [])], 'x': 'Browse CERN Open Data records by facet'}
    if r.get('kind') == 'home':
        return {'u': '/', 't': r.get('title', 'CERN Open Data Portal'), 'h': [],
                'x': 'CERN Open Data metadata catalogue documentation records datasets software environments'}
    return {'u': '/' + route + '.html', 't': r.get('title', route), 'h': [], 'x': r.get('description', '')[:2000]}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--records', required=True)
    ap.add_argument('--docs-dir', default='')
    ap.add_argument('--stage', default='all')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--prepare-only', action='store_true')
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--nift', default='/home/nick/.local/bin/nift')
    a = ap.parse_args()
    t0 = time.perf_counter()
    res = prepare(Path(a.records), Path(a.docs_dir) if a.docs_dir else None, a.stage, a.force)
    prep_s = round(time.perf_counter() - t0, 3)
    if a.prepare_only:
        print(json.dumps({'ok': True, 'prep': res, 'prep_seconds': prep_s}, separators=(',', ':')))
    else:
        import subprocess
        t1 = time.perf_counter()
        p = subprocess.run([a.nift, 'build'] + (['--all'] if a.all else []), cwd=ROOT, text=True, capture_output=True)
        if p.returncode != 0:
            sys.stderr.write(p.stdout + p.stderr); raise SystemExit(p.returncode)
        m = re.search(r'(\d+) files? (?:re)?built', p.stdout)
        print(json.dumps({'ok': True, 'prep': res, 'prep_seconds': prep_s,
                          'build_seconds': round(time.perf_counter() - t1, 3),
                          'rebuilt': int(m.group(1)) if m else 0,
                          'total_seconds': round(time.perf_counter() - t0, 3)}, separators=(',', ':')))
