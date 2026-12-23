"""Портреты существ: галерея dnd.su -> локальный кэш -> карточка отряда.

Чистый модуль без Qt: сеть и файловые операции блокирующие, поэтому вызываются
из QThread (qt_app._portrait_async). Индекс — battle_settings/portraits.json,
файлы — battle_cache/portraits/. Повторный запуск берёт картинку с диска.
"""
import base64
import hashlib
import json
import os
import random
import re

import requests

INDEX_FILE = os.path.join('battle_settings', 'portraits.json')
CACHE_DIR = os.path.join('battle_cache', 'portraits')
HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                         'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36'}
EXT_RE = re.compile(r'\.(jpe?g|png|webp|gif)(?:\?|#|$)', re.I)
MAGIC = (b'\xff\xd8', b'\x89PNG', b'GIF8', b'RIFF', b'BM')


def _load_index():
    try:
        with open(INDEX_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_index(idx):
    try:
        os.makedirs(os.path.dirname(INDEX_FILE), exist_ok=True)
        with open(INDEX_FILE, 'w', encoding='utf-8') as f:
            json.dump(idx, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def urls_for(type_name):
    return list((_load_index().get(type_name) or {}).get('urls') or [])


def set_urls(type_name, urls):
    """Запоминает галерею типа (дедуп с сохранением порядка)."""
    clean, seen = [], set()
    for u in urls or []:
        if u and u not in seen and EXT_RE.search(u):
            seen.add(u)
            clean.append(u)
    idx = _load_index()
    entry = idx.get(type_name) or {}
    entry['urls'] = clean
    entry['index'] = 0 if clean else None
    idx[type_name] = entry
    _save_index(idx)
    return clean


def pick(type_name, index=None):
    """Выбирает индекс картинки: заданный или случайный (не повторяя текущий)."""
    idx = _load_index()
    entry = idx.get(type_name) or {}
    urls = entry.get('urls') or []
    if not urls:
        return None
    if index is None:
        cur = entry.get('index')
        if len(urls) > 1:
            choices = [i for i in range(len(urls)) if i != cur]
            index = random.choice(choices)
        else:
            index = 0
    index = max(0, min(len(urls) - 1, int(index)))
    entry['index'] = index
    entry['urls'] = urls
    idx[type_name] = entry
    _save_index(idx)
    return index


def _cache_path(url):
    ext = (EXT_RE.search(url).group(1) if EXT_RE.search(url) else 'jpg').lower()
    if ext == 'jpeg':
        ext = 'jpg'
    return os.path.join(CACHE_DIR, hashlib.sha1(url.encode('utf-8')).hexdigest() + '.' + ext)


def local_path(type_name):
    """Уже скачанный файл выбранной картинки или None (без сети)."""
    if not type_name:
        return None
    entry = _load_index().get(type_name) or {}
    urls = entry.get('urls') or []
    i = entry.get('index')
    if urls and i is not None and 0 <= int(i) < len(urls):
        p = _cache_path(urls[int(i)])
        if os.path.exists(p) and os.path.getsize(p) > 0:
            return p
    stored = entry.get('file')
    if stored and os.path.exists(stored) and os.path.getsize(stored) > 0:
        return stored
    return None


_NAME_TAIL = re.compile(
    r'(?:[\s_]+(?:\d+|копия(?:\s+\d+)?|\(копия(?:\s+\d+)?\)))$', re.I)

MIME_BY_EXT = {
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.png': 'image/png',
    '.webp': 'image/webp',
    '.gif': 'image/gif',
    '.bmp': 'image/bmp',
}


def mime_for_path(path):
    ext = os.path.splitext(path or '')[1].lower()
    return MIME_BY_EXT.get(ext, 'application/octet-stream')


def portrait_stamp(path):
    """Ключ кэша: путь, размер и время правки. Смена картинки меняет ключ."""
    if not path or not os.path.exists(path):
        return None
    try:
        stat = os.stat(path)
    except OSError:
        return None
    raw = f'{os.path.abspath(path)}:{stat.st_size}:{int(stat.st_mtime)}'
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:20]


def type_candidates(enemy):
    """Имена типов, под которыми может лежать портрет существа."""
    seen = []

    def add(value):
        text = str(value or '').strip()
        if text and text not in seen:
            seen.append(text)

    add(getattr(enemy, 'army_type', None))
    name = str(getattr(enemy, 'name', '') or '').strip()
    add(name)
    trimmed = name
    for _ in range(3):
        nxt = _NAME_TAIL.sub('', trimmed).strip()
        if nxt == trimmed:
            break
        trimmed = nxt
        add(trimmed)
    add(getattr(enemy, 'type', None))
    return seen


def local_path_for_enemy(enemy):
    """Локальный файл портрета существа без сети."""
    if enemy is None:
        return None
    for key in type_candidates(enemy):
        path = local_path(key)
        if path:
            return path
    return None


def portrait_key_for_enemy(enemy):
    path = local_path_for_enemy(enemy)
    return portrait_stamp(path) if path else None


def catalog_portraits():
    """Все уже скачанные портреты: ключ → (путь, mime)."""
    found = {}
    for type_name in _load_index():
        path = local_path(type_name)
        key = portrait_stamp(path) if path else None
        if key and key not in found:
            found[key] = (path, mime_for_path(path))
    return found


def resolve_portrait(key):
    """Путь и MIME по ключу из снимка экрана игрока."""
    if not key:
        return None
    hit = catalog_portraits().get(str(key))
    if hit is None:
        return None
    path, mime = hit
    if not os.path.exists(path) or os.path.getsize(path) <= 0:
        return None
    return path, mime


def download(url):
    path = _cache_path(url)
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    r = requests.get(url, headers=HEADERS, timeout=15)
    if r.status_code != 200:
        raise RuntimeError(f'Картинка отдала код {r.status_code}')
    data = r.content
    if not data or not any(data.startswith(m) for m in MAGIC):
        raise RuntimeError('По ссылке не изображение')
    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(path, 'wb') as f:
        f.write(data)
    return path


def ensure_local(type_name, index=None):
    """Блокирующая: выбирает картинку, качает при необходимости, отдаёт путь."""
    urls = urls_for(type_name)
    if not urls:
        return None
    i = pick(type_name, index)
    return {'path': download(urls[i]), 'index': i, 'total': len(urls)}


def find_and_cache(type_name):
    """Ищет монстра по имени на dnd.su и подтягивает его галерею (для пресетов)."""
    urls = urls_for(type_name)
    if not urls:
        import bestiary_core
        results = bestiary_core.search_monsters(bestiary_core.fetch_search(type_name), type_name)
        if not results:
            return None
        page = bestiary_core.fetch(results[0]['url'])
        urls = bestiary_core.extract_gallery(page, results[0]['url'])
        if not urls:
            return None
        set_urls(type_name, urls)
    return ensure_local(type_name, None)

def get_framing(type_name):
    """Сохранённый кадр типа (пустой dict -> возьмётся DEFAULT_FRAMING)."""
    entry = _load_index().get(type_name) or {}
    return dict(entry.get('framing') or {})


def set_framing(type_name, framing):
    idx = _load_index()
    entry = idx.get(type_name) or {}
    entry['framing'] = dict(framing)
    idx[type_name] = entry
    _save_index(idx)


def _mime_for(path, data):
    lower = (path or '').lower()
    if data.startswith(b'\x89PNG') or lower.endswith('.png'):
        return 'image/png'
    if data.startswith(b'GIF8') or lower.endswith('.gif'):
        return 'image/gif'
    if data.startswith(b'RIFF') or lower.endswith('.webp'):
        return 'image/webp'
    return 'image/jpeg'


def _ext_for(mime, path=''):
    mime = (mime or '').lower()
    if 'png' in mime or str(path).lower().endswith('.png'):
        return 'png'
    if 'gif' in mime or str(path).lower().endswith('.gif'):
        return 'gif'
    if 'webp' in mime or str(path).lower().endswith('.webp'):
        return 'webp'
    return 'jpg'


def export_bundle(type_names):
    """Портреты для файла боя: галерея и сами картинки, чтобы файл можно было перенести."""
    bundle = {}
    idx = _load_index()
    seen = []
    for name in type_names or []:
        if not name or name in seen:
            continue
        seen.append(name)
        entry = idx.get(name) or {}
        item = {
            'urls': list(entry.get('urls') or []),
            'index': entry.get('index'),
            'framing': dict(entry.get('framing') or {}),
        }
        path = local_path(name)
        if path:
            try:
                with open(path, 'rb') as handle:
                    raw = handle.read()
            except OSError:
                raw = b''
            if raw and any(raw.startswith(magic) for magic in MAGIC):
                item['mime'] = _mime_for(path, raw)
                item['ext'] = _ext_for(item['mime'], path)
                item['data'] = base64.b64encode(raw).decode('ascii')
        if item['urls'] or item.get('data') or item['framing']:
            bundle[name] = item
    return bundle


def import_bundle(bundle):
    """Восстанавливает портреты из файла боя. Битые данные пропускает, не падает."""
    if not isinstance(bundle, dict):
        return
    idx = _load_index()
    for name, item in bundle.items():
        if not name or not isinstance(item, dict):
            continue
        entry = dict(idx.get(name) or {})
        urls = item.get('urls')
        if isinstance(urls, list):
            entry['urls'] = [u for u in urls if u]
        if 'index' in item:
            entry['index'] = item.get('index')
        framing = item.get('framing')
        if isinstance(framing, dict):
            entry['framing'] = dict(framing)
        raw = b''
        data = item.get('data')
        if data:
            try:
                raw = base64.b64decode(data, validate=False)
            except Exception:
                raw = b''
        if raw and any(raw.startswith(magic) for magic in MAGIC):
            ext = _ext_for(item.get('mime'), item.get('ext') or '')
            urls_now = entry.get('urls') or []
            index = entry.get('index')
            try:
                index = int(index) if index is not None else None
            except (TypeError, ValueError):
                index = None
            if urls_now and index is not None and 0 <= index < len(urls_now):
                path = _cache_path(urls_now[index])
                entry.pop('file', None)
            else:
                digest = hashlib.sha1(('embedded:' + str(name)).encode('utf-8')).hexdigest()
                path = os.path.join(CACHE_DIR, digest + '.' + ext)
                entry['file'] = path
            try:
                os.makedirs(CACHE_DIR, exist_ok=True)
                with open(path, 'wb') as handle:
                    handle.write(raw)
                if not (urls_now and index is not None and 0 <= index < len(urls_now)):
                    entry['file'] = path
            except OSError:
                pass
        idx[name] = entry
    _save_index(idx)