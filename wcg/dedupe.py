# -*- coding: utf-8 -*-
# wcg/dedupe.py — 素材库去重打扫（每包保留最早一份，删除后传副本）
import os, re, json, time, urllib.request, urllib.error
PAT = os.environ['TBX_PAT']
DRY = os.environ.get('DRY', '0') == '1'
API = 'https://api.github.com'
OWNER = 'ThemeBox-DIY'

def req(url, method='GET', tries=5):
    h = {'Authorization': 'token ' + PAT, 'User-Agent': 'dd', 'Accept': 'application/vnd.github+json'}
    r = urllib.request.Request(url, headers=h, method=method)
    for i in range(tries):
        try:
            resp = urllib.request.urlopen(r, timeout=90)
            b = resp.read().decode()
            return resp.status, (json.loads(b) if b else None)
        except urllib.error.HTTPError as e:
            if e.code == 404: return 404, None
            if e.code in (403, 429):
                time.sleep(30 + i * 30); continue
            time.sleep(8 + i * 8)
        except Exception:
            time.sleep(8 + i * 8)
    return -1, None

def main():
    st, sr = req(API + '/search/repositories?q=user:%s&per_page=100' % OWNER)
    stores = []
    for r in (sr or {}).get('items', []):
        nm = r['name']
        mm = re.match(r'tbx-([tb])-materials-(\d+)$', nm)
        if mm:
            stores.append((mm.group(1), int(mm.group(2)), nm))
    stores.sort(key=lambda x: (x[0], x[1]))
    print('stores(%d):' % len(stores), [s[2] for s in stores], flush=True)

    seen = set()
    deleted = 0; kept = 0; failed = 0
    for kind, num, repo in stores:
        rels = None
        st, rels = req(API + '/repos/%s/%s/releases?per_page=100' % (OWNER, repo))
        for rel in (rels or []):
            page = 1
            while True:
                st, aa = req(API + '/repos/%s/%s/releases/%d/assets?per_page=100&page=%d' % (OWNER, repo, rel['id'], page))
                if aa is None: break
                for a in aa:
                    nm = a['name']
                    if not (nm.startswith('t_') or nm.startswith('b_')) or not nm.endswith('.zip'):
                        continue
                    i2 = nm[2:-4]
                    if i2 in seen:
                        if DRY:
                            deleted += 1
                        else:
                            st2, _ = req(API + '/repos/%s/%s/releases/assets/%d' % (OWNER, repo, a['id']), method='DELETE')
                            if st2 in (204, 200):
                                deleted += 1
                            else:
                                failed += 1
                            time.sleep(0.85)
                    else:
                        seen.add(i2); kept += 1
                    if (deleted + failed) and (deleted + failed) % 100 == 0:
                        print('..progress: del=%d keep=%d fail=%d (at %s)' % (deleted, kept, failed, repo), flush=True)
                if len(aa) < 100: break
                page += 1
    print('DEDUPE DONE: 删除=%d 保留=%d 失败=%d %s' % (deleted, kept, failed, '(DRY RUN)' if DRY else ''), flush=True)

if __name__ == '__main__':
    main()
