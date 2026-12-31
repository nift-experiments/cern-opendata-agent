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
from cernlib import (read_json, write_json_if_changed, write_json_direct, write_text_if_changed,
                     write_bytes_if_changed, sha256_file, sha256_bytes, loads_json, dumps_json, dumps_json_bytes,
                     load_manifest, save_manifest, esc, attr, strip_tags, record_key)
STATE_DIGEST_FILES = ('generated/records-meta.json','generated/deps.json','generated/facets-state.json','generated/recids.json','generated/record-raw.jsonl.gz','generated/docs-meta.json','generated/doc-sources.json','public/search-index.json','public/search-exact.json','public/sitemap.xml','.nift/tracked.json')

def state_digests():
    out = {}
    for rel in STATE_DIGEST_FILES:
        fp = ROOT / rel
        if fp.exists():
            out[rel] = sha256_file(fp)
    return out

ROOT = Path(__file__).resolve().parents[1]
MODE = (read_json(ROOT / 'mode.json', {}) or {}).get('mode', 'faithful')
GEN = ROOT / 'generated'; PUBLIC = ROOT / 'public'
META = read_json(ROOT / 'source' / 'upstream.json', {}) or {}
KNOWN_DOCS = set()
KNOWN_RECIDS = set()
MD_EXT = ['extra', 'toc', 'sane_lists', 'admonition', 'pymdownx.superfences', 'pymdownx.highlight', 'pymdownx.arithmatex', 'attr_list']
MD_CONF = {'toc': {'permalink': False}, 'pymdownx.highlight': {'use_pygments': True, 'guess_lang': False}, 'pymdownx.arithmatex': {'generic': True}}
HTML_TAG_RE = re.compile(r'<[a-z][^>]*>', re.I)
LINK_ATTR_RE = re.compile(r'\b(href|src)=([\'\"])([^\'\"]*)\2')
DOCS_RE = re.compile(r'^/docs/([^/]+)')
RECORD_RE = re.compile(r'^/record/([^/]+)')


def fmt_size(n):
    try:
        n = float(n)
    except Exception:
        return str(n or '')
    for unit in ('B', 'KB', 'MB', 'GB', 'TB', 'PB'):
        if abs(n) < 1024 or unit == 'PB':
            return f'{n:.1f} {unit}' if unit != 'B' else f'{int(n)} B'
        n /= 1024.0


def public_url_for_route(route):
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


def slug(s):
    s = str(s or '').strip().lower()
    s = s.replace('+', '-plus')
    s = re.sub(r'[^a-z0-9]+', '-', s).strip('-')
    return s or 'unknown'


def local_urls(htmltext: str):
    """Give CERN Open Data internal links their published trailing-slash routes."""
    if 'href=' not in htmltext and 'src=' not in htmltext:
        return htmltext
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
    return LINK_ATTR_RE.sub(fix, htmltext)


def load_records(path: Path):
    path = Path(path)
    if path.suffix == '.gz':
        with gzip.open(path, 'rb') as f:
            d = loads_json(f.read())
    else:
        d = loads_json(path.read_bytes())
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
            slug_m = DOCS_RE.match(v)
            if slug_m and KNOWN_DOCS and slug_m.group(1) not in KNOWN_DOCS:
                return f'<a href="{attr("https://opendata.cern.ch" + v)}">{esc(v)}</a>'
            u = v if v.endswith('/') else v.rstrip('/') + '/'
            return f'<a href="{attr(u)}">{esc(v)}</a>'
        if v.startswith('/record/'):
            rec_m = RECORD_RE.match(v)
            if rec_m and KNOWN_RECIDS and rec_m.group(1) not in KNOWN_RECIDS:
                return f'<a href="{attr("https://opendata.cern.ch" + v)}">{esc(v)}</a>'
            if v.count('/') <= 2:
                u = v if v.endswith('/') else v.rstrip('/') + '/'
                return f'<a href="{attr(u)}">{esc(v)}</a>'
            return f'<a href="{attr("https://opendata.cern.ch" + v)}">{esc(v)}</a>'
        if v.startswith(('http://', 'https://')):
            return f'<a href="{attr(v)}">{esc(v)}</a>'
        # escape only if it does not already look like intentional HTML
        if '<' in v and HTML_TAG_RE.search(v):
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


RECORD_SHELL_TOP = """<!doctype html>
<html lang="en" data-theme="auto">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · CERN Open Data Portal</title>
<meta name="description" content="{description}">
<meta name="generator" content="Nift">
<link rel="canonical" href="{canonical}">
<link rel="stylesheet" href="/assets/site.css">
<script>(function(){try{{var t=localStorage.getItem('cod-theme')||'light';document.documentElement.dataset.theme=t}}catch(e){{}}}})()</script>
<script type="application/ld+json">{jsonld}</script>
<script>window.MathJax={{tex:{{inlineMath:[['\\(','\\)']],displayMath:[['\\[','\\]']]}}}};</script>
<script defer src="https://cdn.jsdelivr.net/npm/mathjax@3/es5/tex-mml-chtml.js"></script>
</head>
<body class="record-page">
<a class="skip-link" href="#main">Skip to main content</a>
<header class="topbar"><a class="brand" href="/index.html"><strong>CERN Open Data</strong><span>Metadata Catalogue</span></a><nav class="top-links" aria-label="Site"><a href="/records/">Records</a><a href="/docs/">Documentation</a><a href="https://opendata.cern.ch/" rel="noreferrer">Upstream portal ↗</a></nav><div class="top-actions"><button class="icon-btn search-open" type="button" aria-haspopup="dialog" aria-controls="search-dialog">Search <kbd>/</kbd></button><button class="icon-btn theme-toggle" type="button" aria-label="Toggle colour theme">◐</button></div></header>
<main id="main" class="main">
<nav class="breadcrumbs" aria-label="Breadcrumb"><a href="/index.html">Home</a> / <a href="/records/">Records</a> / Record {recid_esc}</nav>
{body_html}
<footer class="doc-footer"><p>Source: <a href="https://opendata.cern.ch/record/{recid_attr}">opendata.cern.ch/record/{recid_esc}</a> · metadata from cernopendata/opendata.cern.ch · GPL-2.0 repository; individual datasets retain their stated licences and attribution. Unofficial Nift migration.</p></footer>
</main>
<dialog id="search-dialog" class="search-dialog" aria-labelledby="search-title"><div class="search-panel"><div class="search-head"><h2 id="search-title">Search CERN Open Data</h2><button class="icon-btn search-close" type="button" aria-label="Close search">×</button></div><input id="search-input" class="search-input" type="search" placeholder="Search records, DOIs, authors, docs..." autocomplete="off" aria-label="Search"><div id="search-results" class="search-results" role="listbox"></div><p id="search-status" class="search-status" aria-live="polite"></p></div></dialog>
<script src="/assets/site.js" defer></script>
<div hidden aria-hidden="true"></div>
</body>
</html>"""


_RECORD_SHELL = RECORD_SHELL_TOP.replace('{{', '{').replace('}}', '}')
_RECORD_PARTS = re.split(r'(\{title\}|\{description\}|\{canonical\}|\{jsonld\}|\{recid_esc\}|\{recid_attr\}|\{body_html\})', _RECORD_SHELL)
def render_record_page(title, description, canonical, jsonld, recid, body_html):
    vals = {'{title}': esc(title), '{description}': attr(description), '{canonical}': attr(canonical),
            '{jsonld}': jsonld, '{recid_esc}': esc(recid), '{recid_attr}': attr(recid), '{body_html}': body_html}
    return ''.join([vals.get(part, part) for part in _RECORD_PARTS])


def make_record(rec, rec_key=None):
    rid = str(rec.get('recid'))
    title = str(rec.get('title', ''))
    abstract = rec.get('abstract') or {}
    adesc = abstract.get('description', '') if isinstance(abstract, dict) else str(abstract)
    if adesc and not ('<' in adesc and HTML_TAG_RE.search(adesc)):
        adesc = '<p>' + esc(adesc) + '</p>'
    adesc = local_urls(adesc)
    plain_desc = strip_tags(adesc)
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
        'name': title, 'description': plain_desc[:500],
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
    ctx = {
        'kind': 'record', 'recid': rid, 'title': title, 'title_additional': rec.get('title_additional', ''),
        'type_secondary_html': ' · '.join(esc(t) for t in tsecondary),
        'experiments_html': ', '.join(f'<a href="/records/experiment/{attr(slug(e))}/">{esc(e)}</a>' for e in exps),
        'collections_html': ', '.join(f'<a href="/records/collection/{attr(slug(c))}/">{esc(c)}</a>' for c in cols),
        'categories_html': ', '.join(esc(c) for c in cat_list),
        'keywords_html': ', '.join(esc(k) for k in ([str(x) for x in (rec.get('keywords') or []) if x])),
        'date_created_text': ', '.join(str(x) for x in (rec.get('date_created', []) if isinstance(rec.get('date_created'), list) else [rec.get('date_created')]) if x),
        'formats_text': ', '.join(str(x) for x in (dist.get('formats') or [])),
        'name': f'record/{rid}/index', 'url': f'/record/{rid}/', 'canonical': f'https://opendata.cern.ch/record/{rid}',
        'description': plain_desc[:300], 'abstract_html': adesc,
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
        'jsonld': dumps_json(jsonld_obj).replace('</', '<\\/'),
        'source_url': f"https://github.com/cernopendata/opendata.cern.ch/blob/{META.get('commit','')}/data/records/",
        'record_hash': rec_key or record_key(rec),
    }
    body_html = render_record_body(ctx)
    jsonld_text = ctx['jsonld']
    ctx['html'] = render_record_page(title, plain_desc[:300], ctx['canonical'], jsonld_text, rid, body_html)
    ctx['refs'] = sorted(html_record_deps(body_html))
    for k in ('title_additional', 'type_secondary_html', 'experiments_html', 'collections_html', 'categories_html',
              'keywords_html', 'date_created_text', 'formats_text', 'abstract_html', 'type_secondary',
              'collaboration_html', 'license_url', 'relation_blocks', 'extras', 'citation', 'files',
              'files_checksums', 'number_events', 'number_files', 'date_created', 'formats', 'jsonld'):
        ctx.pop(k, None)
    return ctx


RECORD_LINK_RE = re.compile(r'href="(?:https://opendata\.cern\.ch)?/record/([^/?#"]+)')


def html_record_deps(text: str):
    return set(RECORD_LINK_RE.findall(text or ''))


def ctx_record_deps(ctx):
    if 'refs' in ctx:
        return sorted(str(x) for x in (ctx.get('refs') or []) if str(x) != str(ctx.get('recid','')))
    if ctx.get('body_html'):
        refs = html_record_deps(ctx.get('body_html', ''))
    else:
        refs = set()
        refs.update(html_record_deps(ctx.get('abstract_html', '')))
        refs.update(html_record_deps(ctx.get('collaboration_html', '')))
        for b in ctx.get('relation_blocks') or []:
            refs.update(html_record_deps(b.get('html', '') if isinstance(b, dict) else ''))
        for e in ctx.get('extras') or []:
            refs.update(html_record_deps(e.get('html', '') if isinstance(e, dict) else ''))
    refs.discard(str(ctx.get('recid', '')))
    return sorted(x for x in refs if x)


def render_record_body(ctx):
    rid = esc(ctx.get('recid'))
    h = []
    h.append(f'<p class="kicker">CERN Open Data record <strong>#{rid}</strong> · {esc(ctx.get("type_primary"))}')
    if ctx.get('type_secondary_html'):
        h.append(f' · {ctx["type_secondary_html"]}')
    h.append('</p>')
    h.append(f'<h1>{esc(ctx.get("title"))}</h1>')
    if ctx.get('title_additional'):
        h.append(f'<p class="subtitle">{esc(ctx.get("title_additional"))}</p>')
    h.append(f'<div class="record-abstract">{ctx.get("abstract_html", "")}</div>')
    h.append('<section class="meta-grid" aria-label="Record metadata">\n  <dl>\n')
    h.append(f'    <dt>Record ID</dt><dd>{rid}</dd>\n')
    if ctx.get('doi'):
        h.append(f'    <dt>DOI</dt><dd><a href="https://doi.org/{attr(ctx.get("doi"))}">{esc(ctx.get("doi"))}</a></dd>\n')
    if ctx.get('license'):
        if ctx.get('license_url'):
            h.append(f'    <dt>Licence</dt><dd><a href="{attr(ctx.get("license_url"))}">{esc(ctx.get("license"))}</a></dd>\n')
        else:
            h.append(f'    <dt>Licence</dt><dd>{esc(ctx.get("license"))}</dd>\n')
    h.append(f'    <dt>Type</dt><dd>{esc(ctx.get("type_primary"))}')
    if ctx.get('type_secondary_html'):
        h.append(f' <span class="muted">({ctx["type_secondary_html"]})</span>')
    h.append('</dd>\n')
    if ctx.get('experiments_html'):
        h.append(f'    <dt>Experiment</dt><dd>{ctx["experiments_html"]}</dd>\n')
    if ctx.get('collaboration'):
        h.append(f'    <dt>Collaboration</dt><dd>{esc(ctx.get("collaboration"))}')
        if ctx.get('collaboration_html'):
            h.append(f' · {ctx["collaboration_html"]}')
        h.append('</dd>\n')
    if ctx.get('accelerator'):
        h.append(f'    <dt>Accelerator</dt><dd>{esc(ctx.get("accelerator"))}</dd>\n')
    if ctx.get('date_published'):
        h.append(f'    <dt>Date published</dt><dd>{esc(ctx.get("date_published"))}</dd>\n')
    if ctx.get('date_created_text'):
        h.append(f'    <dt>Date created</dt><dd>{esc(ctx.get("date_created_text"))}</dd>\n')
    if ctx.get('date_reprocessed'):
        h.append(f'    <dt>Date reprocessed</dt><dd>{esc(ctx.get("date_reprocessed"))}</dd>\n')
    if ctx.get('collections_html'):
        h.append(f'    <dt>Collections</dt><dd>{ctx["collections_html"]}</dd>\n')
    if ctx.get('categories_html'):
        h.append(f'    <dt>Categories</dt><dd>{ctx["categories_html"]}</dd>\n')
    if ctx.get('keywords_html'):
        h.append(f'    <dt>Keywords</dt><dd>{ctx["keywords_html"]}</dd>\n')
    if ctx.get('formats_text'):
        h.append(f'    <dt>Formats</dt><dd>{esc(ctx.get("formats_text"))}</dd>\n')
    if ctx.get('number_events'):
        h.append(f'    <dt>Events</dt><dd>{ctx.get("number_events")}</dd>\n')
    h.append(f'    <dt>Files</dt><dd>{ctx.get("files_count", 0)}')
    if ctx.get('size'):
        h.append(f' · {esc(ctx.get("size_h"))}')
    h.append('</dd>\n')
    h.append(f'    <dt>Publisher</dt><dd>{esc(ctx.get("publisher"))}</dd>\n')
    h.append('  </dl>\n</section>\n')
    h.append(f'<section class="citation"><h2>Citation</h2><p>{esc(ctx.get("citation"))}</p></section>\n')
    if ctx.get('relation_blocks'):
        h.append('<section><h2>Related resources and usage</h2>')
        for b in ctx['relation_blocks']:
            h.append(f'<div class="relation-block"><h3>{esc(b.get("label"))}</h3>{b.get("html", "")}</div>')
        h.append('</section>\n')
    if ctx.get('extras'):
        h.append('<section><h2>Additional scientific metadata</h2><dl class="extras">')
        for ex in ctx['extras']:
            h.append(f'<dt>{esc(ex.get("label"))}</dt><dd>{ex.get("html", "")}</dd>')
        h.append('</dl></section>\n')
    fc = int(ctx.get('files_count') or 0)
    h.append(f'<section><h2>Files ({fc})</h2>\n')
    if fc == 0:
        h.append('<p>No file records are attached to this metadata record.</p>\n')
    else:
        h.append(f'<details><summary>Show {fc} authoritative file references ({esc(ctx.get("size_h"))})</summary>\n')
        h.append('<div class="table-wrap"><table class="files"><caption>Authoritative file references stay on CERN storage; this migration does not mirror them.</caption><thead><tr><th>File URI</th><th>Checksum</th><th>Size</th></tr></thead><tbody>\n')
        for f in ctx.get('files') or []:
            h.append(f'<tr><td><code>{esc(f.get("uri"))}</code></td><td><code>{esc(f.get("checksum"))}</code></td><td>{esc(f.get("size_h"))}</td></tr>\n')
        h.append('</tbody></table></div></details>\n')
    h.append('</section>\n')
    return ''.join(h)

_MD_INSTANCE = None


def make_doc(meta, md_text, slug_, source_path):
    global _MD_INSTANCE
    try:
        import markdown
    except Exception as exc:
        raise SystemExit('Python-Markdown required') from exc
    if _MD_INSTANCE is None:
        _MD_INSTANCE = markdown.Markdown(extensions=MD_EXT, extension_configs=MD_CONF)
    else:
        _MD_INSTANCE.reset()
    body = _MD_INSTANCE.convert(md_text)
    body = re.sub(r'href=/"(/[^"]+)"', r'href="\1"', body)
    body = re.sub(r'href="(/[^"<>\s]+)>', r'href="\1">', body)
    body = local_urls(body)
    title = str(meta.get('title') or slug_)
    doc_hash = sha256_bytes((md_text + json.dumps(meta, sort_keys=True)).encode())
    return {
        'kind': 'doc', 'slug': slug_, 'title': title, 'doc_type': val(meta.get('type', '')),
        'experiments': [str(x) for x in (meta.get('experiment') or [])],
        'tags': [str(x) for x in (meta.get('tags') or [])],
        'author': str(meta.get('author', '')),
        'date_published': str(meta.get('date_published', '')),
        'description': strip_tags(str((meta.get('short_description') or {}).get('content', '') if isinstance(meta.get('short_description'), dict) else meta.get('short_description', '')))[:300],
        'body': body, 'name': f'docs/{slug_}/index', 'url': f'/docs/{slug_}/',
        'canonical': f'https://opendata.cern.ch/docs/{slug_}',
        'source_path': source_path,
        'doc_hash': doc_hash,
    }


_RECORD_WORK = {}


def _record_meta(ctx):
    return {'title': ctx.get('title', ''), 'type': ctx.get('type_primary', ''),
            'experiments': ctx.get('experiments', []), 'doi': ctx.get('doi', ''),
            'license': ctx.get('license', ''), 'files_count': ctx.get('files_count', 0),
            'size': ctx.get('size', 0)}


def _record_job(rid):
    rec = _RECORD_WORK['records'][rid]
    key = record_key(rec)
    rf = _RECORD_WORK['gen'] / 'routes' / 'record' / rid / 'index.json'
    if not _RECORD_WORK['force'] and _RECORD_WORK['prev_hash'].get(rid) == key and rf.exists():
        return (rid, key, None, None, False, None, True)
    ctx = make_record(rec, key)
    if _RECORD_WORK.get('direct'):
        changed = write_json_direct(rf, ctx)
    else:
        changed = write_json_if_changed(rf, ctx, compact=True)
    return (rid, key, _record_meta(ctx), ctx_record_deps(ctx), changed,
            search_entry('record/%s/index' % rid, ctx), False)


def maintain_render_job(job):
    rid, rec, route = job
    ctx = make_record(rec, record_key(rec))
    rf = GEN / 'routes' / (route + '.json')
    changed = write_json_direct(rf, ctx)
    mini = {'title': ctx.get('title', ''), 'type_primary': ctx.get('type_primary', ''),
            'experiments': ctx.get('experiments', []), 'collections': ctx.get('collections', []),
            'categories': ctx.get('categories', []), 'license': ctx.get('license', ''), 'url': ctx.get('url', '')}
    return rid, changed, _record_meta(ctx), ctx_record_deps(ctx), search_entry(route, ctx), mini


def _doc_job(args):
    meta, md_text, slug_, rel = args
    return make_doc(meta, md_text, slug_, rel)


def convert_docs(docs_dir: Path, cached_routes=None, sources_out=None, parallel=False):
    cached_routes = cached_routes or {}
    tasks = []
    entries = []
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
            rel = jp.relative_to(docs_dir).as_posix()
            if sources_out is not None:
                sources_out[slug_] = {'meta': meta, 'md_text': md_text, 'source_path': rel}
            doc_hash = sha256_bytes((md_text + json.dumps(meta, sort_keys=True)).encode())
            cached = cached_routes.get(slug_)
            if cached and cached.get('doc_hash') == doc_hash and cached.get('body'):
                rec = dict(cached)
                rec['source_path'] = rel
                entries.append(('done', rec))
                continue
            idx = len(tasks)
            tasks.append((meta, md_text, slug_, rel))
            entries.append(('task', idx))
    results = None
    if parallel and len(tasks) > 8:
        workers = int(os.environ.get('NIFT_CERN_WORKERS', str(min(4, os.cpu_count() or 1))))
        if workers > 1:
            import multiprocessing
            from concurrent.futures import ProcessPoolExecutor
            with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('fork')) as ex:
                results = list(ex.map(_doc_job, tasks, chunksize=4))
    if results is None:
        results = [_doc_job(t) for t in tasks]
    out = []
    for kind, val in entries:
        out.append(val if kind == 'done' else results[val])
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
        for key in sorted(groups):
            ids = sorted(set(groups[key]), key=lambda x: (len(x), x))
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
    search_records = {}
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
        deps_path = GEN / 'deps.json'
        existing_deps = {} if force else (read_json(deps_path, {}) or {})
        rec_deps_map = {} if force else dict(existing_deps.get('records', {}))
        meta_path = GEN / 'records-meta.json'
        meta_map = {} if force else (read_json(meta_path, {}) or {})
        raw_for_deps = {}
        raw_all = {}
        rec_by_id = {str(r.get('recid')): r for r in records}
        search_records = {} if force else dict(read_json(GEN / 'search-records.json', {}) or {})
        workers = int(os.environ.get('NIFT_CERN_WORKERS', str(min(4, os.cpu_count() or 1))))
        use_parallel = force and len(records) > 400 and workers > 1
        _t_work = time.perf_counter()
        if use_parallel:
            (GEN / 'routes' / 'record').mkdir(parents=True, exist_ok=True)
            _RECORD_WORK.clear()
            _RECORD_WORK.update({'records': rec_by_id, 'gen': GEN, 'force': force, 'prev_hash': prev_hash, 'direct': True})
            rids = [str(r.get('recid')) for r in records]
            import multiprocessing
            from concurrent.futures import ProcessPoolExecutor
            ctxmp = multiprocessing.get_context('fork')
            with ProcessPoolExecutor(max_workers=workers, mp_context=ctxmp) as ex:
                for rid, key, meta, d, changed, ent, skipped in ex.map(_record_job, rids, chunksize=128):
                    new_hash[rid] = key
                    if skipped:
                        if rid not in rec_deps_map:
                            try: rec_deps_map[rid] = ctx_record_deps(loads_json((GEN / 'routes' / 'record' / rid / 'index.json').read_bytes()))
                            except Exception: rec_deps_map[rid] = []
                        if rid not in meta_map:
                            try:
                                rctx = loads_json((GEN / 'routes' / 'record' / rid / 'index.json').read_bytes())
                                meta_map[rid] = _record_meta(rctx)
                            except Exception: pass
                        if rec_deps_map.get(rid): raw_for_deps[rid] = rec_by_id[rid]
                    else:
                        if changed: changed_routes.append(f'record/{rid}/index')
                        rendered += 1
                        rec_deps_map[rid] = d
                        meta_map[rid] = meta
                        search_records[f'record/{rid}/index'] = ent
                        if d: raw_for_deps[rid] = rec_by_id[rid]
        else:
            for rec in records:
                rid = str(rec.get('recid'))
                key = record_key(rec)
                new_hash[rid] = key
                rf = GEN / 'routes' / 'record' / rid / 'index.json'
                if not force and prev_hash.get(rid) == key and rf.exists():
                    if rid not in rec_deps_map:
                        try: rec_deps_map[rid] = ctx_record_deps(loads_json(rf.read_bytes()))
                        except Exception: rec_deps_map[rid] = []
                    if rid not in meta_map:
                        try:
                            rctx = loads_json(rf.read_bytes())
                            meta_map[rid] = _record_meta(rctx)
                        except Exception: pass
                    if rec_deps_map.get(rid): raw_for_deps[rid] = rec
                    continue
                ctx = make_record(rec, key)
                if write_json_if_changed(rf, ctx, compact=True):
                    changed_routes.append(ctx['name'])
                rendered += 1
                d = ctx_record_deps(ctx)
                rec_deps_map[rid] = d
                meta_map[rid] = _record_meta(ctx)
                search_records[f'record/{rid}/index'] = search_entry(f'record/{rid}/index', ctx)
                if d:
                    raw_for_deps[rid] = rec
        _t_work_done = time.perf_counter()
        result['record_work_seconds'] = round(_t_work_done - _t_work, 3)
        current_ids = {str(r.get('recid')) for r in records}
        deleted_ids = [rid for rid in prev_hash if rid not in current_ids]
        for rid in deleted_ids:
            rf = GEN / 'routes' / 'record' / rid / 'index.json'
            if rf.exists(): rf.unlink()
            out = PUBLIC / 'record' / rid / 'index.html'
            if out.exists(): out.unlink()
            rec_deps_map.pop(rid, None)
            meta_map.pop(rid, None)
            changed_routes.append(f'record/{rid}/index')
        # remove stale record route files if any (clean force with no prior state cannot have stale routes)
        if not (force and not prev_hash):
            for rf in list((GEN / 'routes' / 'record').glob('*/index.json')):
                rid = rf.parent.name
                if rid not in current_ids:
                    rf.unlink(); out = PUBLIC / 'record' / rid / 'index.html'
                    if out.exists(): out.unlink()
                    rec_deps_map.pop(rid, None); meta_map.pop(rid, None)
        # persist minimal metadata and dependency state
        meta_sorted = {k: meta_map[k] for k in sorted(meta_map, key=lambda x: (len(x), x))}
        write_json_if_changed(meta_path, meta_sorted, compact=True)
        if force:
            deps_doc = {'records': {k: rec_deps_map[k] for k in sorted(rec_deps_map)}}
        else:
            deps_doc = {k: v for k, v in (read_json(deps_path, {}) or {}).items() if k != 'records'}
            deps_doc['records'] = {k: rec_deps_map[k] for k in sorted(rec_deps_map)}
        write_json_if_changed(deps_path, deps_doc, compact=True)
        raw_path = GEN / 'record-raw.jsonl.gz'
        if force:
            # deterministic store of raw source only for records whose page can depend on known-record membership
            chunks = []
            for rid in sorted(raw_for_deps):
                chunks.append(rid.encode() + b'\t' + dumps_json_bytes(raw_for_deps[rid]) + b'\n')
            raw_bytes = gzip.compress(b''.join(chunks), compresslevel=1, mtime=0)
            write_bytes_if_changed(raw_path, raw_bytes)
        elif raw_for_deps:
            payload = b''.join(rid.encode() + b'\t' + dumps_json_bytes(rec) + b'\n' for rid, rec in raw_for_deps.items())
            with open(raw_path, 'ab') as fh:
                fh.write(gzip.compress(payload, compresslevel=1, mtime=0))
        prev['hash'] = new_hash; prev['count'] = len(new_hash); prev['deleted'] = deleted_ids
        result['records'] = {'records': len(records), 'rendered': rendered, 'deleted': len(deleted_ids),
                             'changed_routes': len(changed_routes), 'seconds': round(time.perf_counter() - t0, 3),
                             'work_seconds': result.get('record_work_seconds')}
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
            doc_sources = {}
            docs = convert_docs(Path(docs_dir), cached_routes, sources_out=doc_sources, parallel=force and not cached_routes)
            write_json_if_changed(GEN / 'doc-sources.json', doc_sources, compact=True)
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
    # persist doc -> record dependencies alongside record dependencies
    if (GEN / 'deps.json').exists() or 'docs' in steps:
        dp = GEN / 'deps.json'
        dd = read_json(dp, {}) or {}
        dd['docs'] = {k: v for k, v in sorted((str(d.get('slug')), sorted(html_record_deps(d.get('body', '')))) for d in docs)}
        write_json_if_changed(dp, dd, compact=True)
    # filter pages from records route contexts (compact keys needed)
    filters = []
    rec_summaries = []
    need_rec_summaries = (not records_cached) and ('filters' in steps or 'indexes' in steps)
    if need_rec_summaries:
        if records is not None and not records_cached:
            for r in records:
                typ = r.get('type') or {}
                tprimary = str(typ.get('primary', '')) if isinstance(typ, dict) else str(typ)
                exps = [str(x) for x in (r.get('experiment') or [])]
                cols = [str(x) for x in (r.get('collections') or [])]
                cats = r.get('categories') or {}
                if isinstance(cats, dict):
                    cl = ([str(cats.get('primary'))] if cats.get('primary') else []) + [str(x) for x in (cats.get('secondary') or [])]
                elif isinstance(cats, list):
                    cl = [str(x) for x in cats]
                else:
                    cl = [str(cats)] if cats else []
                lic = r.get('license') or {}
                lv = lic.get('attribution', '') if isinstance(lic, dict) else str(lic)
                rec_summaries.append({'recid': str(r.get('recid')), 'type_primary': tprimary,
                                      'experiments': exps, 'collections': cols, 'categories': cl, 'license': lv})
        else:
            for rf in sorted((GEN / 'routes' / 'record').glob('*/index.json')):
                try:
                    rec_summaries.append(loads_json(rf.read_bytes()))
                except Exception:
                    pass
    if 'filters' in steps and not records_cached:
        t0 = time.perf_counter()
        filt = filter_definitions(rec_summaries)
        rendered = 0
        titles = {str(k): v.get('title', '') for k, v in (locals().get('meta_map') or read_json(GEN / 'records-meta.json', {}) or {}).items()}
        if not titles:
            for r in rec_summaries:
                titles[str(r['recid'])] = r.get('title', '')
        prev = manifest.setdefault('filters', {})
        needed_rids = {rid for f in filt for rid in f['ids']}
        li_by_rid = {rid: f'<li><a href="/record/{attr(rid)}/">{esc(titles.get(rid, rid))}</a> <span class="rid">#{esc(rid)}</span></li>' for rid in needed_rids}
        for f in filt:
            # build descending list html of records from shared per-record fragments
            items = ''.join(li_by_rid[rid] for rid in f['ids'])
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
        facets_state = {}
        for f in filt:
            facets_state.setdefault(f['facet'], {})[f['key']] = f['ids']
        write_json_if_changed(GEN / 'facets-state.json', facets_state, compact=True)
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
                'total_files': sum(int(v.get('files_count') or 0) for v in (locals().get('meta_map') or {}).values()) if meta_map else sum(int(r.get('files_count') or 0) for r in rec_summaries),
                'total_size': sum(int(v.get('size') or 0) for v in (locals().get('meta_map') or {}).values()) if meta_map else sum(int(r.get('size') or 0) for r in rec_summaries),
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
        pub_search = PUBLIC / 'search-index.json'
        # Ensure exact lookup map exists and is valid even after cache corruption.
        exact_path = PUBLIC / 'search-exact.json'
        exact_ok = False
        if exact_path.exists():
            try:
                ex = loads_json(exact_path.read_bytes())
                exact_ok = isinstance(ex, dict) and isinstance(ex.get('records'), dict) and isinstance(ex.get('dois'), dict)
            except Exception:
                exact_ok = False
        if not exact_ok:
            mm_ex = read_json(GEN / 'records-meta.json', {}) or (locals().get('meta_map') or {})
            if mm_ex:
                rec_map = {rid: f'/record/{rid}/' for rid in sorted(mm_ex)}
                doi_map = {str(mm_ex[rid].get('doi', '')).lower(): f'/record/{rid}/' for rid in sorted(mm_ex) if mm_ex[rid].get('doi')}
                write_json_if_changed(exact_path, {'records': rec_map, 'dois': doi_map}, compact=True)
        skip_search = (not force and not changed_routes and pub_search.exists())
        if skip_search:
            result['search'] = {'skipped': True, 'parsed': 0, 'seconds': round(time.perf_counter() - t0, 4)}
        else:
            entries = {}
            if force:
                if search_records:
                    for (route, ent) in search_records.items():
                        if ent: entries[ent['u']] = ent
                if search_records:
                    route_files = [GEN / 'routes' / 'index.json']
                    for sub in ('docs', 'records'):
                        d = GEN / 'routes' / sub
                        if d.exists():
                            route_files.extend(sorted(d.rglob('*.json')))
                else:
                    route_files = sorted((GEN / 'routes').rglob('*.json'))
                for rf in route_files:
                    route = rf.relative_to(GEN / 'routes').with_suffix('').as_posix()
                    if route.startswith('record/') and search_records:
                        continue
                    try:
                        r = loads_json(rf.read_bytes())
                    except Exception:
                        continue
                    ent = search_entry(route, r)
                    if ent: entries[ent['u']] = ent
            else:
                prev_pub = read_json(pub_search, {}) or {'docs': []}
                entries = {e.get('u'): e for e in prev_pub.get('docs', []) if e.get('u')}
                for route in sorted(set(changed_routes)):
                    rf = GEN / 'routes' / (route + '.json')
                    if not rf.exists():
                        entries.pop(public_url_for_route(route), None)
                        continue
                    try:
                        r = loads_json(rf.read_bytes())
                    except Exception:
                        continue
                    ent = search_entry(route, r)
                    if ent: entries[ent['u']] = ent
            _ts = time.perf_counter()
            docs_out = sorted(entries.values(), key=lambda e: e['u'])
            _tsort = time.perf_counter()
            payload = dumps_json({'version': 1, 'docs': docs_out})
            _tser = time.perf_counter()
            write_text_if_changed(pub_search, payload)
            _twrite = time.perf_counter()
            mm = locals().get('meta_map') or {}
            if force and mm:
                rec_map = {rid: f'/record/{rid}/' for rid in sorted(mm)}
                doi_map = {str(mm[rid].get('doi', '')).lower(): f'/record/{rid}/' for rid in sorted(mm) if mm[rid].get('doi')}
                write_json_if_changed(PUBLIC / 'search-exact.json', {'records': rec_map, 'dois': doi_map}, compact=True)
            result['search'] = {'docs': len(docs_out), 'parsed': len(changed_routes) if not force else len(docs_out), 'seconds': round(time.perf_counter() - t0, 3), 'sort_seconds': round(_tsort-_ts,3), 'serialize_seconds': round(_tser-_tsort,3), 'write_seconds': round(_twrite-_tser,3)}
    # track
    docs_slugs_now = sorted(d.get('slug') for d in docs)
    docs_set_changed = docs_slugs_now != sorted(manifest.get('docs_slugs', []))
    if 'track' in steps:
        t0 = time.perf_counter()
        if records_cached and not docs_set_changed and (ROOT / '.nift' / 'tracked.json').exists():
            result['track'] = {'skipped': True, 'seconds': round(time.perf_counter() - t0, 4)}
        else:
            meta_map = read_json(GEN / 'records-meta.json', {}) or {}
            facets_state = read_json(GEN / 'facets-state.json', {}) or {}
            entries = {}
            for rid, m in meta_map.items():
                route = f'record/{rid}/index'
                entries[route] = {'name': route, 'title': m.get('title', rid), 'template': 'templates/record.html'}
            for d in docs:
                route = f'docs/{d["slug"]}/index'
                entries[route] = {'name': route, 'title': d.get('title', route), 'template': 'templates/doc.html'}
            for facet, keys in facets_state.items():
                for key in keys:
                    route = f'records/{facet}/{key}/index'
                    entries[route] = {'name': route, 'title': f'{facet.title()}: {key}', 'template': 'templates/filter.html'}
            for route, tpl in (('index', 'templates/home.html'), ('docs/index', 'templates/doc-index.html'), ('records/index', 'templates/record-index.html')):
                rf = GEN / 'routes' / (route + '.json')
                title = route
                if rf.exists():
                    try: title = loads_json(rf.read_bytes()).get('title', route)
                    except Exception: pass
                entries[route] = {'name': route, 'title': title, 'template': tpl}
            tracked = [entries[k] for k in sorted(entries)]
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
            meta_map = read_json(GEN / 'records-meta.json', {}) or {}
            facets_state = read_json(GEN / 'facets-state.json', {}) or {}
            route_set = {'index', 'docs/index', 'records/index'}
            route_set.update(f'record/{rid}/index' for rid in meta_map)
            route_set.update(f'docs/{d["slug"]}/index' for d in docs)
            route_set.update(f'records/{facet}/{key}/index' for facet, keys in facets_state.items() for key in keys)
            routes = sorted(route_set)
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
                    ridx = [{'recid': rid, 'title': meta_map[rid].get('title', ''), 'type': meta_map[rid].get('type', ''),
                             'experiment': meta_map[rid].get('experiments', []), 'doi': meta_map[rid].get('doi', ''),
                             'license': meta_map[rid].get('license', '')} for rid in sorted(meta_map, key=lambda x: (len(x), x))]
                    write_json_if_changed(PUBLIC / 'data' / 'records-index.json', ridx, compact=True)
            result['extras'] = {'sitemap_urls': len(urls), 'seconds': round(time.perf_counter() - t0, 3)}
        manifest['docs_extras_sig'] = docs_sig
    if force or changed_routes or not isinstance(manifest.get('state_digests'), dict) or not manifest.get('state_digests'):
        manifest['state_digests'] = state_digests()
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
    ap.add_argument('--nift', default=os.environ.get('NIFT_BIN') or '/home/nick/.local/bin/nift')
    a = ap.parse_args()
    t0 = time.perf_counter()
    res = prepare(Path(a.records), Path(a.docs_dir) if a.docs_dir else None, a.stage, a.force)
    prep_s = round(time.perf_counter() - t0, 3)
    if a.prepare_only:
        print(json.dumps({'ok': True, 'prep': res, 'prep_seconds': prep_s}, separators=(',', ':')))
        sys.stdout.flush()
        os._exit(0)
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
