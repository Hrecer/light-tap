# LightTap（轻叩 · 连点器）

一款面向 Windows 的低延迟、高精度连点器，基于 pywebview + pynput 构建，界面轻巧、开箱即用。

## 功能特性

- 无边框轻量界面，操作直观
- 两种触发方式：快捷键开关 / 长按鼠标按键
- 固定间隔连点，支持间隔漂移，模拟更自然的点击节奏
- 可选漏点概率，模拟偶发失误
- 紧急停止快捷键：任何状态下立即停用，防止失控
- 高精度计时，点击间隔稳定、CPU 占用低

## 运行环境

- Windows 10 / 11
- Python 3.9+
- 依赖：`pynput>=1.8.2`、`pywebview>=6.2.1`

## 快速开始

```bash
pip install "pynput>=1.8.2" "pywebview>=6.2.1"
python main.py
```

## 打包（可选）

```bash
pip install pyinstaller
pyinstaller --noconfirm --windowed --onefile --name LightTap-v0.1.0 --add-data "index.html;." main.py
```

## 项目结构

```
LightTap/
├── main.py      # 主程序与连点引擎
├── index.html   # 用户界面
├── LICENSE
└── README.md
```

## 许可证

本项目采用 Apache License 2.0 许可协议，详见 [LICENSE](LICENSE)。
