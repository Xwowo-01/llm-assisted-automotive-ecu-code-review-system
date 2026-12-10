# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, r'E:\AutoMIL\CrossHairTest')
from symbolic_reasoning import fixpoint, harness, secret_store

# 测试 _strip_markdown
fence = chr(96) * 3
sample = fence + 'c\nint x;\n' + fence
print('strip 测试:', repr(fixpoint._strip_markdown(sample)))

key = secret_store.resolve_key()
c = r'E:\AutoMIL\CrossHairTest\CodePack1\ACC_FollowingControl.c'
f, fm = fixpoint.rewrite(c, 1000, 'llm', key, log=print)
h, entry, hm = harness.build(f, 'llm', key, log=print)

for p in (f, h):
    txt = open(p, encoding='utf-8', errors='ignore').read()
    print(p.split('\\')[-1], '-> 含围栏:', (fence in txt), '| 首行:', repr(txt.splitlines()[0][:40]))
