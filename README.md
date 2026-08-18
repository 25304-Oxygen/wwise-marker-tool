# Wwise Audio Marker Tool

可用于 Wwise 2023.1.x，为选中的音频对象（支持选中容器）添加 LIST Chunk：在第 0 秒自动添加一个文件名 Marker，同时清除原有 Marker。

## 使用方式

1. 有 Python 环境

确保有可用的 Python 3.10 及以上，且环境变量中有 `python3` 或者 `python`。使用 pip 命令安装 waapi-client：`pip install waapi-client`。

双击 `install_to_wwise.bat`，将文件拷贝到 Wwise 插件目录后，重启 Wwise，你可以在导航栏找到 “Extension”。

![示例图片](/img/example.png)

2. 无 Python 环境

从 Release 中可以下载包含 marker_tool.exe 安装文件，解压压缩包后，双击 `install_to_wwise.bat` 即可。

## 卸载

文件所在路径：
`%APPDATA%\Audiokinetic\Wwise\Add-ons\Commands\`