# -*- coding: utf-8 -*-
# tbxlib: 独立主题/气泡解密模块（自动抽取）
import os, io, json, hmac, hashlib, base64, zipfile


FORCE_PURE = (os.environ.get('THEMELAB_FORCE_PURE') == '1')
try:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa
    HAVE_CRYPTO = True
except Exception:
    HAVE_CRYPTO = False
try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa
except Exception:
    pass


def zip_find(zf, base):
    for n in zf.namelist():
        if n == base or n.endswith('/' + base):
            return n
    return None


def pkcs7_unpad(b):
    if not b:
        return b
    p = b[-1]
    if 1 <= p <= 16 and len(b) >= p and b[-p:] == bytes([p]) * p:
        return b[:-p]
    return b


def b64d(s): return base64.b64decode(s)

def safe_name(s):
    s = str(s)
    for ch in '/\\:*?"<>|\r\n\t':
        s = s.replace(ch, '_')
    s = s.strip().strip('.')
    return s[:150] or 'unnamed'


def ensure_dir(p):
    if not os.path.exists(p):
        os.makedirs(p)
    return p


def _aes_expand_key(key):
    """返回 (flat, nr)：flat = 16*(nr+1) 字节的轮密钥"""
    _init_aes_tables()
    nk = len(key) // 4
    nr = nk + 6
    words = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    for i in range(nk, 4 * (nr + 1)):
        t = list(words[i - 1])
        if i % nk == 0:
            t = t[1:] + t[:1]
            t = [_SBOX[b] for b in t]
            t[0] ^= _RCON[i // nk - 1]
        elif nk > 6 and i % nk == 4:
            t = [_SBOX[b] for b in t]
        words.append([words[i - nk][j] ^ t[j] for j in range(4)])
    flat = []
    for wd in words:
        flat += wd
    return flat, nr

def _aes_decrypt_block(w, nr, block):
    _init_mul_tables()
    s = [block[i] ^ w[16 * nr + i] for i in range(16)]
    for rnd in range(nr - 1, -1, -1):
        # InvShiftRows + InvSubBytes（逐字节复合）
        t = [0] * 16
        for c in range(4):
            for r in range(4):
                t[c * 4 + r] = _INV_SBOX[s[((c - r) % 4) * 4 + r]]
        s = t
        # AddRoundKey
        s = [s[i] ^ w[16 * rnd + i] for i in range(16)]
        if rnd > 0:
            # InvMixColumns
            o = [0] * 16
            for c in range(4):
                a0, a1, a2, a3 = s[c * 4], s[c * 4 + 1], s[c * 4 + 2], s[c * 4 + 3]
                o[c * 4 + 0] = _MUL14[a0] ^ _MUL11[a1] ^ _MUL13[a2] ^ _MUL9[a3]
                o[c * 4 + 1] = _MUL9[a0] ^ _MUL14[a1] ^ _MUL11[a2] ^ _MUL13[a3]
                o[c * 4 + 2] = _MUL13[a0] ^ _MUL9[a1] ^ _MUL14[a2] ^ _MUL11[a3]
                o[c * 4 + 3] = _MUL11[a0] ^ _MUL13[a1] ^ _MUL9[a2] ^ _MUL14[a3]
            s = o
    return bytes(s)

def _aes_encrypt_block(w, nr, block):
    _init_aes_tables()
    s = [block[i] ^ w[i] for i in range(16)]
    for rnd in range(1, nr + 1):
        s = [_SBOX[b] for b in s]
        # ShiftRows
        t = [0] * 16
        for c in range(4):
            for r in range(4):
                t[c * 4 + r] = s[((c + r) % 4) * 4 + r]
        s = t
        if rnd != nr:
            o = [0] * 16
            for c in range(4):
                a0, a1, a2, a3 = s[c * 4], s[c * 4 + 1], s[c * 4 + 2], s[c * 4 + 3]
                xt0 = ((a0 << 1) ^ (0x1b if a0 & 0x80 else 0)) & 0xff
                xt1 = ((a1 << 1) ^ (0x1b if a1 & 0x80 else 0)) & 0xff
                xt2 = ((a2 << 1) ^ (0x1b if a2 & 0x80 else 0)) & 0xff
                xt3 = ((a3 << 1) ^ (0x1b if a3 & 0x80 else 0)) & 0xff
                o[c * 4 + 0] = xt0 ^ (xt1 ^ a1) ^ a2 ^ a3
                o[c * 4 + 1] = a0 ^ xt1 ^ (xt2 ^ a2) ^ a3
                o[c * 4 + 2] = a0 ^ a1 ^ xt2 ^ (xt3 ^ a3)
                o[c * 4 + 3] = (xt0 ^ a0) ^ a1 ^ a2 ^ xt3
            s = o
        s = [s[i] ^ w[16 * rnd + i] for i in range(16)]
    return bytes(s)

def _pure_aes_cbc_dec(key, iv, data):
    w, nr = _aes_expand_key(key)
    out = bytearray()
    prev = iv
    for off in range(0, len(data) - 15, 16):
        blk = data[off:off + 16]
        dec = _aes_decrypt_block(w, nr, blk)
        out += bytes(a ^ b for a, b in zip(dec, prev))
        prev = blk
    return bytes(out)

def _pure_aes_cbc_enc_block_wrap(key):
    w, nr = _aes_expand_key(key)
    def enc(data):
        out = bytearray()
        for off in range(0, len(data) - 15, 16):
            out += _aes_encrypt_block(w, nr, data[off:off + 16])
        return bytes(out)
    return enc

_COMMONCRYPTO = None

def _init_commoncrypto():
    """iOS 原生 CommonCrypto（libSystem）——硬件加速的 AES-CBC"""
    try:
        import ctypes
    except Exception:
        return None
    for lib in ('/usr/lib/libSystem.B.dylib', 'libSystem.B.dylib', '/usr/lib/libcommonCrypto.dylib',
                'libcommonCrypto.dylib', '/usr/lib/system/libsystem_c.dylib'):
        try:
            cc = ctypes.CDLL(lib)
            if not hasattr(cc, 'CCCrypt'):
                continue
            # 自检：与纯 Python 实现做已知答案对拍（16B 零块，解密方向）
            try:
                pure = _pure_aes_cbc_dec(b'\x00' * 16, b'\x00' * 16, b'\x11' * 16)
                out = ctypes.create_string_buffer(32)
                moved = ctypes.c_size_t(0)
                st = cc.CCCrypt(ctypes.c_uint32(1), ctypes.c_uint32(0), ctypes.c_uint32(0),
                                b'\x00' * 16, ctypes.c_size_t(16), b'\x00' * 16,
                                b'\x11' * 16, ctypes.c_size_t(16), out, ctypes.c_size_t(32), ctypes.byref(moved))
                if st == 0 and int(moved.value) == 16 and out.raw[:16] == pure[:16]:
                    log('CommonCrypto 可用（%s，已知答案对拍通过）' % lib)
                    return cc
                log('CommonCrypto 自检不符（st=%d moved=%d），弃用该库' % (st, moved.value))
            except Exception as e2:
                log('CommonCrypto 自检异常: %s' % str(e2)[:80])
            continue
        except Exception:
            continue
    return None

def _cccrypt_cbc_dec(cc, key, iv, data):
    import ctypes
    out = ctypes.create_string_buffer(len(data) + 32)
    moved = ctypes.c_size_t(0)
    st = cc.CCCrypt(ctypes.c_uint32(1), ctypes.c_uint32(0), ctypes.c_uint32(0),
                    key, ctypes.c_size_t(len(key)), iv,
                    data, ctypes.c_size_t(len(data)), out, ctypes.c_size_t(len(data) + 32), ctypes.byref(moved))
    if st != 0:
        raise RuntimeError('CCCrypt 错误 %d' % st)
    return out.raw[:moved.value]

def aes_cbc_dec(key, iv, data):
    """AES-CBC 解密（返回原始解密结果，含填充；调用方自行 unpad）
    后端顺序：iOS CommonCrypto → cryptography → openssl → 纯 Python"""
    global _COMMONCRYPTO
    if not FORCE_PURE:
        if _COMMONCRYPTO is None:
            _COMMONCRYPTO = _init_commoncrypto() or False
        if _COMMONCRYPTO:
            try:
                return _cccrypt_cbc_dec(_COMMONCRYPTO, key, iv, data)
            except Exception as e:
                log('CommonCrypto 失败，回退: %s' % str(e)[:80])
                _COMMONCRYPTO = False
    if not FORCE_PURE and HAVE_CRYPTO:
        c = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        return c.update(data) + c.finalize()
    if not FORCE_PURE and OPENSSL:
        try:
            p = subprocess.run([OPENSSL, 'enc', '-d', '-aes-256-cbc', '-nopad', '-K', key.hex(), '-iv', iv.hex()],
                               input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if p.returncode == 0 and len(p.stdout) == len(data):
                return p.stdout
        except Exception:
            pass
    return _pure_aes_cbc_dec(key, iv, data)

def aes_gcm_dec(key, nonce, ct, aad):
    """AES-256-GCM 解密（ct 含 16 字节 tag）"""
    if not FORCE_PURE and HAVE_CRYPTO:
        return AESGCM(key).decrypt(nonce, ct, aad)
    # 纯 Python：AES-CTR + GHASH
    from_pure = _gcm_decrypt_pure(key, nonce, ct, aad)
    return from_pure


def decrypt_theme_pkg_bytes(zip_bytes, key64, out_dir, verify_hmac=True, include_json=False):
    """主题包（index.bin + themebox.dat）→ 写出文件，返回 meta 列表"""
    zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    idxn = zip_find(zf, 'index.bin')
    datn = zip_find(zf, 'themebox.dat')
    if not idxn or not datn:
        raise RuntimeError('包内缺少 index.bin / themebox.dat')
    idx = zf.read(idxn)
    dat = zf.read(datn)
    fkey, hkey = key64[:32], key64[32:64]
    if idx[:4] != b'TIDX':
        raise RuntimeError('index.bin 头部无效')
    iv = idx[5:21]
    body = idx[0x35:]
    body = body[:len(body) // 16 * 16]
    hmac_ok = None
    if verify_hmac:
        hmac_ok = hmac.new(hkey, iv + body, hashlib.sha256).digest() == idx[0x15:0x35]
    pt = pkcs7_unpad(aes_cbc_dec(fkey, iv, body))
    manifest = json.loads(pt.decode('utf-8', 'replace'))
    files = manifest.get('files') or {}
    ensure_dir(out_dir)
    meta = []
    bad = 0
    for name, info in files.items():
        blob = dat[info['offset']:info['offset'] + info['encrypted_size']]
        fiv = b64d(info['iv'])
        dec = pkcs7_unpad(aes_cbc_dec(fkey, fiv, blob))
        if verify_hmac:
            try:
                if hmac.new(hkey, fiv + blob, hashlib.sha256).digest() != b64d(info['hmac']):
                    bad += 1
            except Exception:
                pass
        out_name = safe_name(name.replace('/', '_'))
        p = os.path.join(out_dir, out_name)
        open(p, 'wb').write(dec)
        meta.append({'name': out_name, 'path': p, 'size': len(dec)})
    # 配套文件
    extras = 0
    used = set(m['name'] for m in meta)
    for n in zf.namelist():
        if n in (idxn, datn) or n.endswith('/'):
            continue
        base = os.path.basename(n)
        if not include_json and base.lower().endswith('.json'):
            continue
        out_name = safe_name(base)
        if out_name in used:
            continue
        used.add(out_name)
        p = os.path.join(out_dir, out_name)
        data = zf.read(n)
        open(p, 'wb').write(data)
        meta.append({'name': out_name, 'path': p, 'size': len(data)})
        extras += 1
    stats = {'ok': len(files) - bad, 'bad_hmac': bad, 'total': len(files), 'index_hmac_ok': bool(hmac_ok), 'extras': extras}
    return meta, stats

