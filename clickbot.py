import json
import math
import random
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox

import pyautogui
import win32gui
from pywinauto import Desktop

APP_TITLE = "Clickbot"
MODEL_PATH = Path.home() / ".clickbot" / "action_model.json"
SAFE_WORDS = {
    "continue": 3.0, "next": 2.8, "ok": 2.2, "open": 2.0,
    "save": 1.8, "apply": 1.6, "done": 1.5, "finish": 1.5,
    "start": 1.3, "search": 1.0, "browse": 0.8, "back": 0.4,
}
BLOCKED_WORDS = {
    "delete", "remove", "erase", "format", "uninstall", "purchase",
    "buy", "pay", "send", "publish", "post", "submit", "transfer",
    "shutdown", "restart", "overwrite", "reset", "factory"
}
INTERACTIVE_TYPES = {
    "Button", "Hyperlink", "MenuItem", "TabItem", "CheckBox",
    "RadioButton", "SplitButton", "ListItem", "TreeItem", "DataItem"
}


class TinyNeuralPolicy:
    """Small online-trained neural scorer; no external ML runtime required."""
    def __init__(self):
        self.weights = [0.15, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1]
        self.bias = 0.0
        self.load()

    def load(self):
        try:
            data = json.loads(MODEL_PATH.read_text(encoding="utf-8"))
            self.weights = data["weights"]
            self.bias = data["bias"]
        except (OSError, ValueError, KeyError, TypeError):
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
    def sigmoid(value):
        value = max(-20.0, min(20.0, value))
        return 1.0 / (1.0 + math.exp(-value))

    def features(self, control, total):
        name = control["name"].casefold()
        rect = control["rect"]
        width = max(1, rect.width())
        height = max(1, rect.height())
        useful = max((v for k, v in SAFE_WORDS.items() if k in name), default=0)
        return [
            1.0, min(useful / 3.0, 1.0),
            1.0 if control["type"] == "Button" else 0.0,
            1.0 if control["type"] in ("ListItem", "TreeItem", "DataItem") else 0.0,
            min(width * height / 50000.0, 1.0),
            1.0 if control.get("enabled", True) else 0.0,
            min(total / 30.0, 1.0),
            1.0 if name and "(unlabelled)" not in name else 0.0,
        ]

    def predict(self, features):
        return self.sigmoid(sum(w * x for w, x in zip(self.weights, features)) + self.bias)

    def learn(self, features, success):
        target = 1.0 if success else 0.0
        prediction = self.predict(features)
        error = target - prediction
        rate = 0.12
        self.weights = [
            w + rate * error * x for w, x in zip(self.weights, features)
        ]
        self.bias += rate * error
        self.save()


class Clickbot:
    def __init__(self, root):
        self.root = root
        self.root.title("Clickbot")
        self.root.geometry("780x570")
        self.root.minsize(680, 480)
        self.root.configure(bg="#f3f4f6")
        self.controls = []
        self.target_hwnd = None
        self.target_window = None
        self.busy = False
        self.running = False
        self.policy = TinyNeuralPolicy()
        self.last_action = None
        self.last_signature = None
        self.action_count = 0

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
        tk.Label(header, text="Autonomous Windows agent · learns which actions make progress",
                 font=("Arial", 10), fg="#d1d5db", bg="#202938").pack(anchor="w", pady=(3, 0))

        body = ttk.Frame(root, padding=14)
        body.pack(fill="both", expand=True)

        ttk.Label(body, text="Target programme").pack(anchor="w")
        target_row = ttk.Frame(body)
        target_row.pack(fill="x", pady=(4, 10))
        self.target_choice = ttk.Combobox(target_row, state="readonly")
        self.target_choice.pack(side="left", fill="x", expand=True)
        self.target_choice.bind("<<ComboboxSelected>>", self.select_target)
        ttk.Button(target_row, text="Refresh programmes", command=self.refresh_windows).pack(side="left", padx=(8, 0))

        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=(0, 10))
        self.start_button = ttk.Button(actions, text="Start autonomous mode", command=self.start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(actions, text="Stop", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=7)
        ttk.Button(actions, text="Scan now", command=self.scan).pack(side="left")

        self.target_label = ttk.Label(body, text="Choose a target programme.")
        self.target_label.pack(anchor="w", pady=(0, 8))

        columns = ("control", "kind", "confidence", "state")
        self.table = ttk.Treeview(body, columns=columns, show="headings", height=11)
        for col, title, width in [
            ("control", "Detected control", 330), ("kind", "Type", 105),
            ("confidence", "Neural score", 105), ("state", "Status", 105)
        ]:
            self.table.heading(col, text=title)
            self.table.column(col, width=width, anchor="w")
        self.table.pack(fill="both", expand=True)

        footer = ttk.Frame(body)
        footer.pack(fill="x", pady=(10, 0))
        self.status = tk.StringVar(value="Choose a programme, then start autonomous mode.")
        ttk.Label(footer, textvariable=self.status, wraplength=700).pack(anchor="w")
        self.progress = tk.StringVar(value="Actions: 0 · Neural model: ready")
        ttk.Label(footer, textvariable=self.progress).pack(anchor="w", pady=(4, 0))

        self.refresh_windows()
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def set_status(self, value):
        self.root.after(0, self.status.set, value)

    def refresh_windows(self):
        windows = []
        def collect(hwnd, _):
            try:
                title = win32gui.GetWindowText(hwnd).strip()
                if win32gui.IsWindowVisible(hwnd) and title and title != APP_TITLE:
                    windows.append((title, hwnd))
            except Exception:
                pass
        win32gui.EnumWindows(collect, None)
        windows.sort(key=lambda item: item[0].casefold())
        self.windows = windows
        self.target_choice["values"] = [f"{title}  [window {hwnd}]" for title, hwnd in windows]
        if windows and self.target_choice.current() < 0:
            foreground = win32gui.GetForegroundWindow()
            match = next((i for i, item in enumerate(windows) if item[1] == foreground), 0)
            self.target_choice.current(match)
            self.select_target()
        elif not windows:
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
            self.status.set(f"Target selected: {title}. Click Start autonomous mode.")
        except Exception as exc:
            self.status.set(f"Could not attach to programme: {exc}")

    def scan(self):
        if self.busy or self.running:
            return
        if not self.target_window:
            self.status.set("Choose a target programme first.")
            return
        self.busy = True
        self.status.set("Inspecting target programme…")
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self):
        self.controls = self.inspect_controls()
        self.root.after(0, self.populate)
        self.busy = False
        self.set_status(f"Found {len(self.controls)} usable controls in the selected programme.")

    def inspect_controls(self):
        found = []
        try:
            for element in self.target_window.descendants():
                try:
                    info = element.element_info
                    if not info.visible or not info.enabled:
                        continue
                    kind = info.control_type or "Control"
                    if kind not in INTERACTIVE_TYPES:
                        continue
                    rect = element.rectangle()
                    if rect.width() < 5 or rect.height() < 5:
                        continue
                    name = (info.name or "").strip() or f"{kind} (unlabelled)"
                    blocked = any(word in name.casefold() for word in BLOCKED_WORDS)
                    found.append({
                        "element": element, "name": name, "type": kind,
                        "rect": rect, "blocked": blocked, "enabled": info.enabled
                    })
                except Exception:
                    continue
        except Exception:
            pass
        return found

    def populate(self):
        for item in self.table.get_children():
            self.table.delete(item)
        ranked = self.rank_controls()
        for control, score in ranked[:100]:
            state = "Restricted" if control["blocked"] else "Available"
            self.table.insert("", "end", values=(
                control["name"], control["type"], f"{score:.2f}", state
            ))

    def rank_controls(self):
        candidates = []
        for control in self.controls:
            if control["blocked"]:
                continue
            features = self.policy.features(control, len(self.controls))
            score = self.policy.predict(features)
            candidates.append((control, score, features))
        candidates.sort(key=lambda item: item[1], reverse=True)
        return [(c, s) for c, s, _ in candidates]

    def signature(self):
        try:
            return tuple(sorted(
                (e.element_info.control_type, e.element_info.name)
                for e in self.target_window.descendants()
                if e.element_info.visible
            ))
        except Exception:
            return ()

    def start(self):
        if self.running:
            return
        if not self.target_window:
            self.status.set("Choose a target programme first.")
            return
        self.running = True
        self.start_button.config(state="disabled")
        self.stop_button.config(state="normal")
        self.status.set("Autonomous mode running. Click Stop at any time.")
        threading.Thread(target=self.agent_loop, daemon=True).start()

    def stop(self):
        self.running = False
        self.start_button.config(state="normal")
        self.stop_button.config(state="disabled")
        self.status.set("Autonomous mode stopped.")

    def agent_loop(self):
        idle_rounds = 0
        while self.running:
            try:
                if not win32gui.IsWindow(self.target_hwnd):
                    self.set_status("Target programme closed. Stopping.")
                    break
                controls = self.inspect_controls()
                self.controls = controls
                ranked = []
                for control in controls:
                    if control["blocked"]:
                        continue
                    features = self.policy.features(control, len(controls))
                    score = self.policy.predict(features)
                    ranked.append((score, control, features))
                ranked.sort(key=lambda item: item[0], reverse=True)
                self.root.after(0, self.populate)
                if not ranked:
                    idle_rounds += 1
                    self.set_status("No safe actions found. Waiting for the target programme to change…")
                    time.sleep(2)
                    continue

                # Explore among the strongest choices, but never choose a restricted action.
                pool = ranked[:min(3, len(ranked))]
                score, chosen, features = random.choice(pool)
                before = self.signature()
                try:
                    self.target_window.set_focus()
                    chosen["element"].click_input()
                    self.action_count += 1
                    self.last_action = chosen["name"]
                    self.set_status(f'Clicked "{chosen["name"]}" · neural score {score:.2f}')
                except Exception as exc:
                    self.policy.learn(features, False)
                    self.set_status(f'Could not activate "{chosen["name"]}": {exc}')
                    time.sleep(1)
                    continue

                time.sleep(1.3)
                after = self.signature()
                changed = before != after
                # Reward a changed interface; penalise no-op actions so the policy adapts.
                self.policy.learn(features, changed)
                self.progress.set(f"Actions: {self.action_count} · Last action: {self.last_action} · Learned: {'progress' if changed else 'no change'}")

                # Try a conservative drag when the target exposes reorderable list items.
                if self.running and not changed:
                    self.try_drag(controls)
                idle_rounds = idle_rounds + 1 if not changed else 0
                if idle_rounds >= 4:
                    self.set_status("No progress detected after several attempts. Pausing for safety.")
                    break
                time.sleep(1.0)
            except Exception as exc:
                self.set_status(f"Agent paused after an error: {exc}")
                break
        self.root.after(0, self.stop)

    def try_drag(self, controls):
        if not self.running:
            return False
        items = [c for c in controls if c["type"] in ("ListItem", "TreeItem", "DataItem") and not c["blocked"]]
        if len(items) < 2:
            return False
        # Reorder only adjacent entries in the same visible list; never drag arbitrary buttons.
        items.sort(key=lambda c: (c["rect"].top, c["rect"].left))
        source, target = items[0], items[1]
        sx = (source["rect"].left + source["rect"].right) // 2
        sy = (source["rect"].top + source["rect"].bottom) // 2
        tx = (target["rect"].left + target["rect"].right) // 2
        ty = (target["rect"].top + target["rect"].bottom) // 2
        try:
            self.target_window.set_focus()
            pyautogui.moveTo(sx, sy, duration=0.15)
            pyautogui.dragTo(tx, ty, duration=0.45, button="left")
            self.set_status(f'Dragged "{source["name"]}" towards "{target["name"]}".')
            time.sleep(0.8)
            return True
        except Exception:
            return False

    def close(self):
        self.running = False
        self.root.destroy()


def main():
    pyautogui.FAILSAFE = True
    root = tk.Tk()
    Clickbot(root)
    root.mainloop()


if __name__ == "__main__":
    main()
