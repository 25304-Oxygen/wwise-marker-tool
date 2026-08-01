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

def _config_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        'marker_tool_config.json')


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
    """Get currently selected objects in Wwise (id/name/type only)."""
    result = client.call("ak.wwise.ui.getSelectedObjects", {}, options={
        "return": ["id", "name", "type"]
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


def get_marker_details(client, marker_ids):
    """
    Query each Marker object individually for @Label and @Time.
    @Markers property only returns [{id: ...}], no label/time.
    """
    if not marker_ids:
        return []
    return get_object_detail(client, marker_ids, ["id", "@Label", "@Time"])


def find_audio_sources(client, parent_id):
    """Find all AudioFileSource descendants under a parent object."""
    result = client.call("ak.wwise.core.object.get", {
        "from": {"id": [parent_id]},
        "transform": [
            {"select": ["descendants"]},
            {"where": ["type:isIn", ["AudioFileSource"]]}
        ]
    }, options={
        "return": ["id", "name", "type", "originalFilePath", "@Markers"]
    })
    return result.get('return', []) if result else []


def replace_all_markers(client, source_id, label, time=0.0):
    """
    Replace ALL markers on AudioFileSource with a single new one.
    Uses listMode "replaceAll" — atomically clears non-standard
    WAV-embedded markers that WAAPI cannot read.
    """
    result = client.call("ak.wwise.core.object.set", {
        "objects": [{
            "object": source_id,
            "@MarkerInputMode": 2,
            "@Markers": [{
                "type": "Marker",
                "name": "",
                "@Time": time,
                "@Label": label
            }],
            "listMode": "replaceAll"
        }]
    })
    return result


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

def load_template():
    """
    Load subtitle template from template.json alongside this script.
    Returns the default template if the file is missing or invalid,
    so users can customize the template by editing the JSON file.
    """
    template_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  'template.json')
    try:
        if os.path.exists(template_path):
            with open(template_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
                if isinstance(data, dict) and 'duration' in data and 'timeline' in data:
                    return data
    except Exception:
        pass
    # Built-in fallback
    return {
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


def create_subtitle_json(output_dir, filename, duration):
    """
    Create <filename>.json in output_dir using the template,
    with the duration field replaced. Creates directory if needed.
    Returns the created file path.
    """
    template = load_template()
    data = json.loads(json.dumps(template))  # deep copy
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
    """
    Scan selected objects, find all AudioFileSources.
    Collect marker info (with details), audio duration, and filename.
    """
    changes = []
    skipped = []

    selected = get_selected_ids(client)
    if not selected:
        return changes, skipped

    for obj in selected:
        obj_id = obj['id']
        obj_name = obj['name']
        obj_type = obj['type']

        sources = []
        if obj_type == 'AudioFileSource':
            detail = get_object_detail(client, obj_id,
                ["id", "name", "type", "originalFilePath", "@Markers"])
            if detail:
                sources.append(detail)
        else:
            sources = find_audio_sources(client, obj_id)

        if not sources:
            skipped.append({
                'name': obj_name,
                'reason': 'No AudioFileSource found (type: {})'.format(obj_type)
            })
            continue

        for source in sources:
            filepath = source.get('originalFilePath', '')
            if not filepath:
                skipped.append({
                    'name': source.get('name', obj_name),
                    'reason': 'Missing original file path'
                })
                continue

            # Read old markers (IDs only, query details individually)
            markers_raw = source.get('@Markers', []) or []
            marker_ids = [m['id'] for m in markers_raw if 'id' in m]
            old_markers = get_marker_details(client, marker_ids)

            # Query audio duration (WAV header first, WAAPI fallback)
            duration = get_audio_duration(client, source['id'], filepath)

            changes.append({
                'obj_name': obj_name,
                'obj_type': obj_type,
                'source_name': source.get('name', ''),
                'filename': get_filename_without_ext(filepath),
                'source_id': source['id'],
                'old_markers': old_markers,
                'duration': duration,
            })

    return changes, skipped


def execute_changes(client, changes, create_json=False, output_dir=''):
    """
    Execute marker replacement and optional subtitle JSON creation.
    Returns (ok_count, json_count).
    """
    ok_count = 0
    json_count = 0

    for change in changes:
        source_id = change['source_id']
        filename = change['filename']
        source_name = change['source_name']
        duration = change.get('duration', 0.0)

        # Replace markers
        replace_all_markers(client, source_id, filename, 0.0)

        # Verify
        verify = get_object_detail(client, source_id, ["@Markers"])
        updated_raw = verify.get('@Markers', []) or []
        updated_ids = [m['id'] for m in updated_raw if 'id' in m]
        updated = get_marker_details(client, updated_ids)

        if updated:
            label = updated[0].get('@Label', '?')
            print("  [OK] {} -> marker '{}' @ 0.0s".format(source_name, label))
        else:
            print("  [WARN] {} -> marker written but verification failed".format(source_name))

        ok_count += 1

        # Create subtitle JSON
        if create_json and output_dir:
            try:
                json_path = create_subtitle_json(output_dir, filename, duration)
                print("        subtitle: {} (duration: {:.2f}s)".format(json_path, duration))
                json_count += 1
            except Exception as e:
                print("        ERROR creating subtitle: {}".format(e))

    return ok_count, json_count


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
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        'error_log.txt')


def main():
    try:
        client = waapi.WaapiClient()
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

            ok_count, json_count = execute_changes(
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
            if create_json:
                print("  JSON template(s) created: {}".format(json_count))
                print("  Output: {}".format(output_dir))

            if HAS_TKINTER:
                done_msg = "共处理 {} 个音频对象。".format(ok_count)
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
