# -*- coding: utf-8 -*-
# wcg/sync.py — ThemeBox 素材库"增量同步"（新增主题/气泡 → 解密入库）
# 依赖: TBX_PAT(GitHub), SB2_URL/SB2_KEY(uqeir 只读), 清单/状态存于 wcg-ci
import os, sys, json, time, io, base64, zipfile, tempfile, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tbxlib

PAT = os.environ['TBX_PAT']
SB2U = os.environ['SB2_URL'].rstrip('/')
SB2K = os.environ['SB2_KEY']
LIMIT = int(os.environ.get('LIMIT', '300'))
API = 'https://api.github.com'
OWNER = 'ThemeBox-DIY'
CI = 'ThemeBox-DIY/wcg-ci'

def req(url, token=None, method='GET', data=None, ctype=None, accept='application/vnd.github+json', timeout=300, tries=4):
    h = {'User-Agent': 'tbxsync', 'Accept': accept}
    if token: h['Authorization'] = 'token ' + token
    if ctype: h['Content-Type'] = ctype
    r = urllib.request.Request(url, data=data, method=method, headers=h)
    last = None
    for i in range(tries):
        try:
            return urllib.request.urlopen(r, timeout=timeout)
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 404: return None
            if e.code in (403, 429):
                ra = e.headers.get('Retry-After')
                try: wait = int(ra)
                except Exception: wait = 40 + i * 30
                print('throttle %s wait %ds' % (e.code, wait), flush=True)
                time.sleep(min(wait, 300)); continue
            time.sleep(8 + i * 8)
        except Exception:
            time.sleep(8 + i * 8)
    if last: raise last
    raise RuntimeError('req failed: ' + url)

def jreq(url, token=None, **kw):
    r = req(url, token, **kw)
    return None if r is None else json.loads(r.read().decode())

def jreq2(path):
    url = SB2U + '/rest/v1/' + path
    r = urllib.request.Request(url, headers={'apikey': SB2K, 'Authorization': 'Bearer ' + SB2K, 'User-Agent': 'tbxsync'})
    for i in range(5):
        try:
            return json.loads(urllib.request.urlopen(r, timeout=90).read().decode())
        except Exception:
            time.sleep(4 + i * 4)
    return []

def ghget(path):
    r = req('%s/repos/%s/contents/%s' % (API, CI, path), PAT, accept='application/vnd.github.raw')
    return json.loads(r.read().decode()) if r else None

def ghput(path, obj, msg):
    url = '%s/repos/%s/contents/%s' % (API, CI, path)
    data = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode()
    for attempt in range(4):
        sha = None
        cur = jreq(url, PAT)
        if cur and cur.get('sha'): sha = cur['sha']
        body = {'message': msg, 'content': base64.b64encode(data).decode()}
        if sha: body['sha'] = sha
        try:
            req(url, PAT, method='PUT', data=json.dumps(body).encode(), ctype='application/json')
            return
        except Exception as e:
            if '409' in str(e) or 'Conflict' in str(e):
                time.sleep(2 + attempt * 2); continue
            if attempt == 3: raise
            time.sleep(3)

def ensure_store(kind, store):
    repo = 'tbx-%s-materials-%d' % (kind, store)
    r = req('%s/repos/%s/%s' % (API, OWNER, repo), PAT)
    if r is None:
        req('%s/user/repos' % API, PAT, method='POST', ctype='application/json',
            data=json.dumps({'name': repo, 'private': True, 'auto_init': True,
                             'description': 'ThemeBox %s解密素材库 #%d（增量同步）' % ('主题' if kind == 't' else '气泡', store)}).encode())
        time.sleep(2)
    rel = jreq('%s/repos/%s/%s/releases/tags/materials' % (API, OWNER, repo), PAT)
    if rel and rel.get('id'): return repo, rel['id']
    rr = req('%s/repos/%s/%s/releases' % (API, OWNER, repo), PAT, method='POST', ctype='application/json',
             data=json.dumps({'tag_name': 'materials', 'name': 'materials', 'body': 'ThemeBox 解密素材（自动同步）'}).encode())
    return repo, (json.loads(rr.read().decode())['id'] if rr else None)

def upload(repo, rid, name, data):
    url = 'https://uploads.github.com/repos/%s/%s/releases/%d/assets?name=%s' % (OWNER, repo, rid, urllib.parse.quote(name))
    for i in range(5):
        try:
            r = urllib.request.Request(url, data=data, method='POST', headers={
                'Authorization': 'token ' + PAT, 'User-Agent': 'tbxsync',
                'Accept': 'application/vnd.github+json', 'Content-Type': 'application/zip'})
            resp = urllib.request.urlopen(r, timeout=900)
            try:
                j = json.loads(resp.read().decode())
                return j.get('id') and 201 or resp.status, j.get('id')
            except Exception:
                return resp.status, None
        except urllib.error.HTTPError as e:
            if e.code == 422:
                txt = e.read().decode(errors='ignore')
                if 'already_exists' in txt: return 201
                return 0
            if e.code in (403, 429):
                time.sleep(45 + i * 45); continue
            if e.code >= 500:
                time.sleep(15 + i * 15); continue
            return 0
        except Exception:
            time.sleep(12 + i * 12)
    return 0

def dl_asset(aid):
    r = req('%s/repos/%s/themebox-packs/releases/assets/%d' % (API, OWNER, int(aid)), PAT, accept='application/octet-stream', timeout=900)
    if r is None: raise RuntimeError('asset 404')
    return r.read()

def main():
    manifest = ghget('tbx/materials_manifest.json') or {'t': [], 'b': []}
    libidx = ghget('tbx/materials_index.json') or {'t': {}, 'b': {}}
    state = ghget('tbx/sync_state.json') or {'t_store': 111, 't_count': 0, 'b_store': 11, 'b_count': 0}
    mt, mb = set(manifest.get('t', [])), set(manifest.get('b', []))
    _ex = set()
    try:
        _ex = set((ghget('tbx/exclude.json') or {}).get('ids', []))
        mt |= _ex; mb |= _ex
        print('exclude ids: %d' % len(_ex), flush=True)
    except Exception:
        pass
    print('manifest: t=%d b=%d | state=%s' % (len(mt), len(mb), state), flush=True)

    # 1) 当前全量条目（库=数据库）
    items = []
    off = 0
    while True:
        rows = jreq2('tb_themes?select=theme_id,name,auth,key64,updated_at&order=theme_id.asc&limit=1000&offset=%d' % off)
        for r in rows:
            if r.get('key64'): items.append(('t', r['theme_id'], r.get('name') or '', r.get('auth') or '', r['key64'], r.get('updated_at')))
        if len(rows) < 1000: break
        off += 1000
    off = 0
    while True:
        rows = jreq2('tb_bubbles?select=bubble_id,name,auth,key64,updated_at&order=bubble_id.asc&limit=1000&offset=%d' % off)
        for r in rows:
            if r.get('key64'): items.append(('b', r['bubble_id'], r.get('name') or '', r.get('auth') or '', r['key64'], r.get('updated_at')))
        if len(rows) < 1000: break
        off += 1000
    # 1.5) catalog-fill: 批量源可能漏掉最新条目（目录为准补齐）
    try:
        _had = set(x[1] for x in items)
        _miss = []
        for _ep, _k in (('theme', 't'), ('bubble', 'b')):
            try:
                _rq = urllib.request.Request('https://t.themebox.ccwu.cc/tb-catalog-versions?kind=' + _ep + '&key=tbrelay-7f3a9c', headers={'User-Agent': 'tb-sync'})
                _jd = json.loads(urllib.request.urlopen(_rq, timeout=60).read().decode())
                for _row in (_jd.get('rows') or []):
                    _i2 = _row.get('id')
                    if _i2 and _i2 not in _had and _i2 not in mt and _i2 not in mb:
                        _miss.append((_k, _i2))
            except Exception:
                pass
        if _miss:
            print('catalog-fill: %d missing from bulk source' % len(_miss), flush=True)
            for _c in range(0, len(_miss), 100):
                _chunk = _miss[_c:_c + 100]
                _ids = [_x[1] for _x in _chunk]
                _is_t = _chunk[0][0] == 't'
                _tb = 'tb_themes' if _is_t else 'tb_bubbles'
                _idc = 'theme_id' if _is_t else 'bubble_id'
                _url = ('https://t.themebox.ccwu.cc/dbr/rest/v1/' + _tb + '?select=' + _idc + ',name,auth,key64,updated_at&or=(' + _idc + '.in.(' + ','.join(_ids) + '))')
                try:
                    _rq2 = urllib.request.Request(_url, headers={'User-Agent': 'tb-sync', 'apikey': 'dbr-7f3a9c-bridge-2026', 'Authorization': 'Bearer dbr-7f3a9c-bridge-2026'})
                    _rows2 = json.loads(urllib.request.urlopen(_rq2, timeout=90).read().decode())
                except Exception:
                    _rows2 = []
                _got = 0
                for _r2 in _rows2:
                    _i3 = _r2.get(_idc)
                    if not _i3 or not _r2.get('key64'):
                        continue
                    _got += 1
                    items.append((_chunk[0][0], _i3, _r2.get('name') or '', _r2.get('auth') or '', _r2['key64'], _r2.get('updated_at')))
                print('catalog-fill chunk %d: got %d/%d' % (_c // 100, _got, len(_chunk)), flush=True)
    except Exception as _e:
        print('catalog-fill fail: %s' % str(_e)[:100], flush=True)
    _meta_fp = {}
    try:
        _m0 = ghget('tbx/materials_meta.json') or {}
        if isinstance(_m0, dict):
            _meta_fp = _m0
    except Exception:
        _meta_fp = {}
    todo = []
    n_new = 0
    n_upd = 0
    for x in items:
        _in = (x[1] in mt) if x[0] == 't' else (x[1] in mb)
        if not _in:
            todo.append((x[0], x[1], x[2], x[3], x[4], 'new'))
            n_new += 1
        else:
            _cur = x[5] if len(x) > 5 else None
            _m0 = _meta_fp.get(x[1])
            if _m0 and _cur and str(_m0) != str(_cur):
                todo.append((x[0], x[1], x[2], x[3], x[4], 'upd'))
                n_upd += 1
    print('total items=%d | 待处理: 新=%d 更=%d' % (len(items), n_new, n_upd), flush=True)
    state['run'] = {
        'state': 'running' if todo else 'idle',
        'startedAt': int(time.time()),
        'todo': len(todo[:LIMIT]), 'done': 0, 'done_t': 0, 'done_b': 0,
        'bytes': 0, 'fail': 0, 'current': '',
        'recent': [],
        'pending': [{'i': x[1], 'n': x[2], 'k': x[0]} for x in todo[:LIMIT]][:300],
    }
    try:
        ghput('tbx/sync_state.json', state, 'sync run start')
    except Exception as e:
        print('state start put fail:', str(e)[:80], flush=True)
    if not todo:
        try:
            _chg9 = 0
            for x in items:
                _cid = x[1]
                if len(x) > 5 and x[5]:
                    if _meta_fp.get(_cid) != x[5]:
                        _meta_fp[_cid] = x[5]
                        _chg9 += 1
            if _chg9:
                ghput('tbx/materials_meta.json', _meta_fp, 'sync meta(idle) +%d' % _chg9)
                print('meta updated(idle): +%d (total %d)' % (_chg9, len(_meta_fp)), flush=True)
        except Exception as _e9:
            print('meta idle fail: %s' % str(_e9)[:90], flush=True)
        state['run']['finishedAt'] = int(time.time())
        try: ghput('tbx/sync_state.json', state, 'sync idle')
        except Exception: pass
        print('无新增，退出', flush=True); return

    # 2) 包资产映射（一次性拉全量资产名）
    amap = {}
    for page in (1, 2, 3):
        rl = jreq('%s/repos/%s/themebox-packs/releases?per_page=100&page=%d' % (API, OWNER, page), PAT)
        if not rl: break
        for rel in rl:
            for a in rel.get('assets', []):
                nm = a.get('name', '')
                if nm.endswith('.zip'):
                    i2 = nm[:-4]
                    if i2 not in amap: amap[i2] = a['id']
        if len(rl) < 100: break
    print('asset map: %d' % len(amap), flush=True)

    done_n = 0
    repo = None; rid = None
    _fail_ids = set()
    for (kind, i, name, auth, k64, _mode) in todo[:LIMIT]:
        try:
            aid = amap.get(i)
            if not aid:
                run = state.get('run') or {}
                run['fail'] = int(run.get('fail', 0)) + 1
                try: run['pending'] = [p for p in run.get('pending', []) if p.get('i') != i]
                except Exception: pass
                state['run'] = run
                try: ghput('tbx/sync_state.json', state, 'sync state')
                except Exception: pass
                _fail_ids.add(i)
                print('[skip] %s 无包资产' % i, flush=True); continue
            if _mode == 'upd':
                try:
                    _old = (libidx.get('t' if kind == 't' else 'b') or {}).get(i) or []
                    if len(_old) >= 2 and _old[0] and _old[1]:
                        _dr = urllib.request.Request('%s/repos/%s/%s/releases/assets/%s' % (API, OWNER, _old[0], _old[1]), method='DELETE', headers={'Authorization': 'token ' + PAT, 'User-Agent': 'tb-sync', 'Accept': 'application/vnd.github+json'})
                        urllib.request.urlopen(_dr, timeout=60)
                        print('   old asset deleted for %s' % i, flush=True)
                except Exception as _e:
                    print('   old del skip: %s' % str(_e)[:80], flush=True)
            zb = dl_asset(aid)
            tmp = tempfile.mkdtemp(prefix='s_')
            meta, stats = tbxlib.decrypt_theme_pkg_bytes(zb, bytes.fromhex(k64), tmp, verify_hmac=True)
            zio = io.BytesIO()
            with zipfile.ZipFile(zio, 'w', zipfile.ZIP_DEFLATED) as zf:
                zf.writestr('_info.txt', '名称: %s\n作者: %s\n类型: %s\nID: %s\n解密文件数: %d\nHMAC: 全部通过\n'
                            % (name, auth, '气泡' if kind == 'b' else '主题', i, len(meta)))
                folder = (name or i).strip().rstrip('.') or i
                for m2 in meta:
                    zf.write(m2['path'], arcname=folder + '/' + str(m2['name']).replace('..', '_'))
            data = zio.getvalue()
            # 目标店选择
            cur_kind = repo[4] if repo else None
            need_new = (repo is None) or (cur_kind != kind)
            if kind == 't' and state['t_count'] >= 800:
                need_new = True; state['t_store'] += 1; state['t_count'] = 0
            if kind == 'b' and state['b_count'] >= 800:
                need_new = True; state['b_store'] += 1; state['b_count'] = 0
            if need_new:
                repo, rid = ensure_store(kind, state['t_store'] if kind == 't' else state['b_store'])
            zname = ('t_' if kind == 't' else 'b_') + i + '.zip'
            code, _aid = upload(repo, rid, zname, data)
            if code in (200, 201):
                if kind == 't': state['t_count'] += 1; mt.add(i)
                else: state['b_count'] += 1; mb.add(i)
                try: libidx.setdefault(kind, {})[i] = [repo, _aid, len(data), name]
                except Exception: pass
                done_n += 1
                run = state.get('run') or {}
                run['done'] = int(run.get('done', 0)) + 1
                if kind == 't': run['done_t'] = int(run.get('done_t', 0)) + 1
                else: run['done_b'] = int(run.get('done_b', 0)) + 1
                run['bytes'] = int(run.get('bytes', 0)) + len(data)
                run['current'] = ('主题-' if kind == 't' else '气泡-') + (name or i)
                try:
                    run.setdefault('recent', []).insert(0, {'i': i, 'n': name or i, 'k': kind, 'mb': round(len(data) / 1e6, 1), 'at': int(time.time())})
                    del run['recent'][8:]
                except Exception: pass
                try: run['pending'] = [p for p in run.get('pending', []) if p.get('i') != i]
                except Exception: pass
                state['run'] = run
                print('[%d] %s ok %.1fMB -> %s' % (done_n, i, len(data) / 1e6, repo), flush=True)
            else:
                run = state.get('run') or {}
                run['fail'] = int(run.get('fail', 0)) + 1
                state['run'] = run
                _fail_ids.add(i)
                print('[%d] %s upload code=%s' % (done_n, i, code), flush=True)
            if done_n % 10 == 0:
                manifest = {'t': sorted(mt), 'b': sorted(mb)}
                ghput('tbx/materials_manifest.json', manifest, 'sync manifest +%d' % done_n)
            try: ghput('tbx/sync_state.json', state, 'sync state')
            except Exception: pass
            time.sleep(1.0)
        except Exception as e:
            try:
                run = state.get('run') or {}
                run['fail'] = int(run.get('fail', 0)) + 1
                state['run'] = run
                ghput('tbx/sync_state.json', state, 'sync state')
            except Exception: pass
            _fail_ids.add(i)
            print('[err] %s %s' % (i, str(e)[:140]), flush=True)
    try:
        run = state.get('run') or {}
        run['state'] = 'done'
        run['finishedAt'] = int(time.time())
        run['current'] = ''
        state['run'] = run
    except Exception: pass
    try:
        _pend2 = set(x[1] for x in todo[LIMIT:])
        _chg = 0
        for x in items:
            _cid = x[1]
            if len(x) > 5 and x[5]:
                if _cid in _fail_ids or _cid in _pend2:
                    continue
                if _meta_fp.get(_cid) != x[5]:
                    _meta_fp[_cid] = x[5]
                    _chg += 1
        if _chg:
            ghput('tbx/materials_meta.json', _meta_fp, 'sync meta +%d' % _chg)
            print('meta updated: +%d (total %d)' % (_chg, len(_meta_fp)), flush=True)
    except Exception as _e:
        print('meta save fail: %s' % str(_e)[:90], flush=True)
    manifest = {'t': sorted(mt - _ex), 'b': sorted(mb - _ex)}
    ghput('tbx/materials_manifest.json', manifest, 'sync manifest final')
    ghput('tbx/sync_state.json', state, 'sync state final')
    if done_n:
        try:
            libidx['v'] = 4
            libidx['time'] = int(time.time())
            ghput('tbx/materials_index.json', libidx, 'sync idx +%d' % done_n)
        except Exception as e:
            print('idx push fail:', str(e)[:100], flush=True)
    print('SYNC DONE: +%d | manifest t=%d b=%d' % (done_n, len(mt), len(mb)), flush=True)
    if len(todo) > LIMIT:
        print('还有 %d 个待处理（下轮继续）' % (len(todo) - LIMIT), flush=True)

if __name__ == '__main__':
    main()
