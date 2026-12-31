import hashlib
import json
import math
import os
import random
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from pynput import keyboard, mouse
import psutil

import cv2
import numpy as np
from PIL import ImageGrab

import win32api
import win32con
import win32gui
from pywinauto import Desktop
from web_text_memory import WebTextMemory

APP_TITLE = "Clickbot"
MODEL_PATH = Path.home() / ".clickbot" / "action_model.json"
DEMO_PATH = Path.home() / ".clickbot" / "demonstrations.json"
SAFE_WORDS = {
    "continue": 3.0, "next": 2.8, "ok": 2.2, "open": 2.0,
    "save": 1.8, "apply": 1.6, "done": 1.5, "finish": 1.5,
    "start": 1.3, "search": 1.0, "browse": 0.8, "select": 0.7,
    "back": 0.2,
}
BLOCKED_WORDS = {
    "delete", "remove", "erase", "format", "uninstall", "purchase",
    "buy", "pay", "send", "publish", "post", "submit", "transfer",
    "shutdown", "restart", "overwrite", "reset", "factory", "cancel",
    "minimise", "minimize", "maximise", "maximize", "restore", "minimise button", "maximize button",
    "close", "exit", "quit", "discard", "revert", "clear", "yes", "confirm", "proceed", "accept",
}
INTERACTIVE_TYPES = {
    "Button", "Hyperlink", "MenuItem", "TabItem", "CheckBox",
    "RadioButton", "SplitButton", "ListItem", "TreeItem", "DataItem",
    "ComboBox", "Edit", "List", "Menu",
}


class ScreenRect:
    def __init__(self, left, top, right, bottom):
        self.left, self.top = left, top
        self.right, self.bottom = right, bottom

    def width(self):
        return self.right - self.left

    def height(self):
        return self.bottom - self.top


class NeuralPolicy:
    """A tiny online-trained neural scorer. Its weights persist between runs."""
    def __init__(self):
        self.weights = [0.1] * 10
        self.bias = -0.15
        self.load()

    def load(self):
        try:
            data = json.loads(MODEL_PATH.read_text(encoding="utf-8"))
            weights = data.get("weights", [])
            if len(weights) == 10:
                self.weights = [float(x) for x in weights]
                self.bias = float(data.get("bias", self.bias))
        except (OSError, ValueError, TypeError):
            pass

    def save(self):
        try:
            MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
            MODEL_PATH.write_text(json.dumps({
                "weights": self.weights, "bias": self.bias
            }), encoding="utf-8")
        except OSError:
            pass

    @staticmethod
    def sigmoid(x):
        x = max(-18.0, min(18.0, x))
        return 1.0 / (1.0 + math.exp(-x))

    def features(self, item, total):
        name = item["name"].casefold()
        rect = item["rect"]
        useful = max((v for k, v in SAFE_WORDS.items() if k in name), default=0)
        kind = item["type"]
        area = max(1, rect.width() * rect.height())
        return [
            1.0,
            min(useful / 3.0, 1.0),
            float(kind in ("Button", "VisualButton")),
            float(kind in ("ListItem", "TreeItem", "DataItem")),
            min(area / 50000.0, 1.0),
            float(item.get("enabled", True)),
            min(total / 30.0, 1.0),
            float(bool(name) and "(unlabelled)" not in name),
            float(kind in ("Edit", "ComboBox", "Spinner", "NativeEdit", "NativeComboBox")),
            float(kind in ("TabItem", "MenuItem", "Hyperlink")),
        ]

    def predict(self, features):
        return self.sigmoid(sum(w * x for w, x in zip(self.weights, features)) + self.bias)

    def learn(self, features, reward):
        error = float(reward) - self.predict(features)
        rate = 0.08
        self.weights = [w + rate * error * x for w, x in zip(self.weights, features)]
        self.bias += rate * error
        self.save()


class VirtualCursor:
    """A visual-only cursor. Actions are sent to the target window, not the OS mouse."""
    def __init__(self, root):
        self.window = tk.Toplevel(root)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(bg="#ff00ff")
        self.window.attributes("-transparentcolor", "#ff00ff")
        self.canvas = tk.Canvas(self.window, width=24, height=32,
                                bg="#ff00ff", highlightthickness=0)
        self.canvas.pack()
        self.canvas.create_polygon(
            2, 2, 2, 27, 8, 21, 13, 31, 17, 29, 12, 19,
            21, 19, fill="white", outline="black", width=1
        )
        self.window.withdraw()
        self.hwnd = self.window.winfo_id()
        self.window.update_idletasks()
        self.hwnd = self.window.winfo_id()
        try:
            ex = win32gui.GetWindowLong(self.hwnd, win32con.GWL_EXSTYLE)
            win32gui.SetWindowLong(
                self.hwnd, win32con.GWL_EXSTYLE,
                ex | win32con.WS_EX_TRANSPARENT | win32con.WS_EX_LAYERED |
                win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE
            )
        except Exception:
            pass

    def move(self, x, y):
        self.window.geometry(f"+{int(x)}+{int(y)}")
        self.window.deiconify()
        self.window.lift()
        self.window.update_idletasks()
        try:
            win32gui.SetWindowPos(
                self.hwnd, win32con.HWND_TOPMOST, int(x), int(y), 24, 32,
                win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW
            )
        except Exception:
            pass

    def hide(self):
        self.window.withdraw()


class Clickbot:
    def __init__(self, root):
        self.root = root
        self.root.title("Clickbot")
        self.root.geometry("790x590")
        self.root.minsize(690, 500)
        self.root.configure(bg="#f3f4f6")
        self.controls = []
        self.windows = []
        self.target_hwnd = None
        self.target_window = None
        self.running = False
        self.computer_mode = False
        self.computer_stop_listener = None
        self.busy = False
        self.policy = NeuralPolicy()
        self.text_memory = WebTextMemory()
        self.last_page_learned = 0.0
        self.learn_texts_var = tk.BooleanVar(value=True)
        self.action_count = 0
        self.cursor = VirtualCursor(root)
        self.recording = False
        self.demo_events = []
        self.demo_keys_down = set()
        self.last_move_recorded = 0.0
        self.mouse_listener = None
        self.keyboard_listener = None
        self.demonstrations = self.load_demonstrations()

        style = ttk.Style()
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("TButton", padding=(10, 7))
        style.configure("Treeview", rowheight=26)

        header = tk.Frame(root, bg="#202938", padx=18, pady=14)
        header.pack(fill="x")
        tk.Label(header, text="Clickbot", font=("Arial", 21, "bold"),
                 fg="white", bg="#202938").pack(anchor="w")

        body = ttk.Frame(root, padding=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Target programme").pack(anchor="w")
        target_row = ttk.Frame(body)
        target_row.pack(fill="x", pady=(4, 10))
        self.target_choice = ttk.Combobox(target_row, state="readonly")
        self.target_choice.pack(side="left", fill="x", expand=True)
        self.target_choice.bind("<<ComboboxSelected>>", self.select_target)

        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=(0, 10))
        self.start_button = ttk.Button(actions, text="Start autonomous mode", command=self.start)
        self.start_button.pack(side="left")
        self.computer_button = ttk.Button(actions, text="Use my computer", command=self.start_computer)
        self.computer_button.pack(side="left", padx=7)
        self.stop_button = ttk.Button(actions, text="Stop", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=7)
        ttk.Button(actions, text="Scan now", command=self.scan).pack(side="left")
        self.record_button = ttk.Button(actions, text="Record demonstration", command=self.toggle_recording)
        self.record_button.pack(side="left", padx=7)
        ttk.Checkbutton(actions, text="Learn texts from programmes", variable=self.learn_texts_var).pack(side="left", padx=7)

        self.target_label = ttk.Label(body, text="Choose a target programme.")
        self.target_label.pack(anchor="w", pady=(0, 8))
        columns = ("control", "kind", "confidence", "state")
        self.table = ttk.Treeview(body, columns=columns, show="headings", height=12)
        for col, title, width in [
            ("control", "Detected control", 340), ("kind", "Type", 105),
            ("confidence", "Neural score", 105), ("state", "Status", 105)
        ]:
            self.table.heading(col, text=title)
            self.table.column(col, width=width, anchor="w")
        self.table.pack(fill="both", expand=True)

        self.status = tk.StringVar(value="Choose a programme, then start autonomous mode.")
        self.progress = tk.StringVar(value="Actions: 0 · Neural model: ready")
        footer = ttk.Frame(body)
        footer.pack(fill="x", pady=(10, 0))
        ttk.Label(footer, textvariable=self.status, wraplength=740).pack(anchor="w")
        ttk.Label(footer, textvariable=self.progress).pack(anchor="w", pady=(4, 0))

        self.refresh_windows()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.schedule_window_refresh()

    def schedule_window_refresh(self):
        self.root.after(1000, self._automatic_window_refresh)

    def _automatic_window_refresh(self):
        self.refresh_windows()
        if self.root.winfo_exists():
            self.schedule_window_refresh()

    def set_status(self, message):
        self.root.after(0, self.status.set, message)

    def refresh_windows(self):
        # Preserve the selected HWND, not merely its title (titles can repeat).
        previous_hwnd = self.target_hwnd
        if previous_hwnd is None:
            old_index = self.target_choice.current()
            if 0 <= old_index < len(self.windows):
                previous_hwnd = self.windows[old_index][1]

        windows = []
        own_hwnd = self.root.winfo_id()

        def collect(hwnd, _):
            try:
                title = win32gui.GetWindowText(hwnd).strip()
                if not win32gui.IsWindowVisible(hwnd) or not title:
                    return
                if title == APP_TITLE or hwnd == own_hwnd:
                    return
                if win32gui.GetWindow(hwnd, win32con.GW_OWNER):
                    return
                ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
                if ex_style & win32con.WS_EX_TOOLWINDOW:
                    return
                windows.append((title, hwnd))
            except Exception:
                pass

        win32gui.EnumWindows(collect, None)
        windows.sort(key=lambda item: (item[0].casefold(), item[1]))
        self.windows = windows
        self.target_choice["values"] = [
            f"{title}  [window {hwnd}]" for title, hwnd in windows
        ]

        selected_index = next(
            (i for i, (_, hwnd) in enumerate(windows) if hwnd == previous_hwnd),
            -1
        )
        if selected_index >= 0:
            self.target_choice.current(selected_index)
            try:
                self.target_window = Desktop(backend="uia").window(handle=previous_hwnd)
            except Exception:
                pass
        elif previous_hwnd is not None:
            self.target_choice.set("")
            self.target_hwnd = None
            self.target_window = None
            self.target_label.config(text="Your previous target has closed. Choose another programme.")
        elif windows:
            foreground = win32gui.GetForegroundWindow()
            index = next((i for i, item in enumerate(windows) if item[1] == foreground), 0)
            self.target_choice.current(index)
            self.select_target()
        else:
            self.target_choice.set("")
            self.target_label.config(text="No other open programmes were found.")

    def select_target(self, _event=None):
        index = self.target_choice.current()
        if index < 0 or index >= len(self.windows):
            return
        title, hwnd = self.windows[index]
        try:
            self.target_hwnd = hwnd
            self.target_window = Desktop(backend="uia").window(handle=hwnd)
            self.target_label.config(text=f"Target: {title}")
            self.status.set(f"Target selected: {title}. Start autonomous mode when ready.")
        except Exception as exc:
            self.status.set(f"Could not attach to programme: {exc}")

    def _program_identity(self, hwnd):
        try:
            import win32process
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            process = psutil.Process(pid)
            return process.exe().casefold(), process.name()
        except Exception:
            title = win32gui.GetWindowText(hwnd) if hwnd and win32gui.IsWindow(hwnd) else "Unknown programme"
            return "title:" + title.casefold(), title

    def load_demonstrations(self):
        try:
            data = json.loads(DEMO_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
            grouped = {}
            for recording in data if isinstance(data, list) else []:
                title = recording.get("window_title") or "Unknown programme"
                key = "title:" + title.casefold()
                grouped.setdefault(key, {"program_name": title, "recordings": []})
                grouped[key]["recordings"].append(recording)
            return grouped
        except (OSError, ValueError, TypeError):
            return {}

    def save_demonstrations(self):
        try:
            DEMO_PATH.parent.mkdir(parents=True, exist_ok=True)
            DEMO_PATH.write_text(json.dumps(self.demonstrations, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            self.set_status(f"Could not save demonstrations: {exc}")

    def _is_target_foreground(self):
        try:
            foreground = win32gui.GetForegroundWindow()
            return bool(self.target_hwnd and
                        win32gui.GetAncestor(foreground, win32con.GA_ROOT) == self.target_hwnd)
        except Exception:
            return False

    def learn_current_program_text(self, automatic=False):
        if not self.target_window or not self.target_hwnd:
            self.set_status("Choose a programme first.")
            return False
        try:
            _, process_name = self._program_identity(self.target_hwnd)
            title = win32gui.GetWindowText(self.target_hwnd).strip()
            pieces = []
            for element in self.target_window.descendants():
                try:
                    info = element.element_info
                    if not info.visible or getattr(info, "is_password", False):
                        continue
                    kind = (info.control_type or "").casefold()
                    if kind not in ("text", "document", "hyperlink", "button",
                                    "listitem", "tabitem", "menuitem", "group"):
                        continue
                    value = (info.name or "").strip()
                    if value and len(value) < 1200:
                        pieces.append(value)
                except Exception:
                    continue
            learned = self.text_memory.learn(title, process_name, " ".join(pieces))
            self.last_page_learned = time.monotonic()
            if learned:
                self.set_status(
                    f"Learned programme text from {title[:70]}. "
                    f"{len(self.text_memory.pages)} pages are saved locally."
                )
            elif not automatic:
                self.set_status("No readable programme text was available to learn.")
            return learned
        except Exception as exc:
            if not automatic:
                self.set_status(f"Could not learn programme text: {exc}")
            return False

    def _focused_field_is_password(self):
        try:
            focused = self.target_window.get_focus()
            return bool(focused.element_info.is_password)
        except Exception:
            return False

    def _visible_control_names(self):
        result = []
        for x in self.controls:
            if x.get("blocked"):
                continue
            r = x["rect"]
            access_key = ""
            accelerator = ""
            try:
                if x.get("element") is not None:
                    info = x["element"].element_info
                    access_key = getattr(info, "access_key", "") or ""
                    accelerator = getattr(info, "accelerator_key", "") or ""
            except Exception:
                pass
            result.append({"name": x["name"], "type": x["type"],
                           "left": int(r.left), "top": int(r.top),
                           "right": int(r.right), "bottom": int(r.bottom),
                           "access_key": access_key, "accelerator_key": accelerator})
        return result

    def toggle_recording(self):
        if self.recording:
            self.recording = False
            if self.mouse_listener:
                self.mouse_listener.stop()
                self.mouse_listener = None
            if self.keyboard_listener:
                self.keyboard_listener.stop()
                self.keyboard_listener = None
            # Learn which detected control the user intentionally chose.
            for event in self.demo_events:
                if event.get("kind") != "click":
                    continue
                for control in event.get("controls_before", []):
                    if (control["left"] <= event["x"] <= control["right"] and
                            control["top"] <= event["y"] <= control["bottom"]):
                        item = {"name": control["name"], "type": control["type"],
                                "rect": ScreenRect(control["left"], control["top"],
                                                   control["right"], control["bottom"]),
                                "enabled": True}
                        self.policy.learn(self.policy.features(item, len(event["controls_before"])), 1.0)
                        break
            if self.demo_events:
                program_key, program_name = self._program_identity(self.target_hwnd)
                group = self.demonstrations.setdefault(program_key, {"program_name": program_name, "recordings": []})
                group["program_name"] = program_name
                group.setdefault("recordings", []).append({
                    "window_title": win32gui.GetWindowText(self.target_hwnd) if self.target_hwnd else "",
                    "recorded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "events": self.demo_events[:]
                })
                self.save_demonstrations()
            count = len(self.demo_events)
            self.demo_events = []
            self.record_button.config(text="Record demonstration")
            self.status.set(f"Demonstration saved: {count} events. Clickbot can use it to learn.")
            return

        if not self.target_hwnd or not win32gui.IsWindow(self.target_hwnd):
            self.status.set("Choose an open target programme before recording.")
            return
        if self.running:
            self.status.set("Stop autonomous mode before recording a demonstration.")
            return
        try:
            self.controls = self.inspect_controls()
            self.root.after(0, self.populate)
        except Exception:
            self.controls = []
        self.demo_events = []
        self.demo_keys_down.clear()
        self.recording = True
        self.record_button.config(text="Stop recording")
        self.status.set("Recording clicks, cursor paths, shortcuts and typed text only in the selected programme. Do not enter passwords or private information.")
        self.mouse_listener = mouse.Listener(on_move=self._record_mouse_move,
                                             on_click=self._record_mouse_click)
        self.keyboard_listener = keyboard.Listener(on_press=self._record_key_press,
                                                    on_release=self._record_key_release)
        self.mouse_listener.start()
        self.keyboard_listener.start()

    def _record_mouse_move(self, x, y):
        if not self.recording or not self._is_target_foreground():
            return
        now = time.monotonic()
        if now - self.last_move_recorded < 0.08:
            return
        self.last_move_recorded = now
        self.demo_events.append({"kind": "cursor", "x": int(x), "y": int(y),
                                 "controls": self._visible_control_names()})

    def _record_mouse_click(self, x, y, button, pressed):
        if not self.recording or not self._is_target_foreground() or not pressed:
            return
        self.demo_events.append({
            "kind": "click", "x": int(x), "y": int(y),
            "button": str(button), "controls_before": self._visible_control_names()
        })
        threading.Timer(0.7, self._record_after_click).start()

    def _record_after_click(self):
        if self.recording and self._is_target_foreground():
            try:
                self.controls = self.inspect_controls()
            except Exception:
                pass
            self.demo_events.append({
                "kind": "after_click", "controls_after": self._visible_control_names()
            })

    def _record_key_press(self, key):
        if not self.recording or not self._is_target_foreground():
            return
        try:
            key_name = key.char if key.char else str(key).replace("Key.", "")
        except AttributeError:
            key_name = str(key).replace("Key.", "")
        self.demo_keys_down.add(key_name.casefold())
        modifiers = [k for k in self.demo_keys_down
                     if k in ("ctrl", "ctrl_l", "ctrl_r", "alt", "alt_l", "alt_r",
                              "shift", "shift_l", "shift_r", "cmd", "cmd_l", "cmd_r")]
        if modifiers and key_name.casefold() not in modifiers:
            self.demo_events.append({
                "kind": "shortcut", "keys": sorted(modifiers + [key_name.casefold()]),
                "controls": self._visible_control_names()
            })
        elif not modifiers and len(key_name) == 1 and not self._focused_field_is_password():
            self.demo_events.append({"kind": "text", "value": key_name})
        elif key_name in ("enter", "tab", "esc", "backspace", "delete", "space"):
            self.demo_events.append({"kind": "key", "key": key_name})

    def _record_key_release(self, key):
        try:
            key_name = key.char if key.char else str(key).replace("Key.", "")
            self.demo_keys_down.discard(key_name.casefold())
        except AttributeError:
            self.demo_keys_down.discard(str(key).replace("Key.", "").casefold())

    def inspect_controls(self):
        found = []
        seen = set()
        try:
            # UI Automation is the preferred route because it also finds
            # controls inside browsers and modern desktop applications.
            for element in self.target_window.descendants():
                try:
                    info = element.element_info
                    if not info.visible or not info.enabled:
                        continue
                    kind = info.control_type or "Control"
                    if kind not in INTERACTIVE_TYPES and kind not in ("Spinner",):
                        continue
                    rect = element.rectangle()
                    if rect.width() < 5 or rect.height() < 5:
                        continue

                    # Do not discard Edit/ComboBox controls merely because
                    # their top edge is close to the window's client-area top.
                    if kind not in ("Edit", "ComboBox", "Spinner"):
                        win_left, win_top, win_right, win_bottom = win32gui.GetWindowRect(self.target_hwnd)
                        title_height = max(28, win32api.GetSystemMetrics(win32con.SM_CYCAPTION) + 8)
                        if rect.top < win_top + title_height:
                            continue

                    name = (info.name or "").strip() or f"{kind} (unlabelled)"
                    lowered = name.casefold()
                    blocked = any(word in lowered for word in BLOCKED_WORDS)
                    if any(word in lowered for word in (
                        "minimise", "minimize", "maximise", "maximize", "restore",
                        "close window", "system menu", "title bar"
                    )):
                        blocked = True

                    key = (kind, rect.left, rect.top, rect.right, rect.bottom)
                    if key in seen:
                        continue
                    seen.add(key)
                    found.append({
                        "element": element, "hwnd": None, "name": name,
                        "type": kind, "rect": rect, "blocked": blocked,
                        "enabled": info.enabled
                    })
                except Exception:
                    continue
        except Exception as exc:
            self.set_status(f"UI Automation scan issue: {exc}")

        # Fallback: some older Windows applications expose real EDIT controls
        # as child HWNDs but omit them from the UI Automation tree.
        try:
            native_classes = {
                "edit", "richedit", "richedit20a", "richedit20w",
                "richedit50w", "richeditd2dpt", "combobox", "comboboxex32"
            }

            def collect_native(hwnd, _):
                try:
                    if not win32gui.IsWindowVisible(hwnd) or not win32gui.IsWindowEnabled(hwnd):
                        return
                    class_name = win32gui.GetClassName(hwnd)
                    lowered_class = class_name.casefold()
                    if (lowered_class not in native_classes and
                            not lowered_class.startswith((
                                "windowsforms10.edit", "windowsforms10.combobox", "richedit"
                            ))):
                        return
                    rect = win32gui.GetWindowRect(hwnd)
                    if rect[2] - rect[0] < 8 or rect[3] - rect[1] < 8:
                        return
                    kind = "NativeComboBox" if "combo" in lowered_class else "NativeEdit"
                    key = (kind, *rect)
                    if key in seen:
                        return
                    seen.add(key)
                    name = win32gui.GetWindowText(hwnd).strip()
                    if not name:
                        name = "Unlabelled text input" if kind == "NativeEdit" else "Unlabelled combo box"
                    found.append({
                        "element": None, "hwnd": hwnd, "name": name,
                        "type": kind,
                        "rect": ScreenRect(*rect), "blocked": False,
                        "enabled": True
                    })
                except Exception:
                    pass

            win32gui.EnumChildWindows(self.target_hwnd, collect_native, None)
        except Exception:
            pass

        # Custom-rendered interfaces may expose neither UIA controls nor
        # native child HWNDs, so retain the visual-button fallback.
        if len(found) < 3:
            found.extend(self.inspect_visual_buttons())
        return found

    def inspect_visual_buttons(self):
        visual = []
        try:
            if not self.target_hwnd or not win32gui.IsWindow(self.target_hwnd):
                return visual
            # Scan only the client area. The title bar contains minimise,
            # maximise and close controls, which are never task buttons.
            client_left, client_top, client_right, client_bottom = win32gui.GetClientRect(self.target_hwnd)
            origin_x, origin_y = win32gui.ClientToScreen(self.target_hwnd, (0, 0))
            left, top = origin_x, origin_y
            right, bottom = origin_x + client_right, origin_y + client_bottom
            if right - left < 100 or bottom - top < 100:
                return visual
            screenshot = ImageGrab.grab(bbox=(left, top, right, bottom)).convert("RGB")
            image = cv2.cvtColor(np.asarray(screenshot), cv2.COLOR_RGB2GRAY)
            blurred = cv2.GaussianBlur(image, (5, 5), 0)
            edges = cv2.Canny(blurred, 45, 135)
            contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
            candidates = []
            for contour in contours:
                perimeter = cv2.arcLength(contour, True)
                polygon = cv2.approxPolyDP(contour, 0.035 * perimeter, True)
                if len(polygon) != 4 or not cv2.isContourConvex(polygon):
                    continue
                x, y, w, h = cv2.boundingRect(polygon)
                if w < 38 or h < 19 or w > 420 or h > 115:
                    continue
                ratio = w / float(h)
                if ratio < 1.05 or ratio > 8.0 or cv2.contourArea(contour) < 500:
                    continue
                candidates.append((x, y, w, h))

            candidates.sort(key=lambda item: item[2] * item[3], reverse=True)
            accepted = []
            for x, y, w, h in candidates:
                cx, cy = x + w / 2, y + h / 2
                if any(ax <= cx <= ax + aw and ay <= cy <= ay + ah
                       for ax, ay, aw, ah in accepted):
                    continue
                accepted.append((x, y, w, h))
                visual.append({
                    "element": None,
                    "name": f"Visual button candidate {len(visual) + 1}",
                    "type": "VisualButton",
                    "rect": ScreenRect(left + x, top + y, left + x + w, top + y + h),
                    "blocked": False,
                    "enabled": True,
                })
                if len(visual) >= 30:
                    break
        except Exception as exc:
            self.set_status(f"Visual scan unavailable: {exc}")
        return visual

    def rank_controls(self):
        ranked = []
        for item in self.controls:
            if item["blocked"]:
                continue
            features = self.policy.features(item, len(self.controls))
            score = self.policy.predict(features)
            ranked.append((score, item, features))
        ranked.sort(key=lambda entry: entry[0], reverse=True)
        return ranked

    def populate(self):
        for row in self.table.get_children():
            self.table.delete(row)
        for score, item, _ in self.rank_controls()[:100]:
            self.table.insert("", "end", values=(
                item["name"], item["type"], f"{score:.2f}",
                "Restricted" if item["blocked"] else "Available"
            ))

    def scan(self):
        if self.busy or self.running:
            return
        if not self.target_window:
            self.status.set("Choose a target programme first.")
            return
        self.busy = True
        if self.learn_texts_var.get():
            self.learn_current_program_text(automatic=True)
        self.status.set("Inspecting target programme…")
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self):
        self.controls = self.inspect_controls()
        input_count = sum(
            item["type"] in ("Edit", "NativeEdit", "ComboBox", "NativeComboBox", "Spinner")
            for item in self.controls
        )
        self.root.after(0, self.populate)
        self.busy = False
        self.set_status(
            f"Found {len(self.controls)} controls, including {input_count} text or combo-box inputs."
        )

    def signature(self):
        controls = ()
        try:
            controls = tuple(sorted(
                (e.element_info.control_type, e.element_info.name)
                for e in self.target_window.descendants()
                if e.element_info.visible
            ))
        except Exception:
            pass
        # Custom engines have no UIA tree, so compare a compact screenshot
        # fingerprint to notice screen changes after a visual click.
        visual_hash = ""
        try:
            left, top, right, bottom = win32gui.GetWindowRect(self.target_hwnd)
            shot = ImageGrab.grab(bbox=(left, top, right, bottom)).convert("L")
            tiny = shot.resize((32, 32))
            visual_hash = hashlib.sha1(tiny.tobytes()).hexdigest()
        except Exception:
            pass
        return controls, visual_hash

    def start_computer(self):
        """Start the agent across visible desktop applications; Esc stops it."""
        if self.running:
            return
        self.computer_mode = True
        self.running = True
        self.start_button.config(state="disabled")
        self.computer_button.config(state="disabled")
        self.stop_button.config(state="normal")
        self.status.set("Clickbot is exploring the Windows desktop. It can use Windows keyboard shortcuts. Press Esc to stop.")
        self.computer_stop_listener = keyboard.Listener(
            on_press=self._computer_key_pressed
        )
        self.computer_stop_listener.start()
        threading.Thread(target=self.agent_loop, daemon=True).start()

    def _computer_key_pressed(self, key):
        if key == keyboard.Key.esc and self.computer_mode:
            self.root.after(0, self.stop)
            return False

    def press_global_shortcut(self, *keys):
        """Send a real system-wide Windows shortcut, independently of the selected app."""
        key_map = {
            "win": win32con.VK_LWIN,
            "ctrl": win32con.VK_CONTROL,
            "alt": win32con.VK_MENU,
            "shift": win32con.VK_SHIFT,
            "enter": win32con.VK_RETURN,
            "esc": win32con.VK_ESCAPE,
            "r": ord("R"),
            "e": ord("E"),
            "d": ord("D"),
            "tab": win32con.VK_TAB,
        }
        codes = [key_map[k.casefold()] for k in keys if k.casefold() in key_map]
        if len(codes) != len(keys) or not codes:
            return False
        try:
            for code in codes:
                win32api.keybd_event(code, 0, 0, 0)
                time.sleep(0.045)
            for code in reversed(codes):
                win32api.keybd_event(code, 0, win32con.KEYEVENTF_KEYUP, 0)
                time.sleep(0.025)
            return True
        except Exception as exc:
            self.set_status(f"Keyboard shortcut failed: {exc}")
            return False

    def _desktop_shortcuts(self):
        """Find installed shortcut targets without assuming one launcher is always best."""
        folders = [
            Path.home() / "Desktop",
            Path(os.environ.get("PUBLIC", "C:/Users/Public")) / "Desktop",
            Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
            Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
        ]
        shortcuts = {}
        boring = {"uninstall", "readme", "help", "website", "manual", "license"}
        entertaining = {"paint", "photos", "media", "movie", "music", "game", "games",
                        "camera", "browser", "edge", "chrome", "firefox", "notepad",
                        "calculator", "word", "powerpoint", "explorer"}
        for folder in folders:
            try:
                for path in folder.rglob("*.lnk"):
                    if not path.is_file():
                        continue
                    label = path.stem.strip()
                    if not label or label.casefold() in boring:
                        continue
                    words = set(label.casefold().replace("-", " ").split())
                    score = 1.0 + 2.0 * len(words & entertaining)
                    if words & boring:
                        score -= 5.0
                    shortcuts[str(path)] = (max(0.1, score), label)
            except (OSError, PermissionError):
                continue
        ranked = sorted(shortcuts.items(), key=lambda pair: pair[1][0], reverse=True)
        if not ranked:
            return []
        top_score = ranked[0][1][0]
        top = [entry for entry in ranked if entry[1][0] >= top_score * 0.65]
        return random.sample(top, min(5, len(top)))

    def _paste_run_target(self, shortcut_path):
        """Use the real Windows Run dialog, pasting a discovered shortcut path."""
        try:
            import win32clipboard
            old_clipboard = None
            self.press_global_shortcut("win", "r")
            time.sleep(0.8)
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    old_clipboard = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardText('"' + shortcut_path + '"')
            finally:
                win32clipboard.CloseClipboard()
            self.press_global_shortcut("ctrl", "v")
            time.sleep(0.2)
            self.press_global_shortcut("enter")
            time.sleep(0.15)
            if old_clipboard is not None:
                win32clipboard.OpenClipboard()
                try:
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardText(old_clipboard)
                finally:
                    win32clipboard.CloseClipboard()
            return True
        except Exception as exc:
            self.set_status(f"Could not use the Run dialog: {exc}")
            return False

    def _click_desktop_program(self):
        """Choose a visible desktop icon through Windows accessibility controls."""
        for hwnd in (win32gui.FindWindow("Progman", None),):
            if not hwnd:
                continue
            try:
                window = Desktop(backend="uia").window(handle=hwnd)
                candidates = []
                for element in window.descendants():
                    info = element.element_info
                    if not info.visible or not info.enabled:
                        continue
                    if info.control_type not in ("ListItem", "DataItem", "Button"):
                        continue
                    label = (info.name or "").strip()
                    if not label:
                        continue
                    rect = element.rectangle()
                    if rect.width() < 12 or rect.height() < 12:
                        continue
                    score = 1.0 + sum(word in label.casefold()
                                     for word in ("paint", "photos", "browser", "game",
                                                  "movie", "music", "notepad", "calculator"))
                    candidates.append((score, element, label, rect))
                if candidates:
                    high = max(x[0] for x in candidates)
                    pool = [x for x in candidates if x[0] >= high]
                    _, element, label, rect = random.choice(pool)
                    self.cursor.move((rect.left + rect.right) // 2,
                                     (rect.top + rect.bottom) // 2)
                    element.invoke()
                    self.set_status(f'Clickbot opened desktop shortcut "{label}".')
                    return True
            except Exception:
                continue
        return False

    def _click_taskbar_start(self):
        """Click the taskbar's Start button when Windows exposes it."""
        hwnd = win32gui.FindWindow("Shell_TrayWnd", None)
        if not hwnd:
            return False
        try:
            window = Desktop(backend="uia").window(handle=hwnd)
            buttons = []
            for element in window.descendants():
                info = element.element_info
                label = (info.name or "").casefold()
                if info.visible and info.enabled and info.control_type in ("Button", "MenuItem") and "start" in label:
                    buttons.append(element)
            if buttons:
                random.choice(buttons).invoke()
                self.set_status("Clickbot clicked the taskbar Start button.")
                return True
        except Exception:
            pass
        return False

    def _click_windows_icon(self):
        """Click an accessibility-exposed Windows logo control on the taskbar."""
        hwnd = win32gui.FindWindow("Shell_TrayWnd", None)
        if not hwnd:
            return False
        try:
            window = Desktop(backend="uia").window(handle=hwnd)
            icons = []
            for element in window.descendants():
                info = element.element_info
                label = (info.name or "").casefold()
                if info.visible and info.enabled and info.control_type in ("Button", "MenuItem") and "windows" in label:
                    icons.append(element)
            if icons:
                random.choice(icons).invoke()
                self.set_status("Clickbot clicked the Windows icon.")
                return True
        except Exception:
            pass
        return False

    def _launch_desktop_app(self):
        """Randomly choose a real Windows launch route instead of always opening Start."""
        routes = ["desktop", "start", "windows_icon", "run"]
        random.shuffle(routes)
        shortcuts = self._desktop_shortcuts()
        for route in routes:
            if not self.running:
                return False
            if route == "desktop" and self._click_desktop_program():
                return True
            if route == "start" and self._click_taskbar_start():
                return True
            if route == "windows_icon" and self._click_windows_icon():
                return True
            if route == "run" and shortcuts:
                chosen = random.choice(shortcuts)
                if self._paste_run_target(chosen[0]):
                    self.set_status(f'Clickbot launched "{chosen[1][1]}" using Win+R.')
                    return True
        self.set_status("No launch route was available. Scanning the desktop again…")
        return False

    def _should_submit_input(self, item):
        label = (item.get("name") or "").casefold()
        return any(word in label for word in ("search", "query", "url", "web address", "address bar"))

    def _compose_input_text(self, item):
        """Compose a fresh, field-aware input; never recycle unrelated page text."""
        label = (item.get("name") or "").casefold()
        title = ""
        try:
            title = win32gui.GetWindowText(self.target_hwnd).casefold()
        except Exception:
            pass
        context = label + " " + title
        if any(word in context for word in ("password", "passcode", "verification", "one-time code")):
            return ""
        if any(word in context for word in ("email", "e-mail", "username", "user name", "account")):
            return ""
        if any(word in context for word in ("url", "web address", "address bar")):
            return random.choice(["https://www.wikipedia.org", "https://www.nasa.gov",
                                  "https://www.bbc.co.uk"])
        if any(word in context for word in ("search", "query", "find", "look up")):
            topics = [
                "interesting facts about space exploration",
                "how animation is made",
                "the history of computer games",
                "surprising facts about the natural world",
                "how old operating systems worked",
                "interesting science discoveries",
            ]
            return random.choice(topics)
        if any(word in context for word in ("message", "comment", "chat", "say something")):
            return random.choice([
                "What is something interesting to explore today?",
                "I wonder how this works.",
                "Tell me something surprising about this topic.",
            ])
        if any(word in context for word in ("name", "title")):
            return random.choice(["A curious project", "Something interesting", "New idea"])
        return ""

    def inspect_computer_controls(self):
        """Inspect the desktop and open application windows without a chosen target."""
        original_hwnd, original_window = self.target_hwnd, self.target_window
        combined = []
        own_hwnd = self.root.winfo_id()
        try:
            candidates = []
            foreground = win32gui.GetForegroundWindow()

            def collect(hwnd, _):
                try:
                    if hwnd == own_hwnd or not win32gui.IsWindowVisible(hwnd):
                        return
                    title = win32gui.GetWindowText(hwnd).strip()
                    class_name = win32gui.GetClassName(hwnd)
                    # Include shell surfaces (desktop/taskbar) even when they
                    # have no caption. Exclude Clickbot's own window and tooltips.
                    shell_surface = class_name in (
                        "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"
                    )
                    if not title and not shell_surface:
                        return
                    if win32gui.GetWindow(hwnd, win32con.GW_OWNER):
                        return
                    ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
                    if ex_style & win32con.WS_EX_TOOLWINDOW:
                        return
                    candidates.append(hwnd)
                except Exception:
                    pass

            win32gui.EnumWindows(collect, None)
            # Scan the currently active app first, then the rest of the desktop.
            candidates.sort(key=lambda hwnd: (hwnd != foreground, hwnd))
            for hwnd in candidates:
                if not self.running:
                    break
                try:
                    self.target_hwnd = hwnd
                    self.target_window = Desktop(backend="uia").window(handle=hwnd)
                    controls = self.inspect_controls()
                    for item in controls:
                        item["_target_hwnd"] = hwnd
                        item["_target_window"] = self.target_window
                        combined.append(item)
                except Exception:
                    continue
        finally:
            self.target_hwnd, self.target_window = original_hwnd, original_window
        return combined

    def start(self):
        if self.running:
            return
        self.computer_mode = False
        if not self.target_window:
            self.status.set("Choose a target programme first.")
            return
        self.running = True
        self.start_button.config(state="disabled")
        self.computer_button.config(state="disabled")
        self.stop_button.config(state="normal")
        self.status.set("Autonomous mode running. The on-screen Clickbot cursor shows each action. Click Stop at any time.")
        threading.Thread(target=self.agent_loop, daemon=True).start()

    def stop(self):
        self.running = False
        self.computer_mode = False
        if self.computer_stop_listener:
            try:
                self.computer_stop_listener.stop()
            except Exception:
                pass
            self.computer_stop_listener = None
        self.cursor.hide()
        self.start_button.config(state="normal")
        self.computer_button.config(state="normal")
        self.stop_button.config(state="disabled")
        self.status.set("Autonomous mode stopped.")

    def _post_virtual_mouse(self, hwnd, x, y, message, flags=0):
        """Send a mouse message to a window without moving the OS cursor."""
        if not hwnd or not win32gui.IsWindow(hwnd):
            return False
        child = win32gui.WindowFromPoint((int(x), int(y)))
        try:
            if not child or win32gui.GetAncestor(child, win32con.GA_ROOT) != hwnd:
                child = hwnd
            point = win32gui.ScreenToClient(child, (int(x), int(y)))
            packed = win32api.MAKELONG(point[0], point[1])
            win32gui.PostMessage(child, message, flags, packed)
            return True
        except Exception:
            point = win32gui.ScreenToClient(hwnd, (int(x), int(y)))
            packed = win32api.MAKELONG(point[0], point[1])
            win32gui.PostMessage(hwnd, message, flags, packed)
            return True

    def activate(self, item):
        if self.computer_mode:
            hwnd = item.get("_target_hwnd") or self.target_hwnd
            if not hwnd or not win32gui.IsWindow(hwnd):
                return "window unavailable"
            self.target_hwnd = hwnd
            self.target_window = item.get("_target_window") or self.target_window
            rect = item["rect"]
            x = (rect.left + rect.right) // 2
            y = (rect.top + rect.bottom) // 2
            try:
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass

            kind = item["type"]
            element = item.get("element")
            # Prefer accessibility actions where available. They operate on the
            # target control directly and never reposition the physical cursor.
            if element is not None:
                try:
                    if kind in ("Button", "Hyperlink", "MenuItem", "TabItem", "SplitButton"):
                        element.invoke()
                        return "virtual-cursor invoke"
                    if kind in ("CheckBox", "RadioButton"):
                        try:
                            element.toggle()
                        except Exception:
                            element.select()
                        return "virtual-cursor toggle"
                    if kind in ("ListItem", "TreeItem", "DataItem"):
                        try:
                            element.select()
                        except Exception:
                            element.invoke()
                        return "virtual-cursor select"
                    if kind == "Edit":
                        element.set_focus()
                        suggestion = ""
                        if not self._focused_field_is_password():
                            try:
                                current = element.get_value()
                            except Exception:
                                current = ""
                            if not current:
                                suggestion = self._compose_input_text(item)
                                if suggestion:
                                    element.set_edit_text(suggestion)
                        if suggestion and self._should_submit_input(item):
                            self.press_enter_on_input(element=element)
                        return "virtual-cursor input"
                    if kind == "ComboBox":
                        element.set_focus()
                        self.press_enter_on_input(element=element)
                        return "virtual-cursor combo-box"
                except Exception:
                    # Some custom controls expose incomplete UI Automation
                    # patterns; fall back to window messages below.
                    pass

            if kind in ("NativeEdit", "NativeComboBox"):
                control_hwnd = item.get("hwnd")
                if control_hwnd and win32gui.IsWindow(control_hwnd):
                    try:
                        win32gui.SetFocus(control_hwnd)
                        if kind == "NativeComboBox":
                            win32gui.SendMessage(control_hwnd, win32con.CB_SHOWDROPDOWN, 1, 0)
                            self.press_enter_on_input(hwnd=control_hwnd)
                            return "virtual-cursor combo-box"
                        suggestion = ""
                        if not self._focused_field_is_password():
                            current = win32gui.GetWindowText(control_hwnd)
                            if not current and not self._focused_field_is_password():
                                suggestion = self._compose_input_text(item)
                                if suggestion:
                                    win32gui.SendMessage(control_hwnd, win32con.WM_SETTEXT, 0, suggestion)
                        if suggestion and self._should_submit_input(item):
                            self.press_enter_on_input(hwnd=control_hwnd)
                        return "virtual-cursor input"
                    except Exception:
                        pass

            self._post_virtual_mouse(hwnd, x, y, win32con.WM_MOUSEMOVE)
            self._post_virtual_mouse(hwnd, x, y, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON)
            time.sleep(0.04)
            self._post_virtual_mouse(hwnd, x, y, win32con.WM_LBUTTONUP)
            return "virtual-cursor click"

        element = item["element"]
        kind = item["type"]
        if kind in ("NativeEdit", "NativeComboBox"):
            hwnd = item.get("hwnd")
            if not hwnd or not win32gui.IsWindow(hwnd):
                return "input unavailable"
            win32gui.SetFocus(hwnd)
            if kind == "NativeComboBox":
                win32gui.SendMessage(hwnd, win32con.CB_SHOWDROPDOWN, 1, 0)
                self.press_enter_on_input(hwnd=hwnd)
                return "pressed Enter in combo box"
            suggestion = ""
            if not self._focused_field_is_password():
                current = win32gui.GetWindowText(hwnd)
                if not current and not self._focused_field_is_password():
                    suggestion = self._compose_input_text(item)
                    if suggestion:
                        win32gui.SendMessage(hwnd, win32con.WM_SETTEXT, 0, suggestion)
            if suggestion and self._should_submit_input(item):
                self.press_enter_on_input(hwnd=hwnd)
            return "filled input"
        if kind == "VisualButton":
            rect = item["rect"]
            x = (rect.left + rect.right) // 2
            y = (rect.top + rect.bottom) // 2
            self.cursor.move(x, y)
            child = win32gui.WindowFromPoint((x, y))
            if not child or win32gui.GetAncestor(child, win32con.GA_ROOT) != self.target_hwnd:
                child = self.target_hwnd
            point = win32gui.ScreenToClient(child, (x, y))
            packed = win32api.MAKELONG(point[0], point[1])
            win32gui.PostMessage(child, win32con.WM_MOUSEMOVE, 0, packed)
            win32gui.PostMessage(child, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, packed)
            win32gui.PostMessage(child, win32con.WM_LBUTTONUP, 0, packed)
            return "visual click"
        # UI Automation patterns invoke controls without moving the physical mouse.
        if kind in ("Button", "Hyperlink", "MenuItem", "TabItem", "SplitButton"):
            element.invoke()
            return "invoked"
        if kind in ("CheckBox", "RadioButton"):
            try:
                element.toggle()
                return "toggled"
            except Exception:
                element.select()
                return "selected"
        if kind in ("ListItem", "TreeItem", "DataItem"):
            try:
                element.select()
                return "selected"
            except Exception:
                element.invoke()
                return "invoked"
        if kind == "ComboBox":
            element.set_focus()
            self.press_enter_on_input(element=element)
            return "pressed Enter in combo box"
        if kind == "List":
            element.set_focus()
            self.post_key(win32con.VK_SPACE)
            return "keyboard"
        if kind == "Edit":
            element.set_focus()
            suggestion = ""
            if not self._focused_field_is_password():
                try:
                    current = element.get_value()
                except Exception:
                    current = ""
                if not current:
                    suggestion = self.text_memory.suggest_for_field(item.get("name", ""))
                    if suggestion:
                        element.set_edit_text(suggestion)
            if suggestion and self._should_submit_input(item):
                self.press_enter_on_input(element=element)
            return "filled input"
        element.set_focus()
        self.post_key(win32con.VK_RETURN)
        return "keyboard"

    def press_enter_on_input(self, element=None, hwnd=None):
        """Send Enter directly to the detected input Clickbot has focused."""
        if hwnd:
            win32gui.PostMessage(hwnd, win32con.WM_KEYDOWN, win32con.VK_RETURN, 0)
            win32gui.PostMessage(hwnd, win32con.WM_KEYUP, win32con.VK_RETURN, 0)
            return
        if element is not None:
            element.type_keys("{ENTER}", set_foreground=False)

    def post_key(self, key, modifiers=()):
        hwnd = self.target_hwnd
        for modifier in modifiers:
            win32gui.PostMessage(hwnd, win32con.WM_KEYDOWN, modifier, 0)
        win32gui.PostMessage(hwnd, win32con.WM_KEYDOWN, key, 0)
        win32gui.PostMessage(hwnd, win32con.WM_KEYUP, key, 0)
        for modifier in reversed(modifiers):
            win32gui.PostMessage(hwnd, win32con.WM_KEYUP, modifier, 0)

    def virtual_drag(self, source, target):
        a, b = source["rect"], target["rect"]
        sx, sy = (a.left + a.right) // 2, (a.top + a.bottom) // 2
        tx, ty = (b.left + b.right) // 2, (b.top + b.bottom) // 2
        if self.computer_mode:
            hwnd = source.get("_target_hwnd") or self.target_hwnd
            try:
                if not hwnd or not win32gui.IsWindow(hwnd):
                    return False
                try:
                    win32gui.SetForegroundWindow(hwnd)
                except Exception:
                    pass
                self.cursor.move(sx, sy)
                self._post_virtual_mouse(hwnd, sx, sy, win32con.WM_MOUSEMOVE)
                self._post_virtual_mouse(hwnd, sx, sy, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON)
                steps = 12
                for step in range(1, steps + 1):
                    x = sx + (tx - sx) * step // steps
                    y = sy + (ty - sy) * step // steps
                    self.cursor.move(x, y)
                    self._post_virtual_mouse(hwnd, x, y, win32con.WM_MOUSEMOVE, win32con.MK_LBUTTON)
                    time.sleep(0.025)
                self._post_virtual_mouse(hwnd, tx, ty, win32con.WM_LBUTTONUP)
                self.set_status(f'Virtual-cursor drag: "{source["name"]}" to "{target["name"]}".')
                return True
            except Exception:
                try:
                    self._post_virtual_mouse(hwnd, tx, ty, win32con.WM_LBUTTONUP)
                except Exception:
                    pass
                return False

        self.cursor.move(sx, sy)
        time.sleep(0.25)
        self.cursor.move(tx, ty)
        try:
            for x, y, msg in [
                (sx, sy, win32con.WM_LBUTTONDOWN),
                (tx, ty, win32con.WM_MOUSEMOVE),
                (tx, ty, win32con.WM_LBUTTONUP),
            ]:
                child = win32gui.WindowFromPoint((x, y))
                root_owner = win32gui.GetAncestor(child, win32con.GA_ROOT)
                if root_owner != self.target_hwnd:
                    child = self.target_hwnd
                point = win32gui.ScreenToClient(child, (x, y))
                packed = win32api.MAKELONG(point[0], point[1])
                win32gui.PostMessage(child, msg,
                                     win32con.MK_LBUTTON if msg == win32con.WM_MOUSEMOVE else 0,
                                     packed)
            self.set_status(f'Drag gesture: "{source["name"]}" to "{target["name"]}".')
            return True
        except Exception:
            return False
        finally:
            time.sleep(0.35)
            self.cursor.hide()

    def agent_loop(self):
        idle = 0
        while self.running:
            try:
                if self.computer_mode:
                    self.controls = self.inspect_computer_controls()
                else:
                    if not win32gui.IsWindow(self.target_hwnd):
                        self.set_status("Target programme closed. Stopping.")
                        break
                    if self.learn_texts_var.get() and time.monotonic() - self.last_page_learned > 15:
                        self.learn_current_program_text(automatic=True)
                    self.controls = self.inspect_controls()
                ranked = self.rank_controls()
                self.root.after(0, self.populate)
                if not ranked:
                    idle += 1
                    if self.computer_mode:
                        # Computer mode must recover instead of terminating just
                        # because no app/control is currently exposed to UIA.
                        if idle == 1:
                            self.set_status("Scanning the Windows desktop for usable controls…")
                        if idle == 2:
                            self._launch_desktop_app()
                        time.sleep(2.0)
                        continue
                    self.set_status("No safe actions found. Waiting for the programme…")
                    if idle >= 4:
                        break
                    time.sleep(1.5)
                    continue

                # Explore randomly among the strongest candidates; learned scores bias the draw.
                pool = ranked[:min(5, len(ranked))]
                weights = [max(0.05, score) ** 2 for score, _, _ in pool]
                chosen_index = random.choices(range(len(pool)), weights=weights, k=1)[0]
                score, item, features = pool[chosen_index]
                if self.computer_mode:
                    self.target_hwnd = item.get("_target_hwnd")
                    self.target_window = item.get("_target_window")
                before = self.signature()
                try:
                    if self.computer_mode:
                        win32gui.SetForegroundWindow(self.target_hwnd)
                    else:
                        self.target_window.set_focus()
                    self.cursor.move((item["rect"].left + item["rect"].right) // 2,
                                     (item["rect"].top + item["rect"].bottom) // 2)
                    action = self.activate(item)
                    self.action_count += 1
                    self.set_status(f'Autonomous {action}: "{item["name"]}" · neural score {score:.2f}')
                except Exception as exc:
                    self.policy.learn(features, 0.0)
                    self.set_status(f'Could not use "{item["name"]}": {exc}')
                    self.cursor.hide()
                    time.sleep(1)
                    continue
                time.sleep(1.2)
                after = self.signature()
                changed = before != after
                self.policy.learn(features, 1.0 if changed else 0.0)
                self.root.after(0, self.progress.set,
                    f"Actions: {self.action_count} · Last: {item['name']} · "
                    f"Learned: {'interface changed' if changed else 'no visible change'}")

                # Drag is attempted only on list-like controls after a no-change action.
                if self.running and not changed:
                    items = [x for x in self.controls
                             if x["type"] in ("ListItem", "TreeItem", "DataItem")
                             and not x["blocked"]]
                    if len(items) >= 2:
                        items.sort(key=lambda x: (x["rect"].top, x["rect"].left))
                        self.virtual_drag(items[0], items[1])
                idle = idle + 1 if not changed else 0
                if idle >= 5:
                    self.set_status("No progress detected. Pausing autonomously.")
                    break
                time.sleep(0.9)
            except Exception as exc:
                self.set_status(f"Agent paused after an error: {exc}")
                break
        self.root.after(0, self.stop)

    def close(self):
        self.running = False
        self.computer_mode = False
        if self.computer_stop_listener:
            self.computer_stop_listener.stop()
            self.computer_stop_listener = None
        if self.recording:
            self.toggle_recording()
        self.cursor.hide()
        self.root.destroy()


def main():
    root = tk.Tk()
    Clickbot(root)
    root.mainloop()


if __name__ == "__main__":
    main()