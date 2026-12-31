#!/usr/bin/env python3
"""Small shared helpers for CERN Nift migration preparation (stdlib only)."""
from __future__ import annotations
import hashlib, html as _html, json, os, re, tempfile
from pathlib import Path
try:
    import orjson as _orjson
except Exception:
    _orjson = None

def loads_json(data):
    if _orjson is not None:
        return _orjson.loads(data)
    if isinstance(data, bytes):
        data = data.decode('utf-8')
    return json.loads(data)

def dumps_json(obj):
    if _orjson is not None:
        return _orjson.dumps(obj).decode('utf-8')
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'))

def read_json(path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    try:
        return loads_json(p.read_bytes())
    except Exception:
        return default

def write_text_if_changed(path, text):
    p = Path(path); p.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode('utf-8')
    if not p.exists():
        p.write_bytes(data); return True
    if p.read_bytes() == data:
        return False
    tmp = p.with_name(p.name + f'.tmp.{os.getpid()}')
    tmp.write_bytes(data); os.replace(tmp, p)
    return True

def write_json_if_changed(path, obj, compact=False, indent=1):
    if _orjson is not None:
        data = _orjson.dumps(obj)
        p = Path(path); p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            p.write_bytes(data); return True
        if p.read_bytes() == data:
            return False
        tmp = p.with_name(p.name + f'.tmp.{os.getpid()}')
        tmp.write_bytes(data); os.replace(tmp, p)
        return True
    if compact:
        text = json.dumps(obj, ensure_ascii=False, separators=(',', ':'))
    else:
        text = json.dumps(obj, ensure_ascii=False, indent=indent)
    return write_text_if_changed(path, text)

def write_json_direct(path, obj):
    p = Path(path)
    data = _orjson.dumps(obj) if _orjson is not None else json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    parent = p.parent
    try:
        os.mkdir(parent)
    except FileExistsError:
        pass
    except OSError:
        parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    except FileExistsError:
        if p.read_bytes() == data:
            return False
        tmp = p.with_name(p.name + f'.tmp.{os.getpid()}')
        tmp.write_bytes(data); os.replace(tmp, p)
        return True
    try:
        view = memoryview(data)
        while view:
            n = os.write(fd, view)
            view = view[n:]
    finally:
        os.close(fd)
    return True

def dumps_json_bytes(obj):
    if _orjson is not None:
        return _orjson.dumps(obj)
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')

def write_bytes_if_changed(path, data):
    p = Path(path); p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_bytes(data); return True
    if p.read_bytes() == data:
        return False
    tmp = p.with_name(p.name + f'.tmp.{os.getpid()}')
    tmp.write_bytes(data); os.replace(tmp, p)
    return True

def sha256_file(path, n=None):
    try:
        with open(path, 'rb') as f:
            return hashlib.file_digest(f, 'sha256').hexdigest()
    except Exception:
        h = hashlib.sha256()
        with open(path, 'rb') as f:
            for chunk in iter(lambda: f.read(1 << 20), b''):
                h.update(chunk)
        return h.hexdigest()

def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()

def record_key(obj):
    if _orjson is not None:
        data = _orjson.dumps(obj, option=_orjson.OPT_SORT_KEYS)
    else:
        data = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(data).hexdigest()

def load_manifest(root):
    return read_json(Path(root)/'generated'/'manifest.json', {}) or {}

def save_manifest(root, manifest):
    return write_json_if_changed(Path(root)/'generated'/'manifest.json', manifest, compact=True)

_ESC_MAP = str.maketrans({'&': '&amp;', '<': '&lt;', '>': '&gt;'})
_ATTR_MAP = str.maketrans({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#x27;'})

from functools import lru_cache

@lru_cache(maxsize=65536)
def _esc_short(t):
    return t.translate(_ESC_MAP)

@lru_cache(maxsize=32768)
def _attr_short(t):
    return t.translate(_ATTR_MAP)

def esc(s):
    t = str(s or '')
    return _esc_short(t) if len(t) <= 96 else t.translate(_ESC_MAP)

def attr(s):
    t = str(s or '')
    return _attr_short(t) if len(t) <= 96 else t.translate(_ATTR_MAP)

_WS_RE = re.compile(r'\s+')
_TAG_RE = re.compile(r'<[^>]+>')
def strip_tags(s):
    return _WS_RE.sub(' ', _TAG_RE.sub(' ', s or '')).strip()
