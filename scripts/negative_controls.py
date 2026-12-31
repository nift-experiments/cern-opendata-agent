#!/usr/bin/env python3
"""Disposable fixture negative controls for the Open Data verifier."""
from __future__ import annotations
import argparse, gzip, json, shutil, subprocess, sys, os
NIFT = os.environ.get('NIFT_BIN') or shutil.which('nift') or '/home/nick/.local/bin/nift'
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from verify import verify


def make_fixture(records_path: Path, docs_dir: Path, work: Path):
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    for name in ('scripts', 'templates', 'assets'):
        shutil.copytree(ROOT / name, work / name)
    (work / '.nift').mkdir()
    shutil.copy(ROOT / 'mode.json', work / 'mode.json')
    shutil.copy(ROOT / '.nift' / 'config.json', work / '.nift' / 'config.json')
    with gzip.open(records_path, 'rt', encoding='utf-8') as f:
        d = json.load(f)
    recs = d.get('records', d)
    # choose two compact records with DOI/licence/files
    picked = [r for r in recs if r.get('doi') and r.get('files') and 1 <= len(r['files']) <= 8 and r.get('license')]
    mini = picked[:2]
    assert len(mini) == 2, 'could not pick fixture records'
    mini_path = work / 'mini-records.json.gz'
    with gzip.open(mini_path, 'wt', encoding='utf-8') as f:
        json.dump({'source': 'fixture subset', 'count': len(mini), 'records': mini}, f)
    # choose one documentation page with a fenced code block
    mini_docs = work / 'mini-docs'
    mini_docs.mkdir()
    chosen = None
    for jp in sorted(docs_dir.glob('*/*.json')):
        md = jp.with_suffix('.md')
        if not md.exists():
            bs = json.loads(jp.read_text()).get('body', {}).get('content')
            md = jp.parent / bs if bs else md
        if md.exists() and '```' in md.read_text(encoding='utf-8', errors='replace'):
            chosen = jp
            break
    assert chosen, 'no doc with fenced code'
    shutil.copytree(chosen.parent, mini_docs / chosen.parent.name)
    cmd = [sys.executable, str(work / 'scripts' / 'prepare.py'), '--records', str(mini_path),
           '--docs-dir', str(mini_docs), '--stage', 'all', '--force', '--prepare-only']
    p = subprocess.run(cmd, cwd=work, text=True, capture_output=True, env={**os.environ, 'PYTHONPATH': os.environ.get('PYTHONPATH', '')})
    if p.returncode != 0:
        raise SystemExit(p.stderr[-2000:])
    p = subprocess.run([NIFT, 'build', '--all'], cwd=work, text=True, capture_output=True)
    if p.returncode != 0:
        raise SystemExit(p.stdout + p.stderr)
    for root, dirs, files in os.walk(work / 'public'):
        for fn in files:
            try: os.chmod(os.path.join(root, fn), 0o644)
            except OSError: pass
    return mini_path, mini_docs, work / 'public', mini


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--records', required=True)
    ap.add_argument('--docs-dir', required=True)
    ap.add_argument('--fixture', default=str(ROOT / 'state' / 'neg-fixture'))
    ap.add_argument('--out', default=str(ROOT / 'verification' / 'negative-controls.json'))
    a = ap.parse_args()
    work = Path(a.fixture)
    mini_path, mini_docs, site, recs = make_fixture(Path(a.records), Path(a.docs_dir), work)
    rid = str(recs[0]['recid']); rid2 = str(recs[1]['recid'])
    doc_slug = next((mini_docs.glob('*/*.json'))).stem
    # Prefer slug from metadata
    doc_slug = str(json.loads(next(mini_docs.glob('*/*.json')).read_text())[0].get('slug') or doc_slug)
    results = []
    def case(name, fn):
        backups = {}
        try:
            fn(backups)
            res = verify(site, mini_path, mini_docs)
            results.append({'name': name, 'detected': not res['passed'], 'issue_count': res['issue_count'],
                            'issue_types': sorted({i['type'] for i in res['issues']})})
        finally:
            for p, data in backups.items():
                if data is None:
                    try: p.unlink()
                    except OSError: pass
                else:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(data)
    def backup(p, backups):
        backups[p] = p.read_bytes() if p.exists() else None
    rp = site / 'record' / rid / 'index.html'
    dp = site / 'docs' / doc_slug / 'index.html'
    sp = site / 'search-index.json'; sm = site / 'sitemap.xml'; hp = site / 'index.html'; fp = site / 'records' / 'type' / 'dataset' / 'index.html'
    def missing_record(b):
        backup(rp, b); rp.unlink()
    def missing_doi(b):
        backup(rp, b); rp.write_text(rp.read_text().replace(recs[0]['doi'], '10.9999/INVALID'), encoding='utf-8')
    def altered_license(b):
        backup(rp, b); s = rp.read_text(); lic = recs[0]['license']['attribution']; rp.write_text(s.replace(lic, 'TAMPERED-LICENCE'), encoding='utf-8')
    def missing_file_ref(b):
        backup(rp, b); s = rp.read_text(); uri = recs[0]['files'][0]['uri']; rp.write_text(s.replace(uri, uri.rsplit('/', 1)[0] + '/TAMPERED.root'), encoding='utf-8')
    def altered_title(b):
        backup(rp, b); s = rp.read_text(); t = recs[0]['title']; rp.write_text(s.replace(t, t + ' TAMPERED'), encoding='utf-8')
    def missing_doc(b):
        backup(dp, b); dp.unlink()
    def altered_doc_heading(b):
        backup(dp, b); s = dp.read_text()
        import re
        s2 = re.sub(r'(<h1[^>]*>)(.*?)(</h1>)', r'\1TAMPERED HEADING\3', s, count=1, flags=re.S)
        dp.write_text(s2, encoding='utf-8')
    def missing_file_size(b):
        backup(rp, b); s = rp.read_text(); sz = str(recs[0]['files'][0].get('size'))
        # mutate displayed formatted size text if present via helper
        from verify import fmt_size
        h = fmt_size(recs[0]['files'][0].get('size'))
        rp.write_text(s.replace(h, '999.9 PB').replace('999.9 B', '999.9 PB'), encoding='utf-8')
    def missing_relation_metadata(b):
        backup(rp, b); s = rp.read_text()
        # inject an extra record with relations for mutation by editing relation title if fixture record has one; else no-op handled below
        for rel in (recs[0].get('relations') or []):
            if isinstance(rel, dict) and rel.get('title'):
                rp.write_text(s.replace(str(rel['title']), 'TAMPERED RELATION'), encoding='utf-8'); return
        # choose second record if it has relations
        rp2 = site / 'record' / rid2 / 'index.html'
        if rp2.exists():
            backup(rp2, b)
            for rel in (recs[1].get('relations') or []):
                if isinstance(rel, dict) and rel.get('title'):
                    rp2.write_text(rp2.read_text().replace(str(rel['title']), 'TAMPERED RELATION'), encoding='utf-8'); return
        # otherwise mutate publisher text as deterministic fallback
        rp.write_text(s.replace(str(recs[0].get('publisher','CERN Open Data Portal')), 'TAMPERED PUBLISHER'), encoding='utf-8')
    def missing_sitemap(b):
        backup(sm, b); sm.unlink()
    def stale_extra_record(b):
        extra = site / 'record' / '999999' / 'index.html'
        extra.parent.mkdir(parents=True, exist_ok=True)
        backup(extra, b); extra.write_text('<html><body>stale record</body></html>', encoding='utf-8')
    def broken_link(b):
        backup(rp, b); s = rp.read_text(); rp.write_text(s.replace('href="/records/"', 'href="/does-not-exist/"', 1), encoding='utf-8')
    def remove_search_record(b):
        backup(sp, b); d = json.loads(sp.read_text()); d['docs'] = [x for x in d['docs'] if x['u'] != f'/record/{rid}/']; sp.write_text(json.dumps(d))
    def invalid_search_record(b):
        backup(sp, b); d = json.loads(sp.read_text()); d['docs'][0]['x'] = ''; sp.write_text(json.dumps(d))
    def home_stat(b):
        backup(hp, b); s = hp.read_text(); s = s.replace(f'<b>{len(recs)}</b>', '<b>999999</b>', 1); hp.write_text(s, encoding='utf-8')
    def filter_member(b):
        if fp.exists():
            backup(fp, b); s = fp.read_text(); fp.write_text(s.replace(f'/record/{rid}/', '/record/000000/'), encoding='utf-8')
        else:
            # choose any filter page present
            anyf = next((site / 'records').rglob('index.html'))
            backup(anyf, b); anyf.write_text(anyf.read_text().replace(f'/record/{rid}/', '/record/000000/'), encoding='utf-8')
    for name, fn in [('missing_record_page', missing_record), ('missing_doi', missing_doi),
                     ('altered_licence', altered_license), ('missing_file_reference', missing_file_ref),
                     ('altered_record_title', altered_title), ('missing_doc_page', missing_doc),
                     ('altered_doc_heading', altered_doc_heading), ('missing_file_size', missing_file_size), ('missing_relation_or_publisher', missing_relation_metadata), ('missing_sitemap', missing_sitemap),
                     ('stale_extra_record', stale_extra_record), ('broken_internal_link', broken_link),
                     ('remove_search_record', remove_search_record), ('invalid_search_record', invalid_search_record),
                     ('home_stat_mismatch', home_stat), ('missing_filter_member', filter_member)]:
        case(name, fn)
    out = {'cases': results, 'total': len(results), 'detected': sum(r['detected'] for r in results),
           'all_detected': all(r['detected'] for r in results), 'fixture_records': 2, 'fixture_docs': 1}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, indent=1))
    print(json.dumps(out))
    if not out['all_detected']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
