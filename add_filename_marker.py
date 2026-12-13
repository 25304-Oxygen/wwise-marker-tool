#!/usr/bin/env python3
"""
Wwise Audio Marker Tool
========================
Adds a filename marker at 0s to selected audio objects in Wwise.
Replaces all existing markers (including non-standard WAV-embedded ones).
Optionally creates subtitle JSON template files with actual audio duration.

Requires: Wwise 2023.1.x, waapi-client, Python 3.x
"""

import json
import os
import struct
import sys
import traceback


try:
    import waapi
except ImportError:
    # 延迟到 main() 再报错，便于不带 waapi 的单元测试直接 import 本模块。
    waapi = None

try:
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog
    HAS_TKINTER = True
except ImportError:
    HAS_TKINTER = False


# ===================================================================
# Marker naming / subtitle template constants
# ===================================================================

# Marker 来源：原始文件名 / 容器中的音频对象名（父级 Sound/Voice）
MARKER_SOURCE_FILENAME = 'filename'
MARKER_SOURCE_OBJECT = 'object_name'
MARKER_SOURCE_LABELS = {
    MARKER_SOURCE_OBJECT: '音频对象名（Sound/Voice）',
    MARKER_SOURCE_FILENAME: '原始文件名',
}
MARKER_SOURCE_KEYS = {label: key for key, label in MARKER_SOURCE_LABELS.items()}
DEFAULT_MARKER_SOURCE = MARKER_SOURCE_OBJECT

JSON_LANG_ZH = 'zh_cn'
JSON_LANG_EN = 'en'
JSON_LANG_LABELS = {
    '中文键名 (zh_cn)': JSON_LANG_ZH,
    '英文键名 (en)': JSON_LANG_EN,
}
DEFAULT_JSON_LANG = JSON_LANG_ZH

# 与 SubtitleEditor 的 SubtitlePathRules 对齐（文件名含 .json，最多 200 字符）
MAX_SUBTITLE_FILENAME = 200
_INVALID_FILENAME_CHARS = set('\\/:*?"<>|')
_RESERVED_NAMES = {
    'CON', 'PRN', 'AUX', 'NUL',
    'COM1', 'COM2', 'COM3', 'COM4', 'COM5', 'COM6', 'COM7', 'COM8', 'COM9',
    'LPT1', 'LPT2', 'LPT3', 'LPT4', 'LPT5', 'LPT6', 'LPT7', 'LPT8', 'LPT9',
}

# AudioFileSource 批量查询字段
_BASE_SOURCE_FIELDS = ["id", "name", "type", "originalFilePath", "@Markers", "path"]


# ===================================================================
# Config file (alongside this script)
# ===================================================================

def _resource_dir():
    """返回资源目录：冻结(exe)时为 exe 所在目录，脚本运行时为脚本所在目录。

    PyInstaller onefile 下 __file__ 指向临时解包目录（%TEMP%\_MEIxxx，退出即删），
    若直接用 __file__ 定位，配置 / 错误日志会写到临时目录，用户看不到。
    故统一经此函数解析。
    """
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _config_path():
    return os.path.join(_resource_dir(), 'marker_tool_config.json')


def load_config():
    """Load saved config. Returns dict (never None)."""
    try:
        if os.path.exists(_config_path()):
            with open(_config_path(), 'r', encoding='utf-8') as f:
                cfg = json.load(f)
                if isinstance(cfg, dict):
                    return cfg
    except Exception:
        pass
    return {}


def save_config(config):
    """Save config dict to disk. Silently ignores write errors."""
    try:
        with open(_config_path(), 'w', encoding='utf-8') as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
        return True
    except Exception:
        return False


# ===================================================================
# WAAPI core
# ===================================================================

def get_selected_ids(client):
    """Get currently selected objects in Wwise (id/name/type/path only)."""
    result = client.call("ak.wwise.ui.getSelectedObjects", {}, options={
        "return": ["id", "name", "type", "path"]
    })
    return result.get('objects', []) if result else []


def get_object_detail(client, object_id, properties):
    """
    Get object properties.
    object_id can be a single ID (str) or list of IDs.
    """
    ids = object_id if isinstance(object_id, list) else [object_id]
    result = client.call("ak.wwise.core.object.get", {
        "from": {"id": ids},
        "options": {"return": properties}
    })
    if result and result.get('return'):
        if isinstance(object_id, list):
            return result['return']
        return result['return'][0]
    return {} if not isinstance(object_id, list) else []


def get_objects_batch(client, ids, properties, transform=None):
    """一次查询多个对象的属性；ids 为空返回 []。

    WAAPI 的 object.get 支持 from.id 传多个 ID（transform 可用 select
    descendants 等），把原来"每个对象一次往返"的几百次调用合并成一次，
    避免大量串行请求压垮 Wwise 的 WAAPI 服务（批量部分失败的主因）。
    """
    if not ids:
        return []
    args = {
        "from": {"id": ids},
        "options": {"return": properties},
    }
    if transform:
        args["transform"] = transform
    result = client.call("ak.wwise.core.object.get", args)
    return result.get('return', []) if result else []


def get_marker_details_batch(client, marker_ids):
    """一次查询所有 Marker 对象的 @Label / @Time，返回 {marker_id: {...}}。

    @Markers 属性只给 [{id: ...}]，label/time 需按 id 回查——
    合并成一次 object.get 避免逐条往返。
    """
    rows = get_objects_batch(client, marker_ids, ["id", "@Label", "@Time"])
    return dict((m['id'], m) for m in rows if isinstance(m, dict) and 'id' in m)


def find_audio_sources_batch(client, container_ids):
    """一次查询所有已选容器下的全部 AudioFileSource 后代（带 path 用于归组）。

    额外请求 parent 以取得父级 Sound/Voice 名称；若当前 WAAPI 不支持该返回项，
    去掉 parent 重查一次，由 resolve_parent_objects 回退解析 path。
    """
    if not container_ids:
        return []

    transform = [
        {"select": ["descendants"]},
        {"where": ["type:isIn", ["AudioFileSource"]]}
    ]

    try:
        return get_objects_batch(
            client, container_ids,
            _BASE_SOURCE_FIELDS + ["parent"],
            transform=transform)
    except Exception as e:
        print("  [WARN] parent 访问器不可用，回退 path 解析: {}".format(e))
        return get_objects_batch(
            client, container_ids,
            _BASE_SOURCE_FIELDS,
            transform=transform)


def replace_all_markers_batch(client, items):
    """一次调用给多个 AudioFileSource 写 Marker（清掉旧 marker，写入新的一条）。

    items: [{'source_id': ..., 'label': ...}]
    listMode=replaceAll 为顶层参数——原子性清掉非标准 WAV 内嵌 marker
    （WAAPI 读不到的那些）。若批量整体失败，由 execute_changes 降级为
    逐对象重试并精确记录每个失败对象的真实 Wwise 错误。
    """
    client.call("ak.wwise.core.object.set", {
        "objects": [
            {
                "object": item['source_id'],
                "@MarkerInputMode": 2,
                "@Markers": [{
                    "type": "Marker",
                    "name": "",
                    "@Time": 0.0,
                    "@Label": item['label']
                }]
            }
            for item in items
        ],
        "listMode": "replaceAll"
    })


def get_project_path(client):
    """Get the directory containing the current Wwise .wproj file."""
    result = client.call("ak.wwise.core.getProjectInfo")
    if result:
        project = result.get('project', {})
        project_path = project.get('path', '')
        print("[DEBUG] getProjectInfo: name={}, path={}".format(
            project.get('name', '?'), project_path or '(empty)'))
        if project_path:
            return os.path.dirname(project_path)
    else:
        print("[DEBUG] getProjectInfo returned: {}".format(result))
    return None


def get_wav_duration(filepath):
    """
    Read WAV file header to get actual audio duration in seconds.
    This is independent of WAAPI and works with any valid WAV file.
    Returns float rounded to 2 decimal places, or None on failure.
    """
    try:
        with open(filepath, 'rb') as f:
            if f.read(4) != b'RIFF':
                return None
            f.read(4)  # total file size - 8
            if f.read(4) != b'WAVE':
                return None

            byte_rate = 0
            data_size = 0

            while True:
                chunk_id = f.read(4)
                if len(chunk_id) < 4:
                    break
                chunk_size = struct.unpack('<I', f.read(4))[0]

                if chunk_id == b'fmt ':
                    fmt_data = f.read(chunk_size)
                    if len(fmt_data) >= 12:
                        # bytes 8-11 of fmt chunk body = byte_rate
                        byte_rate = struct.unpack('<I', fmt_data[8:12])[0]
                elif chunk_id == b'data':
                    data_size = chunk_size
                    break
                else:
                    f.seek(chunk_size, 1)

            if byte_rate > 0 and data_size > 0:
                return round(data_size / byte_rate, 2)
    except Exception:
        pass
    return None


def _as_float(value):
    """把 WAAPI 的普通数值或类型化字典 {"value": ...} 统一成 float。"""
    if isinstance(value, dict):
        value = value.get('value')
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def get_audio_duration(client, source_id, filepath='', parent_duration=None):
    """
    Get audio duration. Tries WAV header first (most reliable),
    then the already-fetched parent duration, finally a WAAPI parent query.
    Returns float seconds, or 0.0 on failure.
    """
    # Method 1: Read WAV file header directly
    if filepath and os.path.exists(filepath):
        duration = get_wav_duration(filepath)
        if duration is not None and duration > 0:
            return duration

    # Method 2: parent duration already fetched in batch
    value = _as_float(parent_duration)
    if value is not None and value > 0:
        return round(value, 2)

    # Method 3: WAAPI query on parent Sound (fallback for non-WAV)
    try:
        result = client.call("ak.wwise.core.object.get", {
            "from": {"id": [source_id]},
            "transform": [{"select": ["parent"]}]
        }, options={"return": ["id", "type", "duration"]})
        if result and result.get('return'):
            parent = result['return'][0]
            value = _as_float(parent.get('duration'))
            if value is not None and value > 0:
                return round(value, 2)
    except Exception:
        pass
    return 0.0


def get_filename_without_ext(filepath):
    return os.path.splitext(os.path.basename(filepath))[0]


# ===================================================================
# Subtitle JSON template
# ===================================================================

# 内置模板：使用 1 条空对话，SubtitleEditor 可直接打开并继续编辑。
# 不再读取 template.json（旧文件已废弃）。


def normalize_marker_source(value):
    """把配置/界面值归一为 filename 或 object_name。"""
    return value if value in (MARKER_SOURCE_FILENAME, MARKER_SOURCE_OBJECT) else DEFAULT_MARKER_SOURCE


def normalize_json_lang(value):
    """把配置/界面值归一为 zh_cn 或 en。"""
    return JSON_LANG_EN if value == JSON_LANG_EN else JSON_LANG_ZH


def validate_marker_name(marker):
    """检查 Marker 是否能直接用作句子文件名；合法返回 None，否则返回中文原因。

    规则对齐 SubtitleEditor 的 SubtitlePathRules（游戏 VFS 只支持 ASCII）：
    ASCII 可见字符、无 Windows 非法字符、不以空格/点结尾、非保留名、含 .json 不超长。
    """
    if marker is None or not str(marker).strip():
        return 'Marker 不能为空'

    marker = str(marker)

    if len(marker) + len('.json') > MAX_SUBTITLE_FILENAME:
        return 'Marker 过长（文件名含 .json 最多 %d 个字符）' % MAX_SUBTITLE_FILENAME

    for ch in marker:
        if ord(ch) < 0x20 or ord(ch) > 0x7E:
            return 'Marker 只能使用 ASCII 可见字符（不能含中文、emoji 等）'

    bad = [ch for ch in _INVALID_FILENAME_CHARS if ch in marker]

    if bad:
        return 'Marker 不能包含字符：' + ' '.join(sorted(bad))

    if marker.endswith(' ') or marker.endswith('.'):
        return 'Marker 不能以空格或点结尾'

    base = marker.split('.', 1)[0]

    if base.upper() in _RESERVED_NAMES:
        return 'Marker 是 Windows 保留名称：' + base

    return None


def refresh_validation(change):
    """重新计算某条 change 的 Marker 合法状态。"""
    problem = validate_marker_name(change.get('marker', ''))
    change['marker_valid'] = problem is None
    change['marker_problem'] = problem or ''


def default_marker_for(change, source):
    """按来源返回该条的默认 Marker。"""
    if source == MARKER_SOURCE_OBJECT:
        return change.get('object_name') or change.get('original_name') or ''
    return change.get('original_name') or ''


def apply_marker_source(changes, source, reset_all=False):
    """切换来源：未手动编辑的行跟随默认值，已编辑的行保留；reset_all 全部重置。"""
    for change in changes:
        change['marker_default'] = default_marker_for(change, source)
        if reset_all:
            change['user_edited'] = False
        if reset_all or not change.get('user_edited'):
            change['marker'] = change['marker_default']
        refresh_validation(change)


def duplicate_groups(changes):
    """返回 {casefold(marker): [changes...]}，仅包含合法且出现多次的 Marker。

    用 casefold 是因为 Windows 文件名不区分大小写，大小写不同的同名文件也会冲突。
    """
    groups = {}
    for change in changes:
        if change.get('marker_valid') and change.get('marker'):
            groups.setdefault(change['marker'].casefold(), []).append(change)
    return {key: rows for key, rows in groups.items() if len(rows) > 1}


def build_subtitle_data(lang, duration):
    """构造只含 1 条空对话的句子数据；时长无效时回退 5.00。"""
    lang = normalize_json_lang(lang)

    try:
        value = float(duration or 0)
    except (TypeError, ValueError):
        value = 0.0

    if value <= 0:
        value = 5.0

    value = round(value, 2)

    if lang == JSON_LANG_EN:
        return {'lang': JSON_LANG_EN, 'duration': value, 'timeline': [{}]}

    return {'lang': JSON_LANG_ZH, '时长': value, '顺序': [{}]}


def create_subtitle_json(output_dir, marker, duration, lang=DEFAULT_JSON_LANG):
    """按最终 Marker 写句子 JSON；已存在则返回 None（不覆盖用户字幕）。

    返回写出的路径；文件已存在时返回 None；Marker 非法时抛 ValueError。
    """
    problem = validate_marker_name(marker)

    if problem:
        raise ValueError(problem)

    data = build_subtitle_data(lang, duration)
    os.makedirs(output_dir, exist_ok=True)
    filepath = os.path.join(output_dir, marker + '.json')

    if os.path.exists(filepath):
        return None

    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

    return filepath


# ===================================================================
# Data collection & execution
# ===================================================================

def resolve_parent_objects(client, source_rows):
    """批量解析每个 AudioFileSource 的父级 Sound/Voice 名称。

    返回 {source_id: {'name', 'type', 'duration'}}。优先使用源查询返回的
    parent 引用；只有 name 缺失时才按 parent id 做一次批量回查；最后回退
    到 path（去掉最后一段后的最后一段）。绝不逐源调用 WAAPI。
    """
    result = {}
    need_ids = set()
    source_parent_ids = {}

    for row in source_rows:
        if not isinstance(row, dict) or 'id' not in row:
            continue

        parent = row.get('parent')
        info = result.setdefault(row['id'], {'name': '', 'type': '', 'duration': None})

        if isinstance(parent, dict):
            info['name'] = parent.get('name', '') or ''
            info['type'] = parent.get('type', '') or ''
            info['duration'] = _as_float(parent.get('duration'))
            parent_id = parent.get('id')

            if parent_id and (not info['name'] or info['duration'] is None):
                need_ids.add(parent_id)
                source_parent_ids.setdefault(parent_id, []).append(row['id'])
        elif isinstance(parent, str) and parent:
            need_ids.add(parent)
            source_parent_ids.setdefault(parent, []).append(row['id'])

    if need_ids:
        try:
            parents = get_objects_batch(
                client, sorted(need_ids),
                ["id", "name", "type", "duration"])
            parent_map = {
                item['id']: item for item in parents
                if isinstance(item, dict) and item.get('id')
            }

            for parent_id, source_ids in source_parent_ids.items():
                parent = parent_map.get(parent_id, {})
                for source_id in source_ids:
                    info = result.setdefault(
                        source_id, {'name': '', 'type': '', 'duration': None})
                    if not info['name']:
                        info['name'] = parent.get('name', '') or ''
                    if not info['type']:
                        info['type'] = parent.get('type', '') or ''
                    if info['duration'] is None:
                        info['duration'] = _as_float(parent.get('duration'))
        except Exception as e:
            print("  [WARN] 批量查询父对象失败: {}".format(e))

    # 回退：从 source path 的父路径取最后一段名称
    for row in source_rows:
        if not isinstance(row, dict) or 'id' not in row:
            continue

        info = result.setdefault(row['id'], {'name': '', 'type': '', 'duration': None})
        path = row.get('path', '')

        if not info['name'] and path and '\\' in path:
            parent_path = path.rsplit('\\', 1)[0]
            info['name'] = parent_path.rsplit('\\', 1)[-1] if parent_path else ''

    return result


def collect_changes(client):
    """扫描选中对象，批量查询所有 AudioFileSource 并收集 marker/时长/文件名。

    与旧版逐对象轮询不同，这里把"查选中 → 查后代 → 查 marker 明细"合并成
    几次批量 object.get——几百个对象也只需几次往返，避免大量串行 WAAPI
    请求压垮 Wwise（批量部分失败的主因）。任何一步查询失败降级为跳过该批，
    不阻断整体流程。
    """
    changes = []
    skipped = []

    selected = get_selected_ids(client)
    if not selected:
        return changes, skipped

    direct_afs = [o for o in selected if o.get('type') == 'AudioFileSource']
    containers = [o for o in selected if o.get('type') != 'AudioFileSource']

    # 已选容器的 path → (显示名, 类型)，用于把后代 source 归组到所属容器
    container_path_map = {}
    for o in containers:
        if o.get('path'):
            container_path_map[o['path']] = (o.get('name', ''), o.get('type', ''))

    # ── 收集所有 source（带归属信息）──
    sources = []  # [{'obj_name', 'obj_type', 'source': {...}}]

    # 1) 直接选中的 AudioFileSource：自身即 source（一次查询）
    if direct_afs:
        try:
            try:
                rows = get_objects_batch(
                    client, [o['id'] for o in direct_afs],
                    _BASE_SOURCE_FIELDS + ["parent"])
            except Exception as e:
                print("  [WARN] parent 访问器不可用，回退 path 解析: {}".format(e))
                rows = get_objects_batch(
                    client, [o['id'] for o in direct_afs],
                    _BASE_SOURCE_FIELDS)
            afs_by_id = dict((o['id'], o) for o in direct_afs)
            for row in rows:
                if isinstance(row, dict) and 'id' in row:
                    parent = afs_by_id.get(row['id'], {})
                    sources.append({
                        'obj_name': parent.get('name', row.get('name', '')),
                        'obj_type': 'AudioFileSource',
                        'source': row,
                    })
        except Exception as e:
            print("  [WARN] 查询直接选中的音频源失败: {}".format(e))

    # 2) 容器选中：一次查询所有后代 AudioFileSource
    if containers:
        try:
            desc_rows = find_audio_sources_batch(client, [o['id'] for o in containers])
            container_paths = sorted(container_path_map.keys(), key=len, reverse=True)
            for row in desc_rows:
                if not isinstance(row, dict) or 'id' not in row:
                    continue
                src_path = row.get('path', '')
                owner_path = next((cp for cp in container_paths
                                   if src_path.startswith(cp)), '')
                obj_name, obj_type = container_path_map.get(owner_path, ('', ''))
                sources.append({
                    'obj_name': obj_name or row.get('name', ''),
                    'obj_type': obj_type or row.get('type', ''),
                    'source': row,
                })
        except Exception as e:
            print("  [WARN] 查询容器后代音频源失败: {}".format(e))

    if not sources:
        skipped.append({'name': '选中对象', 'reason': '未找到 AudioFileSource'})
        return changes, skipped

    # 3) 批量解析父级 Sound/Voice 名称（最多一次额外查询）
    parent_map = resolve_parent_objects(client, [s['source'] for s in sources])

    # 4) 一次查完所有旧 Marker 明细
    all_marker_ids = []
    for s in sources:
        for m in (s['source'].get('@Markers', []) or []):
            if isinstance(m, dict) and 'id' in m:
                all_marker_ids.append(m['id'])
    try:
        marker_map = get_marker_details_batch(client, all_marker_ids)
    except Exception as e:
        print("  [WARN] 查询旧 Marker 明细失败: {}".format(e))
        marker_map = {}

    # 5) 逐个整理（时长优先本地读 WAV 头，失败用父对象/WAAPI 兜底）
    for s in sources:
        source = s['source']
        filepath = source.get('originalFilePath', '') or ''
        parent_info = parent_map.get(source.get('id'), {})
        original_name = get_filename_without_ext(filepath) if filepath else ''
        object_name = (parent_info.get('name')
                       or source.get('name', '')
                       or original_name)

        old_markers = []
        for m in (source.get('@Markers', []) or []):
            if isinstance(m, dict) and 'id' in m and m['id'] in marker_map:
                old_markers.append(marker_map[m['id']])

        duration = get_audio_duration(
            client, source['id'], filepath, parent_info.get('duration'))

        change = {
            'obj_name': s['obj_name'],
            'obj_type': s['obj_type'],
            'source_name': source.get('name', ''),
            'original_name': original_name,
            'object_name': object_name,
            'object_type': parent_info.get('type', ''),
            'filename': original_name,  # 兼容旧逻辑/展示
            'source_id': source['id'],
            'old_markers': old_markers,
            'duration': duration,
            'marker_default': object_name,
            'marker': object_name,
            'user_edited': False,
            'marker_valid': True,
            'marker_problem': '',
        }
        refresh_validation(change)
        changes.append(change)

    return changes, skipped


def _write_markers_one(client, source_id, label):
    """给单个 AudioFileSource 写 Marker——批量整体失败时降级为逐对象写。"""
    replace_all_markers_batch(client, [{'source_id': source_id, 'label': label}])


def _marker_labels_of(verify_map, updated_map, source_id):
    """返回某 source 写入后 @Markers 中可见的 label 列表（用于校验）。"""
    labels = []
    for m in (verify_map.get(source_id, []) or []):
        if isinstance(m, dict) and 'id' in m and m['id'] in updated_map:
            labels.append(updated_map[m['id']].get('@Label', ''))
    return labels


def execute_changes(client, changes, create_json=False, output_dir='',
                    json_lang=DEFAULT_JSON_LANG):
    """批量执行 marker 替换并可选生成字幕 JSON，返回结果字典。

    非法 Marker（不能作为 ASCII 文件名）的行完全不处理：不写 Marker、不建 JSON。
    合法行按 chunk 批量提交，整批失败时降级为逐对象重试；写入后批量回读校验，
    label 不符的对象单独重写一次，确保 replaceAll 语义。
    同名 Marker（大小写不敏感）只生成一份 JSON，时长取第一条；已存在的 JSON 不覆盖。
    """
    result = {
        'markers_written': 0,
        'write_failures': [],
        'invalid': [],
        'json_created': 0,
        'json_skipped_existing': [],
        'json_duplicates': [],
        'json_failures': [],
    }

    valid = []
    for change in changes:
        refresh_validation(change)
        if change.get('marker_valid'):
            valid.append(change)
        else:
            result['invalid'].append({
                'source_name': change.get('source_name', ''),
                'marker': change.get('marker', ''),
                'reason': change.get('marker_problem', ''),
            })
            print('  [SKIP] {} -> "{}": {}'.format(
                change.get('source_name', ''),
                change.get('marker', ''),
                change.get('marker_problem', '')))

    BATCH = 50
    chunk_results = []  # ('ok', change) | ('fail', change, err_str)

    # ── 1. 批量写 marker（整批失败 → 逐对象重试）──
    for i in range(0, len(valid), BATCH):
        chunk = valid[i:i + BATCH]
        try:
            replace_all_markers_batch(client,
                [{'source_id': c['source_id'], 'label': c['marker']} for c in chunk])
            chunk_results.extend(('ok', c) for c in chunk)
        except Exception as e:
            print("  [WARN] 批量写入失败（{} 个），降级为逐对象重试: {}".format(len(chunk), e))
            for c in chunk:
                try:
                    _write_markers_one(client, c['source_id'], c['marker'])
                    chunk_results.append(('ok', c))
                except Exception as e2:
                    chunk_results.append(('fail', c, str(e2)))

    # ── 2. 批量回读校验：一次查所有写入对象的 @Markers + marker 明细 ──
    written = [c for status, c, *_ in chunk_results if status == 'ok']
    verify_map = {}
    if written:
        try:
            rows = get_objects_batch(client, [c['source_id'] for c in written],
                                     ["id", "@Markers"])
            verify_map = dict((r['id'], r.get('@Markers', []) or [])
                              for r in rows if isinstance(r, dict) and 'id' in r)
        except Exception as e:
            print("  [WARN] 批量校验查询失败: {}".format(e))

    all_updated_ids = []
    for c in written:
        for m in (verify_map.get(c['source_id'], []) or []):
            if isinstance(m, dict) and 'id' in m:
                all_updated_ids.append(m['id'])
    updated_map = {}
    if all_updated_ids:
        try:
            updated_map = get_marker_details_batch(client, all_updated_ids)
        except Exception as e:
            print("  [WARN] 校验 marker 明细查询失败: {}".format(e))

    # ── 3. 逐项确认 ──
    for status, c, *err in chunk_results:
        change = c
        expected = change['marker']

        if status == 'ok':
            labels = _marker_labels_of(verify_map, updated_map, change['source_id'])
            if len(labels) == 1 and labels[0] == expected:
                print("  [OK] {} -> marker '{}' @ 0.0s".format(change['source_name'], expected))
                result['markers_written'] += 1
            else:
                # 写入未达预期（append 累积/未生效）→ 单独重写一次确保 replaceAll
                try:
                    _write_markers_one(client, change['source_id'], expected)
                    print("  [OK] {} -> marker '{}' @ 0.0s (单独重写)".format(
                        change['source_name'], expected))
                    result['markers_written'] += 1
                except Exception as e2:
                    print("  [FAIL] {} -> {}".format(change['source_name'], e2))
                    result['write_failures'].append({
                        'source_name': change['source_name'], 'error': str(e2)})
        else:
            print("  [FAIL] {} -> {}".format(change['source_name'], err[0]))
            result['write_failures'].append({
                'source_name': change['source_name'], 'error': err[0]})

    # ── 4. 字幕 JSON：按唯一 Marker 去重，已存在不覆盖 ──
    if create_json and output_dir:
        seen = {}
        for change in valid:
            key = change['marker'].casefold()

            if key in seen:
                first = seen[key]
                result['json_duplicates'].append({
                    'marker': change['marker'],
                    'first_source': first['source_name'],
                    'duplicate_source': change['source_name'],
                })
                print('  [INFO] 重复 Marker "{}"：复用 JSON（时长取 {}）'.format(
                    change['marker'], first['source_name']))
                continue

            seen[key] = change

            try:
                json_path = create_subtitle_json(
                    output_dir, change['marker'], change.get('duration', 0), json_lang)

                if json_path is None:
                    result['json_skipped_existing'].append({
                        'marker': change['marker'],
                        'source_name': change['source_name'],
                    })
                    print('  [SKIP] 字幕 JSON 已存在: {}'.format(
                        os.path.join(output_dir, change['marker'] + '.json')))
                else:
                    result['json_created'] += 1
                    print("        subtitle: {} (duration: {:.2f}s)".format(
                        json_path, change.get('duration', 0)))
            except Exception as e:
                print("        ERROR creating subtitle: {}".format(e))
                result['json_failures'].append({
                    'marker': change['marker'], 'error': str(e)})

    return result


# ===================================================================
# tkinter GUI (Chinese)
# ===================================================================

def _safe_destroy(root):
    """Safely destroy tkinter window, ignoring already-destroyed errors."""
    try:
        root.destroy()
    except tk.TclError:
        pass


def show_tkinter_dialog(changes, skipped, project_path):
    """
    显示确认对话框（中文界面）。
    包含音频列表、可编辑 Marker、来源/语言选择、字幕 JSON 选项、输出目录。
    返回结果字典：confirmed/create_json/output_dir/marker_source/json_lang。
    """
    config = load_config()
    source = normalize_marker_source(config.get('marker_source', DEFAULT_MARKER_SOURCE))
    json_lang = normalize_json_lang(config.get('json_lang', DEFAULT_JSON_LANG))
    project_dirs = config.get('project_subtitle_dirs', {})
    last_dir = config.get('last_output_dir', '')
    create_json_default = config.get('create_json_default', False)

    if project_path:
        project_path = os.path.normpath(project_path)

    if project_path:
        saved_dir = project_dirs.get(project_path, '')
    else:
        saved_dir = last_dir

    desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    default_dir = os.path.join(desktop, 'subtitles')
    initial_dir = saved_dir if saved_dir else default_dir

    # 数据侧先按配置来源初始化，界面随后再同步显示
    apply_marker_source(changes, source, reset_all=True)

    root = tk.Tk()
    root.title("音频 Marker 工具")
    root.resizable(True, True)
    root.minsize(760, 560)
    root.configure(bg='#f5f5f5')
    result = {
        'confirmed': False,
        'create_json': False,
        'output_dir': initial_dir,
        'marker_source': source,
        'json_lang': json_lang,
    }

    # ========== 标题栏 ==========
    header = tk.Frame(root, bg='#37474F', padx=16, pady=12)
    header.pack(fill=tk.X)
    tk.Label(header, text="音频 Marker 工具",
             font=('Microsoft YaHei UI', 14, 'bold'),
             fg='white', bg='#37474F').pack()

    # ========== 来源 / 语言控制区 ==========
    control = tk.Frame(root, bg='#f5f5f5', padx=20, pady=10)
    control.pack(fill=tk.X)

    tk.Label(control, text="Marker 内容来源:",
             font=('Microsoft YaHei UI', 9), fg='#333', bg='#f5f5f5').pack(side=tk.LEFT)
    source_var = tk.StringVar(value=MARKER_SOURCE_LABELS[source])
    source_box = ttk.Combobox(control, textvariable=source_var, state='readonly',
                              width=24, values=list(MARKER_SOURCE_LABELS.values()))
    source_box.pack(side=tk.LEFT, padx=(6, 16))

    tk.Label(control, text="JSON 键名语言:",
             font=('Microsoft YaHei UI', 9), fg='#333', bg='#f5f5f5').pack(side=tk.LEFT)
    lang_var = tk.StringVar(value=next(
        (label for label, code in JSON_LANG_LABELS.items() if code == json_lang),
        '中文键名 (zh_cn)'))
    lang_box = ttk.Combobox(control, textvariable=lang_var, state='readonly',
                            width=18, values=list(JSON_LANG_LABELS.keys()))
    lang_box.pack(side=tk.LEFT, padx=(6, 0))

    summary_var = tk.StringVar()
    summary = tk.Label(root, textvariable=summary_var,
                       font=('Microsoft YaHei UI', 9), fg='#555', bg='#f5f5f5',
                       anchor=tk.W, justify=tk.LEFT, padx=20)
    summary.pack(fill=tk.X)

    rows = []

    def current_source():
        return MARKER_SOURCE_KEYS.get(source_var.get(), DEFAULT_MARKER_SOURCE)

    def current_lang():
        return JSON_LANG_LABELS.get(lang_var.get(), DEFAULT_JSON_LANG)

    def update_row(row):
        change = row['change']

        if change['marker_valid']:
            row['entry'].configure(bg='white', fg='#333')
            row['problem'].configure(text='')
        else:
            row['entry'].configure(bg='#FFEBEE', fg='#B71C1C')
            row['problem'].configure(text='⚠ ' + change['marker_problem'])

        row['status'].configure(text='已手动编辑' if change['user_edited'] else '')

    def set_marker(row, value, user_edited=None):
        change = row['change']
        row['suppress'] = True
        row['var'].set(value)
        row['suppress'] = False
        change['marker'] = value
        if user_edited is not None:
            change['user_edited'] = user_edited
        refresh_validation(change)
        update_row(row)

    def refresh_duplicates():
        groups = duplicate_groups(changes)
        member_count = {}
        for group in groups.values():
            for change in group:
                member_count[id(change)] = len(group)

        for row in rows:
            count = member_count.get(id(row['change']), 0)
            if count > 1:
                row['duplicate'].configure(
                    text='同名 Marker：共 %d 条共用一份 JSON' % count)
            else:
                row['duplicate'].configure(text='')

        return groups

    def refresh_summary():
        valid = sum(1 for change in changes if change.get('marker_valid'))
        invalid = len(changes) - valid
        groups = duplicate_groups(changes)
        old_count = sum(len(change.get('old_markers', [])) for change in changes)
        summary_var.set(
            '共 %d 个音频；有效 %d；非法 %d；重复 %d 组；将替换 %d 个旧 Marker'
            % (len(changes), valid, invalid, len(groups), old_count))

    def on_var_changed(row, *_args):
        if row['suppress']:
            return

        change = row['change']
        change['user_edited'] = True
        change['marker'] = row['var'].get()
        refresh_validation(change)
        update_row(row)
        refresh_duplicates()
        refresh_summary()

    def reset_row(row):
        change = row['change']
        change['user_edited'] = False
        change['marker_default'] = default_marker_for(change, current_source())
        set_marker(row, change['marker_default'], user_edited=False)
        refresh_duplicates()
        refresh_summary()

    def on_source_change(_event=None):
        source_key = current_source()
        for row in rows:
            change = row['change']
            change['marker_default'] = default_marker_for(change, source_key)
            if not change['user_edited']:
                set_marker(row, change['marker_default'])
            else:
                refresh_validation(change)
                update_row(row)
        refresh_duplicates()
        refresh_summary()

    def on_reset_all():
        source_key = current_source()
        for row in rows:
            change = row['change']
            change['user_edited'] = False
            change['marker_default'] = default_marker_for(change, source_key)
            set_marker(row, change['marker_default'], user_edited=False)
        refresh_duplicates()
        refresh_summary()

    source_box.bind('<<ComboboxSelected>>', on_source_change)

    reset_all_btn = tk.Button(control, text="全部还原为默认",
                              font=('Microsoft YaHei UI', 9),
                              bg='#e0e0e0', fg='#333',
                              activebackground='#bdbdbd',
                              relief=tk.FLAT, padx=10, pady=2,
                              cursor='hand2', command=on_reset_all)
    reset_all_btn.pack(side=tk.RIGHT)

    # ========== 可滚动列表 ==========
    if changes:
        list_container = tk.Frame(root, bg='#f5f5f5')
        list_container.pack(fill=tk.BOTH, expand=True, padx=20, pady=(0, 5))

        canvas = tk.Canvas(list_container, bg='white', highlightthickness=0,
                           bd=1, relief=tk.SOLID)
        scrollbar = ttk.Scrollbar(list_container, orient=tk.VERTICAL,
                                  command=canvas.yview)
        scrollable_frame = tk.Frame(canvas, bg='white')

        scrollable_frame.bind("<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=scrollable_frame, anchor=tk.NW)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        def _on_mousewheel(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        canvas.bind_all("<MouseWheel>", _on_mousewheel)
        root.bind("<Destroy>", lambda e: canvas.unbind_all("<MouseWheel>"))

        for i, change in enumerate(changes):
            item_frame = tk.Frame(scrollable_frame, bg='white', padx=14, pady=8)
            item_frame.pack(fill=tk.X)
            if i > 0:
                tk.Frame(item_frame, bg='#e0e0e0', height=1).pack(
                    fill=tk.X, pady=(0, 6))

            # 音频名称
            tk.Label(item_frame, text=change.get('obj_name') or '(未命名)',
                     font=('Microsoft YaHei UI', 10, 'bold'),
                     fg='#1565C0', bg='white', anchor=tk.W).pack(fill=tk.X)

            # 源文件 + 类型 + Wwise 对象名
            tk.Label(item_frame,
                     text="源文件: {} | 类型: {} | Wwise 对象: {}".format(
                         change.get('source_name', ''),
                         change.get('obj_type', ''),
                         change.get('object_type', '') or '?'),
                     font=('Microsoft YaHei UI', 9),
                     fg='#666', bg='white', anchor=tk.W,
                     wraplength=760, justify=tk.LEFT).pack(fill=tk.X)

            tk.Label(item_frame,
                     text="原始文件名: {} | 音频对象名: {} | 时长: {:.2f}s".format(
                         change.get('original_name', '') or '(无)',
                         change.get('object_name', '') or '(无)',
                         change.get('duration', 0)),
                     font=('Microsoft YaHei UI', 9),
                     fg='#666', bg='white', anchor=tk.W,
                     wraplength=760, justify=tk.LEFT).pack(fill=tk.X)

            # Marker 编辑行
            marker_row = tk.Frame(item_frame, bg='white')
            marker_row.pack(fill=tk.X, pady=(4, 0))

            tk.Label(marker_row, text="Marker:",
                     font=('Microsoft YaHei UI', 9), fg='#333', bg='white').pack(side=tk.LEFT)

            var = tk.StringVar(value=change.get('marker', ''))
            entry = tk.Entry(marker_row, textvariable=var,
                             font=('Consolas', 9), fg='#333', bg='white',
                             relief=tk.SOLID, bd=1)
            entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 6))

            status_label = tk.Label(marker_row, text='',
                                    font=('Microsoft YaHei UI', 8), fg='#1565C0', bg='white')
            status_label.pack(side=tk.LEFT, padx=(0, 6))

            row = {
                'change': change,
                'var': var,
                'entry': entry,
                'status': status_label,
                'problem': tk.Label(item_frame, text='',
                                    font=('Microsoft YaHei UI', 8),
                                    fg='#C62828', bg='white', anchor=tk.W),
                'duplicate': tk.Label(item_frame, text='',
                                      font=('Microsoft YaHei UI', 8),
                                      fg='#E65100', bg='white', anchor=tk.W),
                'suppress': False,
            }
            rows.append(row)

            row['problem'].pack(fill=tk.X)
            row['duplicate'].pack(fill=tk.X)

            reset_btn = tk.Button(marker_row, text="还原",
                                  font=('Microsoft YaHei UI', 8),
                                  bg='#e0e0e0', fg='#333',
                                  activebackground='#bdbdbd',
                                  relief=tk.FLAT, padx=8, pady=0,
                                  cursor='hand2',
                                  command=lambda r=row: reset_row(r))
            reset_btn.pack(side=tk.RIGHT)

            # 旧 Marker
            if change['old_markers']:
                old_labels = ', '.join(
                    '"{}"(@{}s)'.format(
                        m.get('@Label', '?'), m.get('@Time', '?'))
                    for m in change['old_markers']
                )
                tk.Label(item_frame,
                         text="将替换: {}".format(old_labels),
                         font=('Microsoft YaHei UI', 9),
                         fg='#C62828', bg='white', anchor=tk.W,
                         wraplength=760, justify=tk.LEFT).pack(fill=tk.X)
            else:
                tk.Label(item_frame,
                         text="旧 Marker: (无 WAAPI 可见项)",
                         font=('Microsoft YaHei UI', 9),
                         fg='#999', bg='white', anchor=tk.W).pack(fill=tk.X)

            var.trace_add('write', lambda *_args, r=row: on_var_changed(r))
            update_row(row)

    # ========== 跳过项 ==========
    if skipped:
        skip_frame = tk.Frame(root, bg='#f5f5f5', padx=20, pady=5)
        skip_frame.pack(fill=tk.X)
        tk.Label(skip_frame,
                 text="跳过 {} 个对象:".format(len(skipped)),
                 font=('Microsoft YaHei UI', 9),
                 fg='#E65100', bg='#f5f5f5', anchor=tk.W).pack(fill=tk.X)
        for s in skipped:
            tk.Label(skip_frame,
                     text="    - {}: {}".format(s['name'], s['reason']),
                     font=('Microsoft YaHei UI', 8),
                     fg='#999', bg='#f5f5f5', anchor=tk.W).pack(fill=tk.X)

    # 无音频时
    if not changes:
        tk.Label(root,
                 text="未找到音频源。\n\n请在 Wwise 中选择 Sound SFX / Sound Voice 等对象后重试。",
                 font=('Microsoft YaHei UI', 11),
                 fg='#999', bg='#f5f5f5', pady=40).pack()

    # ========== 字幕 JSON 选项 ==========
    subtitle_frame = tk.Frame(root, bg='#f5f5f5', padx=20, pady=10)
    subtitle_frame.pack(fill=tk.X)

    json_var = tk.BooleanVar(value=create_json_default)
    dir_var = tk.StringVar(value=initial_dir)

    cb = tk.Checkbutton(subtitle_frame,
                        text="同时创建空的字幕 JSON 文件（语言见上方）",
                        variable=json_var,
                        font=('Microsoft YaHei UI', 10),
                        fg='#333', bg='#f5f5f5',
                        activebackground='#f5f5f5',
                        selectcolor='#f5f5f5')
    cb.pack(anchor=tk.W)

    # 目录选择行
    dir_row = tk.Frame(subtitle_frame, bg='#f5f5f5')
    dir_row.pack(fill=tk.X, pady=(6, 0))

    tk.Label(dir_row, text="输出目录:",
             font=('Microsoft YaHei UI', 9),
             fg='#666', bg='#f5f5f5').pack(side=tk.LEFT)

    dir_entry = tk.Entry(dir_row, textvariable=dir_var,
                         font=('Consolas', 9),
                         fg='#333', bg='white',
                         relief=tk.SOLID, bd=1)
    dir_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 6))

    def on_browse():
        path = filedialog.askdirectory(title="选择字幕输出目录")
        if path:
            dir_var.set(path)

    tk.Button(dir_row, text="浏览...",
              font=('Microsoft YaHei UI', 9),
              bg='#e0e0e0', fg='#333',
              activebackground='#bdbdbd',
              relief=tk.FLAT, padx=12, pady=2,
              cursor='hand2', command=on_browse
              ).pack(side=tk.RIGHT)

    # ========== 按钮 ==========
    btn_frame = tk.Frame(root, bg='#f5f5f5', padx=20, pady=14)
    btn_frame.pack(fill=tk.X)

    def on_confirm():
        for row in rows:
            row['change']['marker'] = row['var'].get()
            refresh_validation(row['change'])

        valid = [c for c in changes if c.get('marker_valid')]

        if not valid:
            messagebox.showwarning('无法执行', '没有合法的 Marker，请修改后再试。')
            return

        if json_var.get() and not dir_var.get().strip():
            messagebox.showwarning('缺少输出目录', '请选择字幕 JSON 的输出目录。')
            return

        invalid = [c for c in changes if not c.get('marker_valid')]
        groups = duplicate_groups(changes)

        if invalid or groups:
            parts = []
            if invalid:
                parts.append('%d 行 Marker 非法，将跳过（不写 Marker、不生成 JSON）。' % len(invalid))
            if groups:
                parts.append('%d 组同名 Marker 将各只生成一份 JSON。' % len(groups))
            if not messagebox.askyesno('确认执行', '\n'.join(parts) + '\n\n是否继续？'):
                return

        result.update({
            'confirmed': True,
            'create_json': json_var.get(),
            'output_dir': dir_var.get(),
            'marker_source': current_source(),
            'json_lang': current_lang(),
        })
        root.quit()

    if changes:
        tk.Button(btn_frame, text="确认执行",
                  font=('Microsoft YaHei UI', 11, 'bold'),
                  bg='#43A047', fg='white',
                  activebackground='#388E3C', activeforeground='white',
                  relief=tk.FLAT, padx=24, pady=6,
                  cursor='hand2', command=on_confirm
                  ).pack(side=tk.RIGHT, padx=(8, 0))

    tk.Button(btn_frame, text="取消",
              font=('Microsoft YaHei UI', 11),
              bg='#e0e0e0', fg='#333',
              activebackground='#bdbdbd',
              relief=tk.FLAT, padx=24, pady=6,
              cursor='hand2', command=root.quit
              ).pack(side=tk.RIGHT)

    refresh_duplicates()
    refresh_summary()

    # ========== Center window ==========
    root.update_idletasks()
    w = root.winfo_width()
    h = root.winfo_height()
    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    root.geometry("+{}+{}".format((sw - w) // 2, (sh - h) // 2))
    root.mainloop()
    _safe_destroy(root)
    return result


# ===================================================================
# Console fallback
# ===================================================================

def _ask(prompt):
    """input() 的容错包装：Wwise 重定向输出时可能没有 stdin。"""
    try:
        return input(prompt)
    except EOFError:
        return ''


def show_console_output(changes, skipped, project_path):
    """Console-mode preview, optional per-row edit and confirmation.

    Returns a result dict like the tkinter dialog.
    """
    config = load_config()
    source = normalize_marker_source(config.get('marker_source', DEFAULT_MARKER_SOURCE))
    json_lang = normalize_json_lang(config.get('json_lang', DEFAULT_JSON_LANG))
    project_dirs = config.get('project_subtitle_dirs', {})
    last_dir = config.get('last_output_dir', '')

    if project_path:
        saved_dir = project_dirs.get(project_path, '')
    else:
        saved_dir = last_dir

    desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    default_dir = os.path.join(desktop, 'subtitles')

    output_dir = saved_dir if saved_dir else default_dir
    create_json_default = config.get('create_json_default', False)

    result = {
        'confirmed': False,
        'create_json': False,
        'output_dir': output_dir,
        'marker_source': source,
        'json_lang': json_lang,
    }

    print()
    print("=" * 60)
    print("  Audio Marker Tool - Preview")
    print("=" * 60)

    if not changes:
        print("\n  No audio sources found.")
        if skipped:
            print("\n  Skipped ({}):".format(len(skipped)))
            for s in skipped:
                print("    - {}: {}".format(s['name'], s['reason']))
        return result

    apply_marker_source(changes, source, reset_all=True)

    # 可选：逐条编辑 Marker
    edit = _ask("  Edit markers individually? (y/N): ").strip().lower()

    if edit == 'y':
        for change in changes:
            new_value = _ask('  [{}] marker [{}]: '.format(
                change.get('source_name', ''), change.get('marker', '')))
            if new_value.strip():
                change['marker'] = new_value.strip()
                change['user_edited'] = True
            refresh_validation(change)

    print()
    print("  Marker source: {}".format(MARKER_SOURCE_LABELS.get(source, source)))
    print("  {} audio object(s):\n".format(len(changes)))

    for change in changes:
        print("  {} ({})".format(change.get('obj_name', ''), change.get('obj_type', '')))
        print("    Source: {}".format(change.get('source_name', '')))
        print("    Original name: {} | Wwise object: {}".format(
            change.get('original_name') or '(none)',
            change.get('object_name') or '(none)'))
        print("    Duration: {:.2f}s".format(change.get('duration', 0)))
        print('    New marker: "{}" @ 0.0s'.format(change.get('marker', '')))
        if not change.get('marker_valid'):
            print("    [INVALID] {} (will be skipped)".format(
                change.get('marker_problem', '')))
        if change['old_markers']:
            for m in change['old_markers']:
                print('    Will replace: "{}" @ {}s'.format(
                    m.get('@Label', '?'), m.get('@Time', '?')))
        else:
            print("    Old markers: (none)")
        print()

    invalid = [c for c in changes if not c.get('marker_valid')]

    if invalid:
        print("  Invalid markers ({}), these rows will be skipped:".format(len(invalid)))
        for change in invalid:
            print("    - {}: {} ({})".format(
                change.get('source_name', ''),
                change.get('marker', ''),
                change.get('marker_problem', '')))
        print()

    if skipped:
        print("  Skipped ({}):".format(len(skipped)))
        for s in skipped:
            print("    - {}: {}".format(s['name'], s['reason']))
        print()

    while True:
        choice = _ask("  Confirm? (y/n): ").strip().lower()
        if choice == 'y':
            break
        if choice == 'n':
            return result

    print()

    # Subtitle JSON
    create_json = False

    if create_json_default:
        while True:
            choice = _ask("  Create subtitle JSON files? [Y/n]: ").strip().lower()
            if choice in ('y', ''):
                create_json = True
                break
            if choice == 'n':
                break
    else:
        while True:
            choice = _ask("  Create subtitle JSON files? [y/N]: ").strip().lower()
            if choice == 'y':
                create_json = True
                break
            if choice in ('n', ''):
                break

    if create_json:
        print("  Output directory [{}]: ".format(output_dir), end='')
        custom = _ask('').strip()

        if custom:
            output_dir = custom

        choice = _ask("  JSON key language [zh_cn/en] (default {}): ".format(
            json_lang)).strip().lower()

        if choice in (JSON_LANG_ZH, JSON_LANG_EN):
            json_lang = choice

    result.update({
        'confirmed': True,
        'create_json': create_json,
        'output_dir': output_dir,
        'marker_source': source,
        'json_lang': json_lang,
    })
    return result


# ===================================================================
# Main
# ===================================================================

def _error_log_path():
    return os.path.join(_resource_dir(), 'error_log.txt')


def main():
    if waapi is None:
        msg = ("未找到 waapi-client。\n\n"
               "请在有 Python 的环境中执行：\n"
               "  pip install waapi-client\n\n"
               "或使用打包好的 marker_tool.exe（自带 Python）。")
        if HAS_TKINTER:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("缺少依赖", msg)
            _safe_destroy(root)
        else:
            print(msg)
        return 1

    try:
        # allow_exception=True：WAAPI 调用失败抛 WaapiRequestFailed，
        # 避免旧版默认(False)把错误吞成 None 导致部分写入失败被静默跳过
        client = waapi.WaapiClient(allow_exception=True)
    except Exception as e:
        msg = ("无法连接 Wwise。\n\n"
               "请确认：\n"
               "1. Wwise 已启动并打开了项目\n"
               "2. WAAPI 已启用（Project Settings > WAAPI）\n\n"
               "错误: {}".format(e))
        if HAS_TKINTER:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("连接失败", msg)
            _safe_destroy(root)
        else:
            print(msg)
        return 1

    try:
        project_path = get_project_path(client)

        if project_path:
            project_path = os.path.normpath(project_path)
        else:
            print("[INFO] Cannot detect project path (project may be unsaved).")

        # Scan selected objects
        changes, skipped = collect_changes(client)

        if HAS_TKINTER:
            dialog = show_tkinter_dialog(changes, skipped, project_path)
        else:
            dialog = show_console_output(changes, skipped, project_path)

        if dialog.get('confirmed') and changes:
            print()
            print("=" * 60)
            print("  Executing...")
            print("=" * 60)

            outcome = execute_changes(
                client, changes,
                create_json=dialog.get('create_json', False),
                output_dir=dialog.get('output_dir', ''),
                json_lang=dialog.get('json_lang', DEFAULT_JSON_LANG))

            # Save config: output dir + marker source + language + checkbox preference
            config = load_config()
            config['create_json_default'] = dialog.get('create_json', False)
            config['marker_source'] = normalize_marker_source(
                dialog.get('marker_source', DEFAULT_MARKER_SOURCE))
            config['json_lang'] = normalize_json_lang(
                dialog.get('json_lang', DEFAULT_JSON_LANG))

            output_dir = dialog.get('output_dir', '')

            if dialog.get('create_json') and output_dir:
                config['last_output_dir'] = output_dir

                if project_path:
                    config.setdefault('project_subtitle_dirs', {})
                    config['project_subtitle_dirs'][project_path] = output_dir

            save_config(config)

            # Console summary
            print()
            print("  Done: {} marker(s) written.".format(outcome['markers_written']))

            if outcome['invalid']:
                print("  Skipped (invalid marker name): {}".format(len(outcome['invalid'])))

                for item in outcome['invalid'][:15]:
                    print("    - {}: \"{}\" ({})".format(
                        item['source_name'], item['marker'], item['reason']))

                if len(outcome['invalid']) > 15:
                    print("    ... {} total".format(len(outcome['invalid'])))

            if outcome['write_failures']:
                print("  Marker write failed ({}):".format(len(outcome['write_failures'])))

                for item in outcome['write_failures']:
                    print("    - {}: {}".format(item['source_name'], item['error']))

            if dialog.get('create_json'):
                print("  JSON created: {}".format(outcome['json_created']))

                if outcome['json_skipped_existing']:
                    print("  JSON skipped (already exists): {}".format(
                        len(outcome['json_skipped_existing'])))

                if outcome['json_duplicates']:
                    print("  Duplicate markers sharing one JSON: {}".format(
                        len(outcome['json_duplicates'])))

                if outcome['json_failures']:
                    print("  JSON write failed ({}):".format(len(outcome['json_failures'])))

                    for item in outcome['json_failures']:
                        print("    - {}: {}".format(item['marker'], item['error']))

                print("  Output: {}".format(output_dir))

            if HAS_TKINTER:
                done_msg = "成功写入 {} 个音频对象。".format(outcome['markers_written'])

                if outcome['invalid']:
                    done_msg += "\n\n跳过非法 Marker {} 个（未写 Marker、未生成 JSON）:".format(
                        len(outcome['invalid']))

                    for item in outcome['invalid'][:10]:
                        done_msg += "\n  - {}: {}".format(
                            item['source_name'], item['reason'])

                    if len(outcome['invalid']) > 10:
                        done_msg += "\n  ... 等共 {} 个".format(len(outcome['invalid']))

                if outcome['write_failures']:
                    done_msg += "\n\n写入失败 {} 个:".format(len(outcome['write_failures']))

                    for item in outcome['write_failures'][:10]:
                        done_msg += "\n  - {}: {}".format(
                            item['source_name'], item['error'])

                    if len(outcome['write_failures']) > 10:
                        done_msg += "\n  ... 等共 {} 个".format(
                            len(outcome['write_failures']))

                if dialog.get('create_json'):
                    done_msg += "\n\n字幕 JSON 新建: {}".format(outcome['json_created'])

                    if outcome['json_skipped_existing']:
                        done_msg += "\n已存在跳过: {}".format(
                            len(outcome['json_skipped_existing']))

                    if outcome['json_duplicates']:
                        done_msg += "\n重复 Marker 共用 JSON: {} 组".format(
                            len(outcome['json_duplicates']))

                    if outcome['json_failures']:
                        done_msg += "\nJSON 写入失败: {}".format(
                            len(outcome['json_failures']))

                    done_msg += "\n\n字幕文件已输出到:\n{}".format(output_dir)

                root = tk.Tk()
                root.withdraw()
                messagebox.showinfo("完成", done_msg)
                _safe_destroy(root)

        elif not dialog.get('confirmed') and changes:
            if not HAS_TKINTER:
                print("\n  Cancelled.")

    except Exception:
        log_path = _error_log_path()

        with open(log_path, 'w', encoding='utf-8') as f:
            traceback.print_exc(file=f)

        if HAS_TKINTER:
            try:
                root = tk.Tk()
                root.withdraw()
                messagebox.showerror("脚本错误",
                    "运行出错，详细信息已写入:\n{}".format(log_path))
                root.destroy()
            except Exception:
                pass

        raise

    finally:
        client.disconnect()

    return 0


if __name__ == "__main__":
    sys.exit(main())
