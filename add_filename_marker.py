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
    print("ERROR: waapi-client not installed.")
    print("Run: pip install waapi-client")
    sys.exit(1)

try:
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog
    HAS_TKINTER = True
except ImportError:
    HAS_TKINTER = False


# ===================================================================
# Config file (alongside this script)
# ===================================================================

def _resource_dir():
    """返回资源目录：冻结(exe)时为 exe 所在目录，脚本运行时为脚本所在目录。

    PyInstaller onefile 下 __file__ 指向临时解包目录（%TEMP%\_MEIxxx，退出即删），
    若直接用 __file__ 定位，template.json / 配置 / 错误日志都会写到临时目录——
    用户编辑的 template.json 不生效，崩溃日志也看不到。故统一经此函数解析。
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
    """一次查询所有已选容器下的全部 AudioFileSource 后代（带 path 用于归组）。"""
    if not container_ids:
        return []
    return get_objects_batch(
        client, container_ids,
        ["id", "name", "type", "originalFilePath", "@Markers", "path"],
        transform=[
            {"select": ["descendants"]},
            {"where": ["type:isIn", ["AudioFileSource"]]}
        ])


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


def get_audio_duration(client, source_id, filepath=''):
    """
    Get audio duration. Tries WAV header first (most reliable),
    falls back to WAAPI parent Sound query.
    Returns float seconds, or 0.0 on failure.
    """
    # Method 1: Read WAV file header directly
    if filepath and os.path.exists(filepath):
        duration = get_wav_duration(filepath)
        if duration is not None and duration > 0:
            return duration

    # Method 2: WAAPI query on parent Sound (fallback for non-WAV)
    try:
        result = client.call("ak.wwise.core.object.get", {
            "from": {"id": [source_id]},
            "transform": [{"select": ["parent"]}]
        }, options={"return": ["id", "type", "duration"]})
        if result and result.get('return'):
            parent = result['return'][0]
            duration = parent.get('duration')
            if duration is not None:
                # Handle both plain number and WAAPI typed dict
                if isinstance(duration, dict):
                    duration = duration.get('value', 0)
                val = float(duration)
                if val > 0:
                    return round(val, 2)
    except Exception:
        pass
    return 0.0


def get_filename_without_ext(filepath):
    return os.path.splitext(os.path.basename(filepath))[0]


# ===================================================================
# Subtitle JSON template
# ===================================================================

# 内置模板：中文解析规则（lang=zh_cn，时长/顺序 键名）
# 键名与顺序对齐《示例句子文件（中文）》，仅把占位文本换成可解析的空值。
_BUILTIN_TEMPLATE_ZH_CN = {
    "lang": "zh_cn",
    "时长": 0.00,
    "顺序": [
        {
            "文本": "",
            "角色代号": "",
            "头像样式": "",
            "背景样式": "",
            "标题样式": "",
            "正文样式": "",
            "开始时间": 0.00,
            "入场动画": "",
            "入场动画开始时间": 0.00
        }
    ]
}

# 内置模板：英文解析规则（lang=en，duration/timeline 键名）
_BUILTIN_TEMPLATE_EN = {
    "lang": "en",
    "duration": 0.00,
    "timeline": [
        {
            "text": "",
            "character": "",
            "poster": "",
            "background": "",
            "tf_message": "",
            "tf_title": "",
            "start_at": 0.00,
            "anime": "",
            "anime_start_at": 0.00
        }
    ]
}


def _detect_template_lang(data):
    """判断句子模板使用的解析规则（键名语言）：'zh_cn' | 'en' | None。

    与游戏端字幕引擎的判定规则一致：
      1. 顶层 lang 键：值为 'zh_cn' → 中文；其他 → 英文
      2. 无 lang 键 → 按实际键名：
         - 只有中文标志键（时长/顺序）→ 中文
         - 只有英文标志键（duration/timeline）→ 英文
         - 两者皆无或同时存在 → 规则不清晰 → None
    """
    if not isinstance(data, dict):
        return None
    lang = data.get('lang')
    if lang is not None:
        return 'zh_cn' if lang == 'zh_cn' else 'en'
    has_zh = '时长' in data or '顺序' in data
    has_en = 'duration' in data or 'timeline' in data
    if has_zh and not has_en:
        return 'zh_cn'
    if has_en and not has_zh:
        return 'en'
    return None


def _builtin_template(lang):
    """返回指定解析规则的内置模板深拷贝；lang 非 'en' 一律用中文模板。"""
    if lang == 'en':
        return json.loads(json.dumps(_BUILTIN_TEMPLATE_EN))
    return json.loads(json.dumps(_BUILTIN_TEMPLATE_ZH_CN))


def load_template():
    """加载本脚本旁的 template.json；缺失/损坏/规则不清晰时回退内置模板。

    判定流程：
      1. template.json 存在且为 dict → 先判定其解析规则（中文/英文键名）
         - 规则可判定且含对应 timeline 容器键 → 原样使用用户模板
         - 规则可判定但缺对应 timeline 容器键 → 回退该规则的内置模板
         - 规则不清晰（无 lang、无标志键或两者皆命中）→ 回退中文内置模板
      2. 文件缺失 / JSON 损坏 / 非 dict → 规则不清晰 → 回退中文内置模板

    内置回退约定：规则不清晰时优先回退到中文解析规则的句子模板。
    """
    template_path = os.path.join(_resource_dir(), 'template.json')
    data = None
    try:
        if os.path.exists(template_path):
            with open(template_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
    except Exception:
        data = None

    if isinstance(data, dict):
        lang = _detect_template_lang(data)
        if lang is not None:
            timeline_key = '顺序' if lang == 'zh_cn' else 'timeline'
            if timeline_key in data:
                return data
            # 规则可判定但缺少该规则的 timeline 容器 → 回退该规则的内置模板
            return _builtin_template(lang)

    # 缺失/损坏/规则不清晰 → 回退中文内置模板
    return _builtin_template('zh_cn')


def create_subtitle_json(output_dir, filename, duration):
    """
    Create <filename>.json in output_dir using the template,
    with the duration field replaced. Creates directory if needed.
    Returns the created file path.
    """
    template = load_template()
    data = json.loads(json.dumps(template))  # deep copy
    # 按模板解析规则写时长键：中文模板写"时长"，英文模板写"duration"
    if _detect_template_lang(data) != 'en':
        data['时长'] = duration
    else:
        data['duration'] = duration

    os.makedirs(output_dir, exist_ok=True)
    filepath = os.path.join(output_dir, filename + '.json')
    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
    return filepath


# ===================================================================
# Data collection & execution
# ===================================================================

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
            rows = get_objects_batch(client, [o['id'] for o in direct_afs],
                ["id", "name", "type", "originalFilePath", "@Markers"])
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

    # 3) 一次查完所有旧 Marker 明细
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

    # 4) 逐个整理（时长优先本地读 WAV 头，失败走 WAAPI 兜底）
    for s in sources:
        source = s['source']
        filepath = source.get('originalFilePath', '')
        if not filepath:
            skipped.append({
                'name': source.get('name', s['obj_name']),
                'reason': 'Missing original file path'
            })
            continue

        old_markers = []
        for m in (source.get('@Markers', []) or []):
            if isinstance(m, dict) and 'id' in m and m['id'] in marker_map:
                old_markers.append(marker_map[m['id']])

        duration = get_audio_duration(client, source['id'], filepath)

        changes.append({
            'obj_name': s['obj_name'],
            'obj_type': s['obj_type'],
            'source_name': source.get('name', ''),
            'filename': get_filename_without_ext(filepath),
            'source_id': source['id'],
            'old_markers': old_markers,
            'duration': duration,
        })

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


def execute_changes(client, changes, create_json=False, output_dir=''):
    """批量执行 marker 替换，返回 (ok_count, json_count, failures)。

    写入按 chunk 批量提交（一次 object.set 处理多个对象），整体失败时降级为
    逐对象重试，精确记录每个失败对象的真实 Wwise 错误——而不是像旧版那样
    静默跳过并继续计数。写入后再批量回读校验，label 不符的对象单独重写一次，
    确保 replaceAll 语义（而不是旧版可能存在的 append 累积）。
    """
    ok_count = 0
    json_count = 0
    failures = []

    BATCH = 50

    # ── 1. 批量写 marker（整批失败 → 逐对象重试）──
    chunk_results = []  # ('ok', change) | ('fail', change, err_str)
    for i in range(0, len(changes), BATCH):
        chunk = changes[i:i + BATCH]
        try:
            replace_all_markers_batch(client,
                [{'source_id': c['source_id'], 'label': c['filename']} for c in chunk])
            chunk_results.extend(('ok', c) for c in chunk)
        except Exception as e:
            print("  [WARN] 批量写入失败（{} 个），降级为逐对象重试: {}".format(len(chunk), e))
            for c in chunk:
                try:
                    _write_markers_one(client, c['source_id'], c['filename'])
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

    # ── 3. 逐项确认 + 字幕 JSON ──
    for status, c, *err in chunk_results:
        change = c
        if status == 'ok':
            labels = _marker_labels_of(verify_map, updated_map, change['source_id'])
            expected = change['filename']
            if len(labels) == 1 and labels[0] == expected:
                print("  [OK] {} -> marker '{}' @ 0.0s".format(change['source_name'], expected))
                ok_count += 1
            else:
                # 写入未达预期（append 累积/未生效）→ 单独重写一次确保 replaceAll
                try:
                    _write_markers_one(client, change['source_id'], expected)
                    print("  [OK] {} -> marker '{}' @ 0.0s (单独重写)".format(
                        change['source_name'], expected))
                    ok_count += 1
                except Exception as e2:
                    print("  [FAIL] {} -> {}".format(change['source_name'], e2))
                    failures.append({'source_name': change['source_name'], 'error': str(e2)})
        else:
            print("  [FAIL] {} -> {}".format(change['source_name'], err[0]))
            failures.append({'source_name': change['source_name'], 'error': err[0]})

        # 字幕 JSON
        if create_json and output_dir:
            try:
                json_path = create_subtitle_json(output_dir, change['filename'],
                                                 change.get('duration', 0))
                print("        subtitle: {} (duration: {:.2f}s)".format(
                    json_path, change.get('duration', 0)))
                json_count += 1
            except Exception as e:
                print("        ERROR creating subtitle: {}".format(e))

    return ok_count, json_count, failures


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
    包含音频列表、字幕 JSON 创建选项、输出目录选择。
    返回 (confirmed, create_json, output_dir)。
    """
    config = load_config()
    project_dirs = config.get('project_subtitle_dirs', {})
    last_dir = config.get('last_output_dir', '')

    # Normalize project_path for consistent config keys
    if project_path:
        project_path = os.path.normpath(project_path)

    # Determine saved + default directory
    if project_path:
        saved_dir = project_dirs.get(project_path, '')
    else:
        saved_dir = last_dir

    desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    default_dir = os.path.join(desktop, 'subtitles')

    initial_dir = saved_dir if saved_dir else default_dir

    # Load saved checkbox preference
    create_json_default = config.get('create_json_default', False)

    root = tk.Tk()
    root.title("音频 Marker 工具")
    root.resizable(True, True)
    root.minsize(550, 420)
    root.configure(bg='#f5f5f5')
    result = {'confirmed': False, 'create_json': False, 'output_dir': initial_dir}

    # ========== 标题栏 ==========
    header = tk.Frame(root, bg='#37474F', padx=16, pady=12)
    header.pack(fill=tk.X)
    tk.Label(header, text="音频 Marker 工具",
             font=('Microsoft YaHei UI', 14, 'bold'),
             fg='white', bg='#37474F').pack()

    # ========== 摘要 ==========
    info_frame = tk.Frame(root, bg='#f5f5f5', padx=20, pady=10)
    info_frame.pack(fill=tk.X)
    if changes:
        total_old = sum(len(c['old_markers']) for c in changes)
        tk.Label(info_frame,
                 text="共 {} 个音频，将替换 {} 个旧 Marker".format(
                     len(changes), total_old),
                 font=('Microsoft YaHei UI', 10),
                 fg='#333', bg='#f5f5f5',
                 wraplength=510, justify=tk.LEFT).pack(anchor=tk.W)

    # ========== Scrollable list ==========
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
            tk.Label(item_frame, text=change['obj_name'],
                     font=('Microsoft YaHei UI', 10, 'bold'),
                     fg='#1565C0', bg='white', anchor=tk.W).pack(fill=tk.X)

            # 源文件 + 类型
            tk.Label(item_frame,
                     text="源文件: {} | 类型: {}".format(
                         change['source_name'], change['obj_type']),
                     font=('Microsoft YaHei UI', 9),
                     fg='#666', bg='white', anchor=tk.W).pack(fill=tk.X)

            # 时长
            tk.Label(item_frame,
                     text="时长: {:.2f}s".format(change.get('duration', 0)),
                     font=('Microsoft YaHei UI', 9),
                     fg='#666', bg='white', anchor=tk.W).pack(fill=tk.X)

            # 新 Marker
            tk.Label(item_frame,
                     text='新 Marker: "{}" @ 0.0s'.format(change['filename']),
                     font=('Microsoft YaHei UI', 9),
                     fg='#2E7D32', bg='white', anchor=tk.W).pack(fill=tk.X)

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
                         fg='#C62828', bg='white', anchor=tk.W).pack(fill=tk.X)
            else:
                tk.Label(item_frame,
                         text="旧 Marker: (无 WAAPI 可见项)",
                         font=('Microsoft YaHei UI', 9),
                         fg='#999', bg='white', anchor=tk.W).pack(fill=tk.X)

    # ========== 跳过项 ==========
    if skipped:
        skip_frame = tk.Frame(root, bg='#f5f5f5', padx=20, pady=(5, 0))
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

    # 勾选框
    cb = tk.Checkbutton(subtitle_frame,
                        text="同时创建空的字幕 JSON 文件",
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

    if changes:
        def on_confirm():
            result['confirmed'] = True
            result['create_json'] = json_var.get()
            result['output_dir'] = dir_var.get()
            root.quit()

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

    # ========== Center window ==========
    root.update_idletasks()
    w = root.winfo_width()
    h = root.winfo_height()
    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    root.geometry("+{}+{}".format((sw - w) // 2, (sh - h) // 2))
    root.mainloop()
    _safe_destroy(root)
    return result['confirmed'], result['create_json'], result['output_dir']


# ===================================================================
# Console fallback
# ===================================================================

def show_console_output(changes, skipped, project_path):
    """Console-mode preview and confirmation. Returns (confirmed, create_json, output_dir)."""
    config = load_config()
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
        return False, False, ''

    print("\n  {} audio object(s):\n".format(len(changes)))
    for change in changes:
        print("  {} ({})".format(change['obj_name'], change['obj_type']))
        print("    Source: {}".format(change['source_name']))
        print("    Duration: {:.2f}s".format(change.get('duration', 0)))
        print('    New marker: "{}" @ 0.0s'.format(change['filename']))
        if change['old_markers']:
            for m in change['old_markers']:
                print('    Will replace: "{}" @ {}s'.format(
                    m.get('@Label', '?'), m.get('@Time', '?')))
        else:
            print("    Old markers: (none)")
        print()

    if skipped:
        print("  Skipped ({}):".format(len(skipped)))
        for s in skipped:
            print("    - {}: {}".format(s['name'], s['reason']))
        print()

    while True:
        choice = input("  Confirm? (y/n): ").strip().lower()
        if choice == 'y':
            break
        elif choice == 'n':
            return False, False, ''
    print()

    # Subtitle JSON
    create_json = False
    if create_json_default:
        while True:
            choice = input("  Create subtitle JSON files? [Y/n]: ").strip().lower()
            if choice in ('y', ''):
                create_json = True
                break
            elif choice == 'n':
                break
    else:
        while True:
            choice = input("  Create subtitle JSON files? [y/N]: ").strip().lower()
            if choice == 'y':
                create_json = True
                break
            elif choice in ('n', ''):
                break

    if create_json:
        print("  Output directory [{}]: ".format(output_dir), end='')
        custom = input().strip()
        if custom:
            output_dir = custom

    return True, create_json, output_dir


# ===================================================================
# Main
# ===================================================================

def _error_log_path():
    return os.path.join(_resource_dir(), 'error_log.txt')


def main():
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

        confirmed = False
        create_json = False
        output_dir = ''

        if HAS_TKINTER:
            confirmed, create_json, output_dir = show_tkinter_dialog(
                changes, skipped, project_path)
        else:
            confirmed, create_json, output_dir = show_console_output(
                changes, skipped, project_path)

        if confirmed and changes:
            print()
            print("=" * 60)
            print("  Executing...")
            print("=" * 60)

            ok_count, json_count, failures = execute_changes(
                client, changes,
                create_json=create_json,
                output_dir=output_dir)

            # Save config: output dir + checkbox preference
            config = load_config()
            config['create_json_default'] = create_json
            if create_json and output_dir:
                config['last_output_dir'] = output_dir
                if project_path:
                    config.setdefault('project_subtitle_dirs', {})
                    config['project_subtitle_dirs'][project_path] = output_dir
            save_config(config)

            # Summary
            print()
            print("  Done: {} marker(s) written.".format(ok_count))
            if failures:
                print("  Failed ({}):".format(len(failures)))
                for f in failures:
                    print("    - {}: {}".format(f['source_name'], f['error']))
            if create_json:
                print("  JSON template(s) created: {}".format(json_count))
                print("  Output: {}".format(output_dir))

            if HAS_TKINTER:
                done_msg = "成功写入 {} 个音频对象。".format(ok_count)
                if failures:
                    done_msg += "\n\n失败 {} 个:\n".format(len(failures))
                    for f in failures[:15]:
                        done_msg += "  - {}: {}\n".format(f['source_name'], f['error'])
                    if len(failures) > 15:
                        done_msg += "  ... 等共 {} 个".format(len(failures))
                if create_json:
                    done_msg += "\n\n字幕文件已输出到:\n{}".format(output_dir)
                root = tk.Tk()
                root.withdraw()
                messagebox.showinfo("完成", done_msg)
                _safe_destroy(root)

        elif not confirmed and changes:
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
