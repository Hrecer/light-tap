# -*- coding: utf-8 -*-
"""
轻叩 · 连点器
基于 pywebview + pynput 的低延迟、高精度模拟人手操作连点器。
"""
import random
import sys
import threading
import time
from pathlib import Path

import webview
from pynput import keyboard as kb
from pynput import mouse as ms
from pynput.mouse import Controller as MouseController
from pynput.mouse import Button as MouseButton

# ---------------------------------------------------------------------------
# 应用信息与版本
# ---------------------------------------------------------------------------
APP_NAME = "LightTap"
APP_VERSION = "0.1.0"

# ---------------------------------------------------------------------------
# 依赖版本约束
#   pynput  : Engine._on_click 使用 on_click(x, y, button, pressed, injected)
#             这一回调签名，该签名由新版 pynput 提供；旧版回调只有 4 个参数，
#             pynput 内部会在包装回调时抛 ValueError 导致程序启动即失败。
#   pywebview: 6.x 起支持 frameless + pywebview-drag-region 的无边框拖拽，
#             并修正了 js_api 公开属性递归扫描导致的启动卡死问题。
# 打包（PyInstaller）与运行环境请使用下列版本或更高。
# ---------------------------------------------------------------------------
PYNPUT_MIN_VERSION = "1.8.2"
PYWEBVIEW_MIN_VERSION = "6.2.1"

# ---------------------------------------------------------------------------
# 预设选项（键位标签与前端下拉保持一致）
# ---------------------------------------------------------------------------
TOGGLE_PRESETS = ["F", "F1", "F2", "F7", "F8", "F9", "F10", "F6", "F12",
                  "Ctrl+F8", "Ctrl+F9", "Ctrl+F10", "Ctrl+Alt+F9"]
FORCE_PRESETS = ["F11", "F10", "F9", "F12", "ScrollLock"]

DEFAULT_SETTINGS = {
    "button": "left",            # left / right
    "interval_ms": 100,          # 基础点击间隔（毫秒）
    "rand_enabled": True,        # 是否启用间隔漂移
    "drift_pct": 30,             # 漂移触发概率 %（每次点击按此概率进入漂移）
    "drift_down_ms": 5,          # 漂移下偏（-毫秒，间隔最多比固定间隔小多少）
    "drift_up_ms": 30,           # 漂移上偏（+毫秒，间隔最多比固定间隔大多少）
    "miss_pct": 0,               # 漏点几率 %（模拟失误）
    "mode": "hotkey",            # hotkey / hold
    "toggle_hotkey": "F",
    "force_hotkey": "F9",
    "armed": False,              # 面板总开关（开启连点）
}

KEY_ALIAS = {"ctrl": "ctrl", "control": "ctrl", "alt": "alt",
             "shift": "shift", "scrolllock": "scroll_lock"}


def _split_combo(spec: str):
    """把 'Ctrl+F8' 拆成 [Ctrl, F8] 标签集合。"""
    parts = spec.split("+")
    labels = set()
    for p in parts:
        p = p.strip()
        low = p.lower()
        if low in KEY_ALIAS:
            labels.add(KEY_ALIAS[low])
        else:
            labels.add(low)  # f8 / 1 / a ...
    return labels


# Windows 底层键盘钩子把左右修饰键分别上报为 ctrl_l/ctrl_r、alt_l/alt_r、
# shift_l/shift_r，与配置里的 "Ctrl"/"Alt"/"Shift" 对不上，必须归一化，
# 否则 Ctrl+F8 这类组合键永远无法命中。
MODIFIER_NORMALIZE = {
    "ctrl": "ctrl", "ctrl_l": "ctrl", "ctrl_r": "ctrl",
    "alt": "alt", "alt_l": "alt", "alt_r": "alt", "alt_gr": "alt",
    "shift": "shift", "shift_l": "shift", "shift_r": "shift",
    "scroll_lock": "scroll_lock",
}


def _key_label(key):
    if isinstance(key, kb.KeyCode):
        if key.char is not None:
            return key.char.lower()
        return None
    name = getattr(key, "name", None)
    if not name:
        return None
    return MODIFIER_NORMALIZE.get(name, name.lower())


# ---------------------------------------------------------------------------
# 核心引擎
# ---------------------------------------------------------------------------
class Engine:
    def __init__(self, settings: dict):
        self.settings = dict(settings)
        # 状态
        self.run_flag = False                 # hotkey 模式下的运行开关
        self._stop = threading.Event()        # 关闭信号
        # 键盘/鼠标当前按下状态
        self.down_keys = set()
        self.down_mouse = set()
        self._toggle_latch = False
        self._force_latch = False
        # 控制器
        self.mouse = MouseController()
        # 监听器
        self._kl = kb.Listener(on_press=self._on_key, on_release=self._on_key_release)
        # 鼠标监听必须用 on_click（pynput 鼠标监听无 on_press/on_release），
        # 且 injected=True 的自身注入事件必须过滤，否则模拟点击会污染按住状态
        self._ml = ms.Listener(on_click=self._on_click)
        self._thread = threading.Thread(target=self._click_loop, daemon=True)

    # ---------------- 启动 / 关闭 ----------------
    def start(self):
        self._kl.start()
        self._ml.start()
        self._thread.start()

    def shutdown(self):
        self._stop.set()
        self.run_flag = False
        try:
            self._kl.stop()
            self._ml.stop()
        except Exception:
            pass
        # 回到鼠标原位后可安全退出

    # ---------------- 事件回调 ----------------
    def _on_key(self, key):
        lab = _key_label(key)
        if lab:
            self.down_keys.add(lab)
            self._scan_combos()

    def _on_key_release(self, key):
        lab = _key_label(key)
        if lab:
            self.down_keys.discard(lab)
            self._scan_combos()

    def _on_click(self, x, y, button, pressed, injected):
        # injected 为自身模拟点击产生的事件，必须忽略。
        # 注意：该 5 参数签名要求 pynput >= PYNPUT_MIN_VERSION
        if injected:
            return
        name = getattr(button, "name", None)
        if pressed:
            self.down_mouse.add(name)
        else:
            self.down_mouse.discard(name)
        self._scan_combos()

    # ---------------- 快捷键判定 ----------------
    def _combo_active(self, spec: str):
        return _split_combo(spec) <= self.down_keys

    def _scan_combos(self):
        # 切换连点：需要先开启面板总开关
        tg = self._combo_active(self.settings["toggle_hotkey"])
        if tg and not self._toggle_latch:
            if self.settings["armed"] and self.settings["mode"] == "hotkey":
                self.run_flag = not self.run_flag
            # 热键只在"开启连点"后生效；未开启则无动作，仅锁存
        self._toggle_latch = tg

        # 紧急停止：任何情况下都生效，并直接关闭总开关（防止卡死）
        fc = self._combo_active(self.settings["force_hotkey"])
        if fc and not self._force_latch and (self.run_flag or self.settings["armed"]):
            self.run_flag = False
            self.settings["armed"] = False
        self._force_latch = fc

    # ---------------- 是否应点击 ----------------
    def _active(self) -> bool:
        if not self.settings["armed"]:
            return False
        if self.settings["mode"] == "hotkey":
            return self.run_flag
        # 长按模式：按住所选的鼠标左/右键即连点
        return self.settings["button"] in self.down_mouse

    # ---------------- 点击主循环（高精度计时） ----------------
    def _click_loop(self):
        anchor = 0.0
        nominal = 0.0
        prev_active = False
        while not self._stop.is_set():
            if not self._active():
                # 未激活：复位计时，避免下次激活时追赶
                prev_active = False
                self._stop.wait(0.003)
                continue

            if not prev_active:
                # 刚进入激活状态：立即点击一次，消除"首击延迟一个间隔"
                prev_active = True
                anchor = time.perf_counter()
                nominal = 0.0
                self._perform_click()
                continue

            interval = self._current_interval() / 1000.0
            target = anchor + nominal + interval
            now = time.perf_counter()
            # 单次点击耗时已超过设定间隔（now 越过目标）：重新对齐，绝不"追赶"，
            # 否则会进入无 sleep 的连续点击，既占满 CPU 又让实际间隔失控
            if now >= target:
                anchor = now
                nominal = 0.0
                target = now + interval
            if not self._sleep_until(target):
                # 等待期间被暂停/停止 -> 复位，恢复后立即重新计时
                prev_active = False
                continue
            self._perform_click()
            nominal += interval
        self.run_flag = False

    def _current_interval(self) -> float:
        s = self.settings
        base = max(float(s["interval_ms"]), 1.0)
        if s["rand_enabled"] and random.random() * 100.0 < float(s["drift_pct"]):
            # 下偏钳制：不得超过固定间隔-1ms（保证间隔至少 1ms）；上偏不限制
            down = min(max(float(s["drift_down_ms"]), 0.0), base - 1.0)
            up = max(float(s["drift_up_ms"]), 0.0)
            return random.uniform(base - down, base + up)
        return base

    def _sleep_until(self, target: float) -> bool:
        # Windows 上 threading.Event.wait 的粒度约 15ms，会让 1~15ms 的小间隔
        # 严重失准（间隔被拉长到 ~16ms）。这里改用高精度的 time.sleep 分段等待，
        # 每段 4ms 以便及时响应停止/暂停，同时不占用 CPU。
        while not self._stop.is_set():
            now = time.perf_counter()
            if now >= target:
                return True
            if not self._active():
                return False
            rem = target - now
            time.sleep(rem if rem <= 0.004 else 0.004)
        return False

    # ---------------- 点击动作（人手模拟） ----------------
    def _perform_click(self):
        s = self.settings
        btn = MouseButton.right if s["button"] == "right" else MouseButton.left

        # 漏点（模拟偶发失误）
        if random.random() * 100.0 < float(s["miss_pct"]):
            return

        try:
            self.mouse.press(btn)
            self.mouse.release(btn)
        except Exception:
            pass

    # ---------------- 设置更新 ----------------
    def apply_settings(self, new: dict):
        sl = self.settings
        def num(key, lo, hi, dft):
            try:
                return max(lo, min(hi, float(new.get(key, dft))))
            except (TypeError, ValueError):
                return float(sl.get(key, dft))
        sl["interval_ms"] = num("interval_ms", 1, 60000, 100)
        sl["drift_down_ms"] = num("drift_down_ms", 0, 60000, 5)
        sl["drift_up_ms"] = num("drift_up_ms", 0, 60000, 30)
        # 缺省时保留原值，避免前端未携带该字段时把开关重置掉
        sl["rand_enabled"] = bool(new.get("rand_enabled", sl["rand_enabled"]))
        sl["drift_pct"] = num("drift_pct", 0, 100, 30)
        sl["miss_pct"] = num("miss_pct", 0, 100, 0)
        sl["button"] = new.get("button", sl["button"]) if new.get("button") in ("left", "right") else sl["button"]
        sl["mode"] = new.get("mode", sl["mode"]) if new.get("mode") in ("hotkey", "hold") else sl["mode"]
        sl["toggle_hotkey"] = new.get("toggle_hotkey") if new.get("toggle_hotkey") in TOGGLE_PRESETS else sl["toggle_hotkey"]
        sl["force_hotkey"] = new.get("force_hotkey") if new.get("force_hotkey") in FORCE_PRESETS else sl["force_hotkey"]
        # 排他校验：开关键与强退键不得相同，冲突时自动换一个备用强退键
        if sl["force_hotkey"] == sl["toggle_hotkey"]:
            sl["force_hotkey"] = next(k for k in FORCE_PRESETS if k != sl["toggle_hotkey"])

    def set_armed(self, val: bool):
        self.settings["armed"] = bool(val)
        if not val:
            self.run_flag = False

    def status(self):
        s = self.settings
        return {
            "armed": s["armed"],
            "run": self._active(),
        }


# ---------------------------------------------------------------------------
# pywebview 桥接 API
# ---------------------------------------------------------------------------
class Api:
    def __init__(self, engine: Engine):
        # 注意：pywebview 会递归扫描 js_api 的公开属性，
        # 复杂对象必须用下划线前缀避免被扫描（否则 COM 递归导致启动卡死）
        self._engine = engine
        self._window = None

    def get_settings(self):
        return dict(self._engine.settings)

    def get_status(self):
        return self._engine.status()

    def apply_settings(self, obj):
        self._engine.apply_settings(obj or {})
        return dict(self._engine.settings)

    def set_armed(self, val):
        self._engine.set_armed(bool(val))
        return self._engine.status()

    # ---------------- 无边框窗口控制 ----------------
    def minimize(self):
        if self._window:
            self._window.minimize()

    def close(self):
        if self._window:
            self._window.destroy()


# ---------------------------------------------------------------------------
def main():
    engine = Engine(DEFAULT_SETTINGS)
    api = Api(engine)
    # PyInstaller onefile 模式下资源解压到 _MEIPASS 临时目录
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    html = base / "index.html"
    window = webview.create_window(
        "轻叩 · 连点器  v{}".format(APP_VERSION),
        str(html),
        js_api=api,
        width=430, height=880, resizable=False,
        frameless=True, easy_drag=False,
        background_color="#F4F6FB",
    )
    api._window = window
    try:
        engine.start()
        webview.start()
    finally:
        # 无论正常退出还是异常，都必须停掉全局钩子
        engine.shutdown()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk(); root.withdraw()
        messagebox.showerror("轻叩 · 启动失败",
                             "缺少依赖或依赖版本过低。请先安装：\n\n"
                             "pip install \"pynput>={}\" \"pywebview>={}\"\n\n".format(
                                 PYNPUT_MIN_VERSION, PYWEBVIEW_MIN_VERSION)
                             + str(e))
        root.destroy()