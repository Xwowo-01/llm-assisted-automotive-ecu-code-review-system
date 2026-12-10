# -*- coding: utf-8 -*-
"""API Key 本地持久存储：输入一次后保存，UI 只显示掩码（不可查看明文）"""
import os
import base64

from . import config

_SECRET_FILE = os.path.join(config.PACKAGE_DIR, '.api_key')


def save_key(key):
    """保存 key（base64 混淆后写入隐藏文件 .api_key）"""
    key = (key or '').strip()
    if not key:
        return
    encoded = base64.b64encode(key.encode('utf-8')).decode('utf-8')
    with open(_SECRET_FILE, 'w', encoding='utf-8') as f:
        f.write(encoded)


def load_key():
    """读取已保存的 key"""
    if not os.path.isfile(_SECRET_FILE):
        return ''
    try:
        with open(_SECRET_FILE, encoding='utf-8') as f:
            return base64.b64decode(f.read().strip()).decode('utf-8')
    except Exception:
        return ''


def delete_key():
    """删除已保存的 key"""
    if os.path.isfile(_SECRET_FILE):
        os.remove(_SECRET_FILE)


def has_key():
    return bool(load_key())


def mask_key(key):
    """掩码显示，如 sk-****b74f（只露前3位+后4位）"""
    key = (key or '').strip()
    if not key:
        return ''
    if len(key) <= 8:
        return '****'
    return key[:3] + '****' + key[-4:]


def resolve_key(field_key=None):
    """解析最终使用的 key：界面输入 > 本地保存 > 环境变量 DEEPSEEK_API_KEY"""
    if field_key and field_key.strip():
        return field_key.strip()
    saved = load_key()
    if saved:
        return saved
    return os.environ.get('DEEPSEEK_API_KEY', '')
