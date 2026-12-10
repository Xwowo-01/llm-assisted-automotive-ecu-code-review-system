# -*- coding: utf-8 -*-
"""简单设置持久化（JSON 文件），用于保存主题、最近浏览目录等"""
import os
import json

from . import config

_SETTINGS_FILE = os.path.join(config.PACKAGE_DIR, '.settings.json')


def _load():
    if os.path.isfile(_SETTINGS_FILE):
        try:
            with open(_SETTINGS_FILE, encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def get(key, default=None):
    return _load().get(key, default)


def set(key, value):
    data = _load()
    data[key] = value
    with open(_SETTINGS_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
