# -*- coding: utf-8 -*-
"""下载 cppcheck + CBMC 到 tools/downloads/（走 gh-proxy 通道，已验证可通）"""
import urllib.request, os

BASE = r'E:\AutoMIL\CrossHairTest\tools'
DL = os.path.join(BASE, 'downloads')
os.makedirs(DL, exist_ok=True)

TARGETS = [
    ('cppcheck-2.21.0-x64-Setup.msi',
     'https://gh-proxy.com/https://github.com/danmar/cppcheck/releases/download/2.21.0/cppcheck-2.21.0-x64-Setup.msi'),
    ('cbmc-6.11.0-win64.msi',
     'https://gh-proxy.com/https://github.com/diffblue/cbmc/releases/download/cbmc-6.11.0/cbmc-6.11.0-win64.msi'),
]

MSI_MAGIC = b'\xd0\xcf\x11\xe0'


def is_msi(path):
    if not os.path.exists(path):
        return False
    with open(path, 'rb') as f:
        return f.read(4) == MSI_MAGIC


def download(url, dest):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=180) as r, open(dest, 'wb') as f:
        total = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            total += len(chunk)
            print('  %d MB' % (total >> 20), flush=True)
    return total


for name, url in TARGETS:
    dest = os.path.join(DL, name)
    if is_msi(dest):
        print('已存在(跳过):', name, '%.1f MB' % (os.path.getsize(dest) / 1e6), flush=True)
        continue
    print('下载:', name, flush=True)
    try:
        sz = download(url, dest)
        ok = is_msi(dest)
        print('完成: %s  %.1f MB  %s' % (name, sz / 1e6, 'MSI魔数OK' if ok else '!! 不是MSI(可能下载到错误页)'), flush=True)
    except Exception as e:
        print('失败: %s  %s  %s' % (name, type(e).__name__, str(e)[:120]), flush=True)

print('全部结束。', flush=True)
