# Wwise Audio Marker Tool

可用于 Wwise 2023.1.x，为选中的音频对象（支持选中容器）添加 LIST Chunk：在第 0 秒自动添加一个 Marker，同时清除原有 Marker；并可生成可直接交给 ACV 字幕编辑器继续创作的空句子 JSON。

## 功能

- **Marker 内容来源可选**：
  - 音频对象名（Sound/Voice）：导入后容器里看到的条目名（默认）；
  - 原始文件名：WAV 原始文件名（去扩展名）。
- 每条音频的 Marker 都可以在对话框中单独修改；Marker 允许重复。
- Marker 必须是合法 ASCII 文件名（游戏 VFS 与字幕编辑器都只支持 ASCII）。非法行会**同时跳过 Marker 写入与 JSON 生成**，并给出警示。
- 可选生成字幕句子 JSON：
  - 内置模板，界面切换键名语言：`zh_cn`（中文键名）/ `en`（英文键名）；
  - 生成内容只含 **1 条空对话**，可直接用 SubtitleEditor 打开继续编辑；
  - JSON 文件名 = 最终 Marker 内容；
  - 多条相同 Marker 只生成一份 JSON（时长取第一条）；
  - 已存在同名 JSON 时跳过，不覆盖已经编辑过的字幕。
- 不再读取 `template.json`；旧文件已废弃。

## 使用方式

### 1. 有 Python 环境

确保有可用的 Python 3.10 及以上，且环境变量中有 `python3` 或者 `python`。使用 pip 安装 waapi-client：

```bat
pip install waapi-client
```

双击 `install_to_wwise.bat`，将文件拷贝到 Wwise 插件目录后，重启 Wwise，你可以在导航栏找到 “Extension”。

### 2. 无 Python 环境

从 Release 中下载包含 `marker_tool.exe` 的压缩包，解压后双击 `install_to_wwise.bat` 即可。exe 自带 Python，目标机器无需安装任何 Python 环境。

### 3. 使用

1. 在 Wwise 中选中一个或多个 Sound / ActorMixer / SwitchContainer / RandomSequenceContainer / BlendContainer / AudioFileSource；
2. 通过 `Extensions` 菜单或右键 `Marker Tools` 打开工具；
3. 在对话框中：
   - 选择 Marker 内容来源；
   - 按需逐条修改 Marker（每行右侧「还原」可恢复当前来源的默认值）；
   - 勾选「同时创建空的字幕 JSON 文件」，选择键名语言与输出目录；
4. 点击「确认执行」。

输出目录通常应选择语音包的 `<pack>/subtitles/sentences`，这样 SubtitleEditor 可以直接扫描到并继续编辑。

## Marker 与 JSON 命名规则

Marker 最终会被用作句子文件名，因此必须满足：

- 只能使用 ASCII 可见字符（不能含中文、emoji 等）；
- 不能包含 `\ / : * ? " < > |`；
- 不能以空格或点结尾；
- 不能是 Windows 保留名（`CON`、`PRN`、`AUX`、`NUL`、`COM1–9`、`LPT1–9`，`CON.txt` 也算）；
- 含 `.json` 后不超过 200 个字符。

不满足时该行在界面中标红；确认执行时会提示将跳过这些行（既不写 Marker，也不生成 JSON）。

## 生成的 JSON 格式

中文键名：

```json
{
  "lang": "zh_cn",
  "时长": 3.21,
  "顺序": [ {} ]
}
```

英文键名：

```json
{
  "lang": "en",
  "duration": 3.21,
  "timeline": [ {} ]
}
```

`lang` 与键名严格一致；空对话 `[{}]` 在 SubtitleEditor 中显示为「第 1 条（空）」。时长优先使用音频实际时长，读取失败时回退 5.00。

## 配置

配置保存在脚本/exe 同目录的 `marker_tool_config.json`：

- `marker_source`：`object_name`（默认）或 `filename`；
- `json_lang`：`zh_cn`（默认）或 `en`；
- `create_json_default`：是否默认勾选生成 JSON；
- `last_output_dir`、`project_subtitle_dirs`：输出目录记忆。

旧配置文件可直接使用，缺少的字段会采用默认值。

## 卸载

文件所在路径：

`%APPDATA%\Audiokinetic\Wwise\Add-ons\Commands\`

删除其中的 `add_filename_marker.py` / `marker_tool.exe`、`wwise_marker_tool.cmd.json`、`run.bat` 即可。

## 开发与测试

```bat
python -m unittest discover -s tests -v
python -m py_compile add_filename_marker.py
```

重新打包 exe：

```bat
execute\build_exe.bat
```
