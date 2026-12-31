import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox

import pyautogui
import win32gui
from pywinauto import Desktop


APP_TITLE = "Clickbot"
DANGEROUS_WORDS = {
    "delete", "remove", "erase", "format", "uninstall", "purchase",
    "buy", "pay", "send", "publish", "post", "submit", "transfer",
    "confirm", "shutdown", "restart", "overwrite"
}
USEFUL_WORDS = {
    "continue": 12, "next": 11, "ok": 10, "open": 9, "save": 9,
    "apply": 8, "allow": 7, "yes": 6, "done": 6, "finish": 6,
    "start": 5, "connect": 4, "browse": 3, "search": 2
}


class Clickbot:
    def __init__(self, root):
        self.root = root
        self.root.title("Clickbot")
        self.root.geometry("760x540")
        self.root.minsize(650, 440)
        self.root.configure(bg="#f3f4f6")
        self.controls = []
        self.target_window = None
        self.busy = False

        style = ttk.Style()
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("TButton", padding=(10, 7))
        style.configure("Treeview", rowheight=27)
        style.configure("Treeview.Heading", font=("Arial", 10, "bold"))

        header = tk.Frame(root, bg="#202938", padx=18, pady=15)
        header.pack(fill="x")
        tk.Label(header, text="Clickbot", font=("Arial", 21, "bold"),
                 fg="white", bg="#202938").pack(anchor="w")
        tk.Label(header, text="Find buttons, choose useful actions, and drag controls.",
                 font=("Arial", 10), fg="#d1d5db", bg="#202938").pack(anchor="w", pady=(3, 0))

        body = ttk.Frame(root, padding=14)
        body.pack(fill="both", expand=True)

        self.window_label = ttk.Label(body, text="Target window: detecting foreground window…")
        self.window_label.pack(anchor="w", pady=(0, 8))

        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=(0, 10))
        self.scan_button = ttk.Button(actions, text="Scan buttons", command=self.scan)
        self.scan_button.pack(side="left")
        self.best_button = ttk.Button(actions, text="Click best useful button", command=self.click_best)
        self.best_button.pack(side="left", padx=7)
        self.refresh_button = ttk.Button(actions, text="Refresh window", command=self.refresh_window)
        self.refresh_button.pack(side="left")

        columns = ("button", "type", "confidence", "status")
        self.table = ttk.Treeview(body, columns=columns, show="headings", selectmode="browse")
        for col, title, width in [
            ("button", "Detected control", 300), ("type", "Type", 110),
            ("confidence", "Usefulness", 100), ("status", "Safety", 130)
        ]:
            self.table.heading(col, text=title)
            self.table.column(col, width=width, anchor="w")
        self.table.pack(fill="both", expand=True)
        self.table.bind("<<TreeviewSelect>>", self.on_select)

        drag = ttk.LabelFrame(body, text="Drag controls", padding=10)
        drag.pack(fill="x", pady=(10, 0))
        row = ttk.Frame(drag)
        row.pack(fill="x")
        ttk.Label(row, text="Drag selected control to:").pack(side="left")
        self.destination = ttk.Combobox(row, state="readonly", width=38)
        self.destination.pack(side="left", padx=8)
        self.drag_button = ttk.Button(row, text="Drag", command=self.drag_selected)
        self.drag_button.pack(side="left")
        self.click_button = ttk.Button(row, text="Click selected", command=self.click_selected)
        self.click_button.pack(side="left", padx=(8, 0))

        self.status = tk.StringVar(value="Ready. Bring the window you want Clickbot to inspect to the foreground.")
        ttk.Label(body, textvariable=self.status, wraplength=700).pack(anchor="w", pady=(10, 0))
        self.refresh_window()

    def set_status(self, text):
        self.root.after(0, self.status.set, text)

    def refresh_window(self):
        try:
            hwnd = win32gui.GetForegroundWindow()
            title = win32gui.GetWindowText(hwnd) or "(untitled window)"
            self.target_window = Desktop(backend="uia").window(handle=hwnd)
            self.window_label.config(text=f"Target window: {title}")
            self.status.set("Target window selected. Click Scan buttons.")
        except Exception as exc:
            self.status.set(f"Could not identify the foreground window: {exc}")

    def scan(self):
        if self.busy:
            return
        self.busy = True
        self.status.set("Scanning visible controls…")
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self):
        found = []
        try:
            if self.target_window is None:
                self.refresh_window()
            descendants = self.target_window.descendants()
            for element in descendants:
                try:
                    info = element.element_info
                    if not info.visible:
                        continue
                    rect = element.rectangle()
                    if rect.width() < 4 or rect.height() < 4:
                        continue
                    control_type = info.control_type or "Control"
                    if control_type not in ("Button", "Hyperlink", "MenuItem", "TabItem", "CheckBox", "RadioButton", "SplitButton", "ListItem", "TreeItem", "DataItem", "Thumb", "Image"):
                        continue
                    name = (info.name or "").strip()
                    if not name:
                        name = f"{control_type} (unlabelled)"
                    score, risky = self.score(name, control_type)
                    found.append({
                        "element": element, "name": name, "type": control_type,
                        "score": score, "risky": risky, "rect": rect
                    })
                except Exception:
                    continue
            found.sort(key=lambda item: item["score"], reverse=True)
            self.controls = found
            self.root.after(0, self.populate)
            self.set_status(f"Found {len(found)} visible buttons and interactive controls.")
        except Exception as exc:
            self.set_status(f"Scan failed: {exc}")
        finally:
            self.busy = False

    @staticmethod
    def score(name, control_type):
        lowered = name.casefold()
        risky = any(word in lowered for word in DANGEROUS_WORDS)
        score = 1
        for word, points in USEFUL_WORDS.items():
            if word in lowered:
                score = max(score, points)
        if control_type == "Button":
            score += 1
        if not name or name.endswith("(unlabelled)"):
            score = 0
        if risky:
            score = -100
        return score, risky

    def populate(self):
        for item in self.table.get_children():
            self.table.delete(item)
        for index, control in enumerate(self.controls):
            rating = "High" if control["score"] >= 9 else "Medium" if control["score"] >= 4 else "Low"
            safety = "Needs confirmation" if control["risky"] else "Normal"
            self.table.insert("", "end", iid=str(index),
                              values=(control["name"], control["type"], rating, safety))
        self.destination["values"] = [
            f'{i + 1}. {c["name"][:48]}' for i, c in enumerate(self.controls)
        ]

    def selected_index(self):
        selection = self.table.selection()
        return int(selection[0]) if selection else None

    def on_select(self, _event=None):
        index = self.selected_index()
        if index is not None:
            self.status.set(f'Selected: {self.controls[index]["name"]}')

    def perform_click(self, index):
        control = self.controls[index]
        if control["risky"]:
            if not messagebox.askyesno("Confirm potentially sensitive action",
                                       f'Click "{control["name"]}"? This may submit, send, delete, pay, or otherwise make a change.'):
                return
        try:
            control["element"].click_input()
            self.status.set(f'Clicked: {control["name"]}')
        except Exception as exc:
            self.status.set(f'Could not click that control: {exc}')

    def click_selected(self):
        index = self.selected_index()
        if index is None:
            messagebox.showinfo("Clickbot", "Select a detected control first.")
            return
        self.perform_click(index)

    def click_best(self):
        if not self.controls:
            self.scan()
            self.status.set("Scanning first. Click best useful button again when the scan finishes.")
            return
        candidates = [i for i, c in enumerate(self.controls) if c["score"] > 0 and not c["risky"]]
        if not candidates:
            messagebox.showinfo("Clickbot", "No clearly useful, safe button was found. Choose a control yourself.")
            return
        index = candidates[0]
        control = self.controls[index]
        if not messagebox.askyesno("Clickbot action",
                                   f'Best match: "{control["name"]}"\n\nClick this button in the target window?'):
            return
        self.perform_click(index)

    def drag_selected(self):
        source_index = self.selected_index()
        destination_index = self.destination.current()
        if source_index is None or destination_index < 0:
            messagebox.showinfo("Clickbot", "Select a source control and choose a destination.")
            return
        if source_index == destination_index:
            messagebox.showinfo("Clickbot", "Choose a different destination.")
            return
        source = self.controls[source_index]
        target = self.controls[destination_index]
        if not messagebox.askyesno("Confirm drag",
                                   f'Drag "{source["name"]}" to "{target["name"]}"?'):
            return
        try:
            sx = (source["rect"].left + source["rect"].right) // 2
            sy = (source["rect"].top + source["rect"].bottom) // 2
            tx = (target["rect"].left + target["rect"].right) // 2
            ty = (target["rect"].top + target["rect"].bottom) // 2
            self.root.iconify()
            time.sleep(0.4)
            pyautogui.moveTo(sx, sy, duration=0.2)
            pyautogui.dragTo(tx, ty, duration=0.7, button="left")
            self.root.deiconify()
            self.status.set(f'Dragged "{source["name"]}" to "{target["name"]}".')
        except Exception as exc:
            self.root.deiconify()
            self.status.set(f"Drag failed: {exc}")


def main():
    root = tk.Tk()
    Clickbot(root)
    root.mainloop()


if __name__ == "__main__":
    main()
