#!/usr/bin/env python3
"""Incremental metadata maintenance for the CERN Open Data Nift project.

Applies add/update/delete record changes to an existing built project without
re-reading the full source archive. Updates route contexts, facets, search,
sitemap and tracking, then Nift builds only affected pages. Authoritative
scientific payloads are never downloaded.
"""
from __future__ import annotations
import argparse, html as hmod, json, os, re, shutil, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import prepare as P
from cernlib import read_json, write_json_if_changed, write_text_if_changed, strip_tags, attr, esc
ROOT=Path(__file__).resolve().parents[1]; GEN=ROOT/'generated'; PUBLIC=ROOT/'public'; NIFT='/home/nick/.local/bin/nift'
def ensure_globals():
    if P.KNOWN_RECIDS == set() and (GEN/'recids.json').exists():
        P.KNOWN_RECIDS = set(read_json(GEN/'recids.json', []) or [])
    if P.KNOWN_DOCS == set() and (GEN/'docs-meta.json').exists():
        P.KNOWN_DOCS = {str(d.get('slug')) for d in (read_json(GEN/'docs-meta.json', []) or [])}
def facet_values(r):
    out=set()
    if r.get('type_primary'): out.add(('type',P.slug(r['type_primary'])))
    for e in r.get('experiments',[]): out.add(('experiment',P.slug(e)))
    for c in r.get('collections',[]): out.add(('collection',P.slug(c)))
    for c in r.get('categories',[]): out.add(('category',P.slug(c)))
    if r.get('license'): out.add(('license',P.slug(r['license'])))
    return out
def update_filter_page(facet,key,changes):
    # changes list of (rid,title,add_bool)
    fp=GEN/'routes'/'records'/facet/key/'index.json'
    if not fp.exists(): return None
    ctx=json.loads(fp.read_text(encoding='utf-8'))
    ids=ctx.get('ids',[])
    html=ctx.get('list_html','')
    changed=False
    for rid,title,add in changes:
        if add:
            if rid not in ids:
                # insert sorted by (len,id) to match full preparation order
                ids.append(rid); ids.sort(key=lambda x:(len(x),x)); changed=True
                html=html.replace('</ul>', f'<li><a href="/record/{attr(rid)}/">{esc(title)}</a> <span class="rid">#{esc(rid)}</span></li></ul>',1)
        else:
            if rid in ids:
                ids=[x for x in ids if x!=rid]; changed=True
                html=re.sub(r'<li><a href="/record/'+re.escape(attr(rid))+r'/">.*?</a> <span class="rid">#'+re.escape(esc(rid))+r'</span></li>','',html,flags=re.S)
                if not html.strip(): html='<ul class="record-list"></ul>'
    if changed:
        ctx['ids']=ids; ctx['count']=len(ids); ctx['list_html']=html
        ctx['description']=f'{len(ids)} CERN Open Data records for {facet} {key}'
        write_json_if_changed(fp,ctx,compact=True)
        return ('records/%s/%s/index'%(facet,key),ctx)
    return None
def maintain(changes_path:Path, build=True):
    t0=time.perf_counter(); changes=json.loads(Path(changes_path).read_text(encoding='utf-8'))
    if isinstance(changes,dict): changes=changes.get('changes',[])
    manifest=P.load_manifest(ROOT); ensure_globals()
    rec_hash=manifest.get('records',{}).get('hash',{})
    known=set(P.KNOWN_RECIDS)
    changed_routes=[]; changed_rec_meta=[]; removed_ids=[]
    # load old metadata for changed/deleted
    old_ctx={}
    for ch in changes:
        rid=str(ch['recid'])
        rf=GEN/'routes'/'record'/rid/'index.json'
        if rf.exists():
            try: old_ctx[rid]=json.loads(rf.read_text(encoding='utf-8'))
            except Exception: pass
    new_ctx={}
    for ch in changes:
        rid=str(ch['recid']); op=ch.get('op','update')
        if op=='delete':
            rf=GEN/'routes'/'record'/rid/'index.json'
            if rf.exists(): rf.unlink(); changed_routes.append('record/%s/index'%rid)
            out=PUBLIC/'record'/rid/'index.html'
            if out.exists(): out.unlink()
            old_ctx.get(rid,{}); rec_hash.pop(rid,None); known.discard(rid); removed_ids.append(rid)
            continue
        rec=ch.get('record')
        if rec is None: raise ValueError('change for '+rid+' missing raw record')
        ctx=P.make_record(rec); new_ctx[rid]=ctx
        rf=GEN/'routes'/'record'/rid/'index.json'
        if write_json_if_changed(rf,ctx,compact=True): changed_routes.append('record/%s/index'%rid)
        key=ctx['record_hash']; rec_hash[rid]=key; known.add(rid)
        changed_rec_meta.append((rid,ctx))
    P.KNOWN_RECIDS=known
    P.write_json_if_changed(GEN/'recids.json',sorted(known),compact=True)
    # Load search cache early to reuse canonical record titles for filter rebuilding.
    cache_path=GEN/'search-cache.json'; cache=read_json(cache_path,{}) or {'entries':{}}
    entries=dict(cache.get('entries',{}))
    new_titles={rid:ctx.get('title',rid) for rid,ctx in changed_rec_meta}
    def title_for(rid):
        if rid in new_titles: return new_titles[rid]
        e=entries.get('record/%s/index'%rid)
        return e.get('t',rid) if e else rid
    # filter pages updates
    facet_changes={}
    affected=set()
    for rid,ctx in changed_rec_meta:
        o=old_ctx.get(rid); old_f=facet_values(o) if o else set(); new_f=facet_values(ctx)
        for f in old_f-new_f: facet_changes.setdefault(f,[]).append((rid,'',False)); affected.add(f)
        for f in new_f-old_f: facet_changes.setdefault(f,[]).append((rid,ctx['title'],True)); affected.add(f)
        # if title changed but facet membership same: update title text in facet pages
        if o and o.get('title')!=ctx['title']:
            for f in old_f & new_f: facet_changes.setdefault(f,[]).append((rid,ctx['title'],None)); affected.add(f)
    for rid in removed_ids:
        o=old_ctx.get(rid)
        if o:
            for f in facet_values(o): facet_changes.setdefault(f,[]).append((rid,'',False)); affected.add(f)
    filter_results=[]
    for facet,key in sorted(affected):
        fp=GEN/'routes'/'records'/facet/key/'index.json'
        if not fp.exists(): continue
        ctx=json.loads(fp.read_text(encoding='utf-8')); ids=list(ctx.get('ids',[])); changed=False
        for rid,title,add in facet_changes[(facet,key)]:
            if add is True:
                if rid not in ids: ids.append(rid); changed=True
            elif add is False:
                if rid in ids: ids=[x for x in ids if x!=rid]; changed=True
            else:
                # title-only update is reflected when rebuilding html below
                changed=True
        if changed:
            ids.sort(key=lambda x:(len(x),x))
            items=''.join(f'<li><a href="/record/{attr(rid)}/">{esc(title_for(rid))}</a> <span class="rid">#{esc(rid)}</span></li>' for rid in ids)
            ctx['ids']=ids; ctx['count']=len(ids); ctx['list_html']='<ul class="record-list">'+items+'</ul>'
            ctx['description']=f'{len(ids)} CERN Open Data records for {facet} {key}'
            write_json_if_changed(fp,ctx,compact=True); changed_routes.append('records/%s/%s/index'%(facet,key)); filter_results.append((facet,key,ctx))
    # update indexes-data/home/records counts if additions/deletions or file size changed
    added_count=sum(1 for ch in changes if ch.get('op')=='add')
    # maintain idx data
    idxpath=GEN/'indexes-data.json'; idxdata=read_json(idxpath,{}) or {}
    if idxdata:
        # recompute changed facet counts from filter pages for links; update counts only
        idxdata['record_count']=len(known)
        # adjust total files/size on adds/deletes/updates using old/new ctx
        delta_files=0; delta_size=0
        for rid,ctx in changed_rec_meta:
            o=old_ctx.get(rid,{})
            delta_files += int(ctx.get('files_count') or 0)-int(o.get('files_count') or 0)
            delta_size += int(ctx.get('size') or 0)-int(o.get('size') or 0)
        for rid in removed_ids:
            o=old_ctx.get(rid,{})
            delta_files -= int(o.get('files_count') or 0); delta_size -= int(o.get('size') or 0)
        idxdata['total_files']=int(idxdata.get('total_files',0))+delta_files
        idxdata['total_size']=int(idxdata.get('total_size',0))+delta_size
        # update facet count link entries for affected
        def update_links(links,facet,counts):
            for x in links:
                m=re.search(r'/'+facet+r'/([^/]+)/$',x.get('url',''))
                if m and m.group(1) in counts: x['count']=counts[m.group(1)]
        # derive counts from filter results/context
        fcounts={}
        for facet,key,ctx in filter_results: fcounts.setdefault(facet,{})[key]=ctx['count']
        for facet in ('type','experiment','collection','category'):
            update_links(idxdata.get(facet+'_links',[]),facet,fcounts.get(facet,{}))
            for x in idxdata.get('facets',{}).get(facet,[]):
                m=re.search(r'/'+facet+r'/([^/]+)/$',x.get('url',''))
                if m and m.group(1) in fcounts.get(facet,{}): x['count']=fcounts[facet][m.group(1)]
        P.write_json_if_changed(idxpath,idxdata,compact=True)
        # rewrite home and records index if present
        homef=GEN/'routes'/'index.json'; 
        if homef.exists():
            home=read_json(homef,{})
            home['record_count']=idxdata['record_count']; home['total_files']=idxdata['total_files']; home['total_size_h']=P.fmt_size(idxdata['total_size'])
            for facet in ('type','experiment','collection','category'):
                keyname=facet+'_links'
                if keyname in home: home[keyname]=idxdata.get(keyname,home.get(keyname,[]))
            if write_json_if_changed(homef,home,compact=True): changed_routes.append('index')
        recf=GEN/'routes'/'records'/'index.json'
        if recf.exists():
            rec=read_json(recf,{})
            rec['record_count']=idxdata['record_count']; rec['filter_count']=idxdata.get('filter_count',len(known))
            rec['facets']=[{'facet':facet,'items':idxdata.get('facets',{}).get(facet,[])} for facet in ('type','experiment','collection','category','license')]
            if write_json_if_changed(recf,rec,compact=True): changed_routes.append('records/index')
    # search cache update (entries loaded earlier)
    for rid in removed_ids:
        entries.pop('record/%s/index'%rid,None)
    for rid,ctx in changed_rec_meta:
        ent=P.search_entry('record/%s/index'%rid,ctx)
        if ent: entries['record/%s/index'%rid]=ent
    # update filter entries? only if ids changed (entry x includes first 500 ids); update affected filter entries
    for facet,key in affected:
        route='records/%s/%s/index'%(facet,key); rf=GEN/'routes'/(route+'.json')
        if rf.exists():
            try: entries[route]=P.search_entry(route,json.loads(rf.read_text()))
            except Exception: pass
    if write_json_if_changed(cache_path,{'entries':entries},compact=True):
        docs_out=sorted(entries.values(),key=lambda e:e['u'])
        P.write_text_if_changed(PUBLIC/'search-index.json',json.dumps({'version':1,'docs':docs_out},ensure_ascii=False,separators=(',',':')))
    # sitemap update
    smf=PUBLIC/'sitemap.xml'
    if smf.exists():
        sm=smf.read_text(encoding='utf-8')
        for rid in removed_ids: sm=re.sub(r'<url><loc>https://opendata\.cern\.ch/record/'+re.escape(rid)+r'/</loc></url>','',sm)
        for rid,ctx in changed_rec_meta:
            if f'/record/{rid}/' not in sm or not old_ctx.get(rid):
                if f'<loc>https://opendata.cern.ch/record/{rid}/</loc>' not in sm:
                    sm=sm.replace('</urlset>',f'<url><loc>https://opendata.cern.ch/record/{rid}/</loc></url></urlset>')
        P.write_text_if_changed(smf,sm)
    # tracked registry update
    trf=ROOT/'.nift'/'tracked.json'; tr=read_json(trf,{}) or {'tracked':[]}
    tracked=[t for t in tr.get('tracked',[]) if t['name'] not in {'record/%s/index'%rid for rid in removed_ids}]
    byname={t['name']:t for t in tracked}
    for rid,ctx in changed_rec_meta:
        nm='record/%s/index'%rid
        byname[nm]={'name':nm,'title':ctx['title'],'template':'templates/record.html'}
        if nm not in [t['name'] for t in tracked]: tracked.append(byname[nm])
    # update titles for filter/home/record index? tracked title updates not necessary for route output
    P.write_json_if_changed(trf,{'tracked':tracked})
    # manifest update
    manifest.setdefault('records',{})['hash']=rec_hash; manifest['records']['count']=len(known); manifest['records_sha']=None
    P.save_manifest(ROOT,manifest)
    # build affected pages (incremental)
    build_secs=0; rebuilt=0
    if build:
        t=time.perf_counter(); p=subprocess.run([NIFT,'build'],cwd=ROOT,text=True,capture_output=True); build_secs=time.perf_counter()-t
        if p.returncode!=0: raise RuntimeError(p.stdout+p.stderr)
        m=re.search(r'(\d+) files? (?:were )?(?:re)?built',p.stdout); rebuilt=int(m.group(1)) if m else 0
    return {'changes':len(changes),'changed_record_routes':len(changed_rec_meta),'deleted':len(removed_ids),'affected_facets':len(affected),'changed_routes':len(changed_routes)+len(affected),'write_seconds':round(time.perf_counter()-t0-build_secs,3),'build_seconds':round(build_secs,3),'rebuilt':rebuilt,'total_seconds':round(time.perf_counter()-t0,3)}
if __name__=='__main__':
    ap=argparse.ArgumentParser(); ap.add_argument('--changes',required=True); ap.add_argument('--no-build',action='store_true'); a=ap.parse_args()
    print(json.dumps(maintain(Path(a.changes),build=not a.no_build)))
