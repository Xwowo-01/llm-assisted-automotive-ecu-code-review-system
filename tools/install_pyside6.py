# -*- coding: utf-8 -*-
"""用 urllib 直连下载 PySide6-Essentials + shiboken6 的 wheel，再本地安装（规避 pip 索引卡死）"""
import json
import os
import sys
import subprocess
import urllib.request

DL = r'E:\AutoMIL\CrossHairTest\tools\downloads'
os.makedirs(DL, exist_ok=True)


def get_json(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'pip'})
    return json.load(urllib.request.urlopen(req, timeout=60))


def download(url, dest):
    req = urllib.request.Request(url, headers={'User-Agent': 'pip'})
    with urllib.request.urlopen(req, timeout=600) as r, open(dest, 'wb') as f:
        total = 0
        while True:
            c = r.read(1 << 20)
            if not c:
                break
            f.write(c)
            total += len(c)
            if total % (20 << 20) < (1 << 20):
                print('  %d MB' % (total >> 20), flush=True)
    return total


# 1) 找最新版本
d = get_json('https://pypi.org/pypi/PySide6-Essentials/json')
ver = d['info']['version']
print('PySide6-Essentials 最新版本:', ver, flush=True)

wheels = []
for pkg in ['shiboken6', 'PySide6-Essentials']:
    pj = get_json('https://pypi.org/pypi/%s/json' % pkg)
    url = None
    # 优先精确版本，其次用最新 urls
    for f in pj['releases'].get(ver, []) + list(pj.get('urls', [])):
        fn = f['filename']
        # cp310-abi3 wheel 兼容 Python 3.10+（含 3.12）
        if fn.endswith('win_amd64.whl'):
            url = f['url']
            break
    if not url:
        print('!! 未找到 %s 的 cp312 win_amd64 wheel' % pkg)
        sys.exit(1)
    dest = os.path.join(DL, os.path.basename(url))
    print('下载 %s ...' % os.path.basename(url), flush=True)
    download(url, dest)
    print('完成 %.1f MB' % (os.path.getsize(dest) / 1e6), flush=True)
    wheels.append(dest)

# 2) 本地安装
print('本地安装 wheel ...', flush=True)
r = subprocess.run([sys.executable, '-m', 'pip', 'install', '--no-input', '--no-index'] + wheels,
                   capture_output=True, text=True, encoding='utf-8', errors='replace')
print(r.stdout[-1500:], flush=True)
print(r.stderr[-1500:], flush=True)
print('exit', r.returncode, flush=True)
