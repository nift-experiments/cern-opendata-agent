#!/usr/bin/env python3
"""Round 3 CERN Open Data exact reconciliation benchmark (both variants).

Runs cumulative batches against a baseline incremental repo and compares every
generated route/context/state/public artifact with an independent clean build.
Also supports independent batches and targeted adversarial cases.
"""
from __future__ import annotations
import argparse, copy, gzip, hashlib, json, os, re, shutil, subprocess, sys, time
from pathlib import Path

BASE = Path('/root/cern'); REPOS = BASE / 'repos'; WORK = BASE / 'work'; OUT = BASE / 'evidence'
PYTHON = sys.executable; NIFT = '/root/nift'; REC = WORK / 'opendata-compact.json.gz'; DOCS = WORK / 'sources/opendata-docs/docs'
ENV = dict(os.environ, PYTHONPATH='/usr/local/lib/python3.12/site-packages')


def run(cmd, cwd=None, timeout=1800):
    t = time.perf_counter(); p = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, timeout=timeout, env=ENV); dt = time.perf_counter() - t
    if p.returncode != 0:
        raise RuntimeError('FAIL ' + repr(cmd) + '\n' + p.stdout[-2000:] + p.stderr[-2000:])
    return dt, p.stdout, p.stderr


def clean(repo):
    for d in ('generated', 'public', 'state'):
        shutil.rmtree(repo / d, ignore_errors=True)
    n = repo / '.nift'
    if n.exists():
        for x in list(n.iterdir()):
            if x.name != 'config.json':
                if x.is_dir(): shutil.rmtree(x, ignore_errors=True)
                else: x.unlink(missing_ok=True)


def copytree(src, dst):
    shutil.rmtree(dst, ignore_errors=True); dst.mkdir(parents=True)
    for n in ('scripts', 'templates', 'assets', 'mode.json', 'source'):
        p = src / n
        if p.is_dir(): shutil.copytree(p, dst / n)
        elif p.exists(): shutil.copy(p, dst / n)
    (dst / '.nift').mkdir(); shutil.copy(src / '.nift/config.json', dst / '.nift/config.json')


def sha_tree(root, exts=None, skip=()):
    out = {}
    root = Path(root)
    if not root.exists(): return out
    for p in root.rglob('*'):
        if not p.is_file(): continue
        rel = p.relative_to(root).as_posix()
        if rel in skip: continue
        if exts and not rel.endswith(exts): continue
        out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def compare_state(inc, cleanp):
    res = {}
    specs = [
        ('routes', inc/'generated/routes', cleanp/'generated/routes', ('.json',)),
        ('html', inc/'public', cleanp/'public', ('.html',)),
        ('state_generated', inc/'generated', cleanp/'generated', ('.json',)),
    ]
    for label, r1, r2, exts in specs:
        a = sha_tree(r1, exts, skip=('manifest.json',)); b = sha_tree(r2, exts, skip=('manifest.json',))
        if label == 'state_generated':
            # Only compare state manifests; route JSONs already covered above.
            a = {k: v for k, v in a.items() if not k.startswith('routes/')}
            b = {k: v for k, v in b.items() if not k.startswith('routes/')}
        miss = sorted(set(b)-set(a)); extra = sorted(set(a)-set(b)); diff = sorted(k for k in set(a)&set(b) if a[k] != b[k])
        res[label] = {'clean': len(b), 'inc': len(a), 'missing': len(miss), 'extra': len(extra), 'different': len(diff),
                      'sample_missing': miss[:3], 'sample_extra': extra[:3], 'sample_diff': diff[:5]}
    # Semantic checks of additional derived artifacts
    try:
        s1 = json.loads((inc/'public/search-index.json').read_text()); s2 = json.loads((cleanp/'public/search-index.json').read_text())
        res['search'] = {'equal': s1 == s2, 'bytes_equal': (inc/'public/search-index.json').read_bytes() == (cleanp/'public/search-index.json').read_bytes(), 'docs': len(s1.get('docs', []))}
    except Exception as e: res['search'] = {'error': str(e)}
    try:
        x1 = json.loads((inc/'public/search-exact.json').read_text()); x2 = json.loads((cleanp/'public/search-exact.json').read_text())
        res['search_exact'] = {'equal': x1 == x2}
    except Exception as e: res['search_exact'] = {'error': str(e)}
    try:
        import re as _re
        l1 = _re.findall(r'<loc>([^<]+)</loc>', (inc/'public/sitemap.xml').read_text()); l2 = _re.findall(r'<loc>([^<]+)</loc>', (cleanp/'public/sitemap.xml').read_text())
        res['sitemap'] = {'equal': l1 == l2, 'count': len(l1)}
    except Exception as e: res['sitemap'] = {'error': str(e)}
    if (inc/'public/data/records-index.json').exists():
        try:
            d1 = json.loads((inc/'public/data/records-index.json').read_text()); d2 = json.loads((cleanp/'public/data/records-index.json').read_text())
            res['agent_records_index'] = {'equal': d1 == d2, 'count': len(d1)}
        except Exception as e: res['agent_records_index'] = {'error': str(e)}
    try:
        t1 = json.loads((inc/'.nift/tracked.json').read_text()); t2 = json.loads((cleanp/'.nift/tracked.json').read_text())
        res['tracked'] = {'equal': t1 == t2, 'count': len(t1.get('tracked', []))}
    except Exception as e: res['tracked'] = {'error': str(e)}
    res['exact'] = all(res[k]['missing'] == 0 and res[k]['extra'] == 0 and res[k]['different'] == 0 for k in ('routes', 'html', 'state_generated')) and \
                   res['search'].get('equal') and res['search_exact'].get('equal') and res['sitemap'].get('equal') and res['tracked'].get('equal') and \
                   (res.get('agent_records_index', {'equal': True}).get('equal'))
    return res


def make_ops(records, total=30000):
    recs = sorted(records, key=lambda r: (len(str(r.get('recid'))), str(r.get('recid'))))
    upd_sources = recs[:19000]; del_sources = list(reversed(recs))[:6500]
    ops = []; ui = 0; di = 0; add_id = 900000
    for k in range(total):
        mod = k % 5
        if mod in (0, 1, 2):
            rec = copy.deepcopy(upd_sources[ui]); ui += 1
            rid = str(rec['recid']); kind = ui % 8
            if kind == 0: rec['title'] = str(rec.get('title', '')) + ' [R3 updated]'
            elif kind == 1:
                ab = rec.get('abstract'); ab = ab if isinstance(ab, dict) else {'description': str(ab or '')}; ab = dict(ab)
                ab['description'] = str(ab.get('description', '')) + ' R3 metadata update'; rec['abstract'] = ab
            elif kind == 2:
                rec['doi'] = (str(rec['doi']).rsplit('.', 1)[0] + '.R3' + str(k)) if rec.get('doi') else '10.7483/OPENDATA.R3.0000.' + str(k % 10000)
            elif kind == 3:
                authors = rec.get('authors') if isinstance(rec.get('authors'), list) else []
                rec['authors'] = list(authors) + [{'name': 'R3 Test Author'}]
            elif kind == 4:
                cols = list(rec.get('collections') or []); cols.append('CMS-Simulated-Datasets'); rec['collections'] = sorted(set(cols))
            elif kind == 5:
                files = rec.get('files')
                if isinstance(files, list) and files:
                    files = copy.deepcopy(files); files[0]['checksum'] = 'adler32:' + ('%08x' % ((int(str(files[0].get('checksum', 'adler32:0')).split(':')[-1], 16) + 1) & 0xffffffff)); files[0]['size'] = int(files[0].get('size') or 0) + 1024; rec['files'] = files
                else: rec['note'] = 'R3 metadata note update'
            elif kind == 6:
                lic = rec.get('license') if isinstance(rec.get('license'), dict) else {'attribution': 'CC0-1.0'}
                lic = dict(lic); lic['attribution'] = 'MIT' if lic.get('attribution') == 'CC0-1.0' else 'CC0-1.0'; rec['license'] = lic
            else:
                rel = list(rec.get('relations') or []) if isinstance(rec.get('relations'), list) else []
                rel.append({'title': 'R3 related resource ' + str(k), 'type': 'isRelatedTo'}); rec['relations'] = rel
            ops.append({'op': 'update', 'recid': rid, 'record': rec})
        elif mod == 3:
            rec = del_sources[di]; di += 1; ops.append({'op': 'delete', 'recid': str(rec['recid'])})
        else:
            rid = str(add_id + k)
            rec = {'recid': rid, 'title': 'R3 added dataset ' + str(k), 'doi': '10.7483/OPENDATA.R3.' + str(k).zfill(4) + '.ADD' + str(k % 10),
                   'type': {'primary': 'Dataset', 'secondary': ['Simulated']}, 'experiment': ['CMS'], 'collaboration': {'name': 'CMS collaboration'},
                   'accelerator': 'CERN-LHC', 'date_published': '2026', 'publisher': 'CERN Open Data Portal', 'license': {'attribution': 'CC0-1.0'},
                   'collections': ['CMS-Derived-Datasets'], 'categories': {'primary': 'Higgs'}, 'abstract': {'description': 'R3 test added record ' + str(k)},
                   'distribution': {'formats': ['root'], 'number_events': 12000, 'number_files': 1, 'size': 2048},
                   'files': [{'uri': 'root://eospublic.cern.ch//eos/opendata/test/r3_' + str(k) + '.root', 'checksum': 'adler32:%08x' % (k % 0xffffffff), 'size': 2048}]}
            ops.append({'op': 'add', 'recid': rid, 'record': rec})
    return ops


def apply_cumulative(base_records, cum_ops):
    d = {str(r['recid']): copy.deepcopy(r) for r in base_records}
    for ch in cum_ops:
        if ch['op'] == 'delete': d.pop(str(ch['recid']), None)
        else: d[str(ch['recid'])] = copy.deepcopy(ch['record'])
    return list(d.values())


def run_variant(variant, mode, batches, base_records, ops, independent_sizes=()):
    src = REPOS / ('cern-opendata' if mode == 'faithful' else 'cern-opendata-agent')
    inc = REPOS / f'r3-od-inc-{mode}'; cleanp = REPOS / f'r3-od-clean-{mode}'
    copytree(src, inc)
    (inc / 'mode.json').write_text(json.dumps({'mode': mode}))
    clean(inc)
    t0 = time.perf_counter()
    dt, out, _ = run([PYTHON, str(inc / 'scripts/prepare.py'), '--records', str(REC), '--docs-dir', str(DOCS), '--stage', 'all', '--force', '--all'], inc)
    baseline = {'wall': round(dt, 3), 'output': out.strip().splitlines()[-1]}
    print(variant, 'baseline', baseline, flush=True)
    results = []; pos = 0; cum = []; mod_path = WORK / f'r3-modified-{variant}.json'
    for size in batches:
        sl = ops[pos:pos + size]; pos += size; cum = cum + sl
        chf = WORK / f'r3-changes-{variant}-{size}.json'; chf.write_text(json.dumps(sl, separators=(',', ':')))
        dtm, outm, _ = run([PYTHON, str(inc / 'scripts/maintain.py'), '--changes', str(chf)], inc)
        maint = json.loads(outm.strip().splitlines()[-1])
        modrecs = apply_cumulative(base_records, cum)
        mod_path.write_text(json.dumps({'source': 'R3 cumulative modified', 'count': len(modrecs), 'records': modrecs}, separators=(',', ':')))
        copytree(src, cleanp); (cleanp / 'mode.json').write_text(json.dumps({'mode': mode})); clean(cleanp)
        dtc, outc, _ = run([PYTHON, str(cleanp / 'scripts/prepare.py'), '--records', str(mod_path), '--docs-dir', str(DOCS), '--stage', 'all', '--force', '--all'], cleanp)
        cmp = compare_state(inc, cleanp)
        rec = {'batch': size, 'variant': variant, 'mode': mode, 'incremental_wall': round(dtm, 3), 'clean_wall': round(dtc, 3), 'speedup': round(dtc / dtm, 2), 'maint': maint, 'compare': cmp}
        print(json.dumps({k: rec[k] for k in ('variant','batch','incremental_wall','clean_wall','speedup')}), 'exact=', cmp['exact'], 'diff=', cmp['routes']['different'], cmp['html']['different'], flush=True)
        results.append(rec)
        (OUT / f'r3-od-batch-{variant}.json').write_text(json.dumps({'baseline': baseline, 'batches': results}, indent=1))
        mod_path.unlink(missing_ok=True)
    # Independent batches starting from the same baseline state: restore inc from a clean baseline copy for each independent slice.
    if independent_sizes:
        base_copy = REPOS / f'r3-od-base-{mode}'
        # rebuild baseline fresh for snapshot
        copytree(src, base_copy); (base_copy / 'mode.json').write_text(json.dumps({'mode': mode})); clean(base_copy)
        run([PYTHON, str(base_copy / 'scripts/prepare.py'), '--records', str(REC), '--docs-dir', str(DOCS), '--stage', 'all', '--force', '--all'], base_copy)
        ind_results = []
        for kind_filter, size in independent_sizes:
            if kind_filter == 'updates': sl = [o for o in ops if o['op'] == 'update'][:size]
            elif kind_filter == 'additions': sl = [o for o in ops if o['op'] == 'add'][:size]
            elif kind_filter == 'deletions': sl = [o for o in ops if o['op'] == 'delete'][:size]
            else: sl = ops[:size]
            # restore baseline copy to inc
            copytree(base_copy / 'scripts', inc / 'scripts') if False else None
            shutil.rmtree(inc / 'generated', ignore_errors=True); shutil.rmtree(inc / 'public', ignore_errors=True)
            niftdir = inc / '.nift'
            if niftdir.exists():
                for x in list(niftdir.iterdir()):
                    if x.name != 'config.json':
                        if x.is_dir(): shutil.rmtree(x, ignore_errors=True)
                        else: x.unlink(missing_ok=True)
            shutil.copytree(base_copy / 'generated', inc / 'generated'); shutil.copytree(base_copy / 'public', inc / 'public')
            for sub in ('tracked.json', 'public', 'generated'):
                bp = base_copy / '.nift' / sub
                ip = inc / '.nift' / sub
                if bp.is_dir(): shutil.copytree(bp, ip, dirs_exist_ok=True)
                elif bp.exists(): shutil.copy(bp, ip)
            chf = WORK / f'r3-ind-{variant}-{kind_filter}-{size}.json'; chf.write_text(json.dumps(sl, separators=(',', ':')))
            dtm, outm, _ = run([PYTHON, str(inc / 'scripts/maintain.py'), '--changes', str(chf)], inc)
            maint = json.loads(outm.strip().splitlines()[-1])
            cleanp2 = REPOS / f'r3-od-indclean-{variant}'; copytree(src, cleanp2); (cleanp2 / 'mode.json').write_text(json.dumps({'mode': mode})); clean(cleanp2)
            modrecs = apply_cumulative(base_records, sl)
            modpath = WORK / f'r3-ind-{variant}-{kind_filter}.json'; modpath.write_text(json.dumps({'records': modrecs}, separators=(',', ':')))
            dtc, outc, _ = run([PYTHON, str(cleanp2 / 'scripts/prepare.py'), '--records', str(modpath), '--docs-dir', str(DOCS), '--stage', 'all', '--force', '--all'], cleanp2)
            cmp = compare_state(inc, cleanp2)
            rec = {'variant': variant, 'kind': kind_filter, 'size': len(sl), 'incremental_wall': round(dtm, 3), 'clean_wall': round(dtc, 3), 'maint': maint, 'compare': cmp}
            print(json.dumps({k: rec[k] for k in ('variant','kind','size','incremental_wall','clean_wall')}), 'exact=', cmp['exact'], flush=True)
            ind_results.append(rec); modpath.unlink(missing_ok=True)
        (OUT / f'r3-od-independent-{variant}.json').write_text(json.dumps({'independent': ind_results}, indent=1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--variants', default='faithful,agent')
    ap.add_argument('--batches', default='1,10,100,1000,10000,25000')
    ap.add_argument('--independent', default='')
    a = ap.parse_args()
    base = json.load(gzip.open(REC, 'rt'))['records']
    ops = make_ops(base, 30000)
    batches = [int(x) for x in a.batches.split(',') if x]
    ind = []
    if a.independent:
        for spec in a.independent.split(','):
            kind, size = spec.split(':'); ind.append((kind, int(size)))
    for variant in a.variants.split(','):
        mode = 'faithful' if variant == 'faithful' else 'agent'
        run_variant(variant, mode, batches, base, ops, ind)
    print('OD_BATCH_V3_DONE', flush=True)

if __name__ == '__main__':
    main()
