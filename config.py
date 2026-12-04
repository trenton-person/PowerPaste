import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
    QFrame,
)

CONFIG_PATH = Path(__file__).with_name("config.json")

DEFAULT_CONFIG: dict[str, Any] = {
    "trigger": {
        "key": "numpad_divide",
        "require_numlock_off": True,
    },
    "exit_on_other_key": True,
    "paste_delay_ms": 35,
    "slots": {
        "1": "numpad_1",
        "2": "numpad_2",
        "3": "numpad_3",
        "4": "numpad_4",
        "5": "numpad_5",
        "6": "numpad_6",
        "7": "numpad_7",
        "8": "numpad_8",
        "9": "numpad_9",
    },
    "root": {
        "3": {
            "type": "folder",
            "label": "Simple",
            "variables": {
                "relTime": {
                    "1": {"label": "Night", "value": "Night"},
                    "2": {"label": "Morning", "value": "Morning"},
                    "3": {"label": "Evening", "value": "evening"},
                    "4": {"label": "Afternoon", "value": "afternoon"},
                }
            },
            "items": {
                "1": {
                    "type": "snippet",
                    "label": "Greeting",
                    "text": "Good {relTime}!",
                },
                "2": {
                    "type": "folder",
                    "label": "Shift Notes",
                    "variables": {
                        "relTime": {
                            "1": {"label": "Start of shift", "value": "start of shift"},
                            "2": {"label": "End of shift", "value": "end of shift"},
                        }
                    },
                    "items": {
                        "1": {
                            "type": "snippet",
                            "label": "Check-in",
                            "text": "Checking in at {relTime}.",
                        }
                    },
                },
            },
        }
    },
}


def resolve_config_path(argv: list[str] | None = None) -> Path:
    args = sys.argv[1:] if argv is None else argv
    for arg in args:
        if arg.endswith(".json"):
            return Path(arg).expanduser().resolve()
    return CONFIG_PATH


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    if not path.exists():
        path.write_text(json.dumps(DEFAULT_CONFIG, indent=2), encoding="utf-8")
        return json.loads(json.dumps(DEFAULT_CONFIG))
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("config.json top-level value must be a JSON object")
    return data


def save_config(data: dict[str, Any], path: Path = CONFIG_PATH) -> None:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def safe_load_config(fallback: dict[str, Any], path: Path = CONFIG_PATH) -> dict[str, Any]:
    try:
        return load_config(path)
    except Exception as exc:
        print(f"[Config] Error loading {path.name}: {exc}", file=sys.stderr, flush=True)
        return fallback


def get_slots_map(cfg: dict[str, Any]) -> dict[str, str]:
    raw_slots = cfg.get("slots", {})
    if not isinstance(raw_slots, dict):
        return {}
    return {str(k): str(v) for k, v in raw_slots.items()}


def get_trigger_config(cfg: dict[str, Any]) -> tuple[str, bool]:
    trig = cfg.get("trigger", {})
    if not isinstance(trig, dict):
        return "numpad_divide", True
    key = str(trig.get("key", "numpad_divide"))
    req_numlock_off = bool(trig.get("require_numlock_off", True))
    return key, req_numlock_off


def get_exit_on_other_key(cfg: dict[str, Any]) -> bool:
    return bool(cfg.get("exit_on_other_key", True))


def get_paste_delay_ms(cfg: dict[str, Any]) -> int:
    try:
        return max(10, int(cfg.get("paste_delay_ms", 35)))
    except (TypeError, ValueError):
        return 35


def open_in_default_editor(path: Path) -> None:
    if not path.exists():
        save_config(DEFAULT_CONFIG, path)
    if sys.platform == "win32":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])



# Startup

def startup_path() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/LaunchAgents/com.powerpaste.app.plist"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart/powerpaste.desktop"


def startup_enabled() -> bool:
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
                return bool(winreg.QueryValueEx(key, "PowerPaste")[0])
        except FileNotFoundError:
            return False
    path = startup_path()
    if not path.exists():
        return False
    if sys.platform != "darwin":
        return not any(line.strip().lower() in ("hidden=true", "x-gnome-autostart-enabled=false") for line in path.read_text(encoding="utf-8").splitlines())
    return True


def set_startup(enabled: bool, config_path: Path) -> None:
    args = [sys.executable]
    if not getattr(sys, "frozen", False):
        args.append(str(Path(__file__).resolve().with_name("main.py")))
    args.append(str(config_path.resolve()))
    if sys.platform == "win32":
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
            if enabled:
                winreg.SetValueEx(key, "PowerPaste", 0, winreg.REG_SZ, subprocess.list2cmdline(args))
            else:
                try:
                    winreg.DeleteValue(key, "PowerPaste")
                except FileNotFoundError:
                    pass
        return
    path = startup_path()
    if not enabled:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        import plistlib
        path.write_bytes(plistlib.dumps({"Label": "com.powerpaste.app", "ProgramArguments": args, "RunAtLoad": True}))
    elif sys.platform.startswith("linux"):
        def quote(arg: str) -> str:
            for char in ('\\', '"', '`', '$'):
                arg = arg.replace(char, '\\' + char)
            return '"' + arg.replace('%', '%%') + '"'
        command = " ".join(quote(arg) for arg in args).replace('\\', '\\\\')
        path.write_text("[Desktop Entry]\nType=Application\nName=PowerPaste\nExec=" + command + "\nTerminal=false\n", encoding="utf-8")
    else:
        raise OSError("Startup is unsupported on this platform")


# Settings

class SettingsWindow(QWidget):
    config_saved = Signal()

    def __init__(self, config_path: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config_path = config_path
        self._data: dict[str, Any] = safe_load_config(DEFAULT_CONFIG, self.config_path)

        self.setWindowTitle("Quick Paste Settings")
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
        self.resize(480, 620)
        self._apply_native_style()
        self._build_ui()
        self.load_from_disk()

    def _apply_native_style(self) -> None:
        self.setStyleSheet(
            """
            QWidget {
                background-color: #1C1E22;
                color: #E6E8EB;
                font-family: "Segoe UI", sans-serif;
                font-size: 13px;
            }
            QGroupBox {
                background-color: #23262B;
                border: 1px solid #343840;
                border-radius: 6px;
                margin-top: 10px;
                padding: 12px;
                font-weight: 600;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 4px;
                color: #B8C0CC;
            }
            QLineEdit, QSpinBox, QComboBox {
                background-color: #16181B;
                color: #F0F2F5;
                border: 1px solid #3A3F47;
                border-radius: 4px;
                padding: 5px 8px;
            }
            QLineEdit:focus, QSpinBox:focus, QComboBox:focus {
                border-color: #8A93A2;
            }
            QPushButton {
                background-color: #2C3037;
                color: #F0F2F5;
                border: 1px solid #424852;
                border-radius: 4px;
                padding: 6px 12px;
            }
            QPushButton:hover {
                background-color: #363B44;
            }
            QPushButton:pressed {
                background-color: #23262B;
            }
            QLabel#StatusLabel {
                color: #9AA2B1;
                font-size: 12px;
            }
            """
        )

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(8)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame if hasattr(self, "QFrame") else scroll.frameShape())

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(10)

        # Behavior & Trigger
        behavior_box = QGroupBox("Trigger & Behavior")
        behavior_form = QFormLayout(behavior_box)

        self.trigger_key_edit = QLineEdit()
        self.numlock_off_check = QCheckBox("Require NumLock OFF for trigger")
        self.exit_other_check = QCheckBox("Exit picker when pressing unbound keys")

        self.startup_check = QCheckBox("Run on device startup")
        self.startup_check.setEnabled(sys.platform in ("win32", "darwin") or sys.platform.startswith("linux"))

        self.delay_spin = QSpinBox()
        self.delay_spin.setRange(10, 2000)
        self.delay_spin.setSuffix(" ms")

        behavior_form.addRow("Trigger Key:", self.trigger_key_edit)
        behavior_form.addRow("", self.numlock_off_check)
        behavior_form.addRow("", self.exit_other_check)
        behavior_form.addRow("", self.startup_check)
        behavior_form.addRow("Paste Delay:", self.delay_spin)
        layout.addWidget(behavior_box)

        # Slot Keybinds (1-9)
        slots_box = QGroupBox("Slot Keybinds (1–9)")
        slots_form = QFormLayout(slots_box)
        self.slot_edits: dict[str, QLineEdit] = {}
        for idx in range(1, 10):
            s_key = str(idx)
            line = QLineEdit()
            self.slot_edits[s_key] = line
            slots_form.addRow(f"Slot {s_key}:", line)
        layout.addWidget(slots_box)

        # Add Snippet
        snippet_box = QGroupBox("Add Snippet")
        snippet_form = QFormLayout(snippet_box)

        self.folder_combo = QComboBox()
        self.snippet_slot_combo = QComboBox()
        for idx in range(1, 10):
            self.snippet_slot_combo.addItem(str(idx))

        self.snippet_label_edit = QLineEdit()
        self.snippet_label_edit.setPlaceholderText("e.g. GG")

        self.snippet_text_edit = QLineEdit()
        self.snippet_text_edit.setPlaceholderText("Text to paste (supports {folderVar})")

        add_btn = QPushButton("Add Snippet")
        add_btn.clicked.connect(self._on_add_snippet)

        snippet_form.addRow("Target:", self.folder_combo)
        snippet_form.addRow("Slot:", self.snippet_slot_combo)
        snippet_form.addRow("Label:", self.snippet_label_edit)
        snippet_form.addRow("Paste Text:", self.snippet_text_edit)
        snippet_form.addRow("", add_btn)
        layout.addWidget(snippet_box)

        scroll.setWidget(container)
        outer.addWidget(scroll, 1)

        # Bottom Action Row
        btn_row = QHBoxLayout()
        open_json_btn = QPushButton("Open JSON in Editor")
        open_json_btn.clicked.connect(self._on_open_json)

        save_btn = QPushButton("Save Config")
        save_btn.clicked.connect(self._on_save)

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.hide)

        btn_row.addWidget(open_json_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(save_btn)
        btn_row.addWidget(close_btn)
        outer.addLayout(btn_row)

        self.status_label = QLabel(f"File: {self.config_path.name}")
        self.status_label.setObjectName("StatusLabel")
        outer.addWidget(self.status_label)

    def _collect_folder_targets(self) -> list[tuple[str, list[str]]]:
        """Return [(display_name, path_from_root), ...] for root and all folders."""
        targets: list[tuple[str, list[str]]] = [("Root", [])]
        root = self._data.get("root", {})
        if not isinstance(root, dict):
            return targets

        def walk(items_dict: dict[str, Any], prefix_names: list[str], prefix_slots: list[str]) -> None:
            for slot, node in sorted(items_dict.items(), key=lambda x: str(x[0])):
                if isinstance(node, dict) and node.get("type") == "folder":
                    label = str(node.get("label", f"Folder {slot}"))
                    next_names = prefix_names + [label]
                    next_slots = prefix_slots + [str(slot), "items"]
                    targets.append(("  ›  ".join(next_names), next_slots))
                    sub_items = node.get("items", {})
                    if isinstance(sub_items, dict):
                        walk(sub_items, next_names, next_slots)

        walk(root, [], [])
        return targets

    def _refresh_folder_targets(self) -> None:
        self.folder_combo.clear()
        self._folder_paths: list[list[str]] = []
        for display_name, path_list in self._collect_folder_targets():
            self.folder_combo.addItem(display_name)
            self._folder_paths.append(path_list)

    def load_from_disk(self) -> None:
        self._data = safe_load_config(DEFAULT_CONFIG, self.config_path)
        trig_key, req_numlock_off = get_trigger_config(self._data)
        self.trigger_key_edit.setText(trig_key)
        self.numlock_off_check.setChecked(req_numlock_off)
        self.exit_other_check.setChecked(get_exit_on_other_key(self._data))
        self.delay_spin.setValue(get_paste_delay_ms(self._data))

        slots = get_slots_map(self._data)
        for s_key, edit in self.slot_edits.items():
            edit.setText(slots.get(s_key, ""))

        self._refresh_folder_targets()
        self.status_label.setText(f"Loaded {self.config_path.name}")
        try:
            self.startup_check.setChecked(startup_enabled())
        except OSError as exc:
            self.startup_check.setEnabled(False)
            self.status_label.setText(f"Failed to read startup: {exc}")

    def _apply_form_to_data(self) -> None:
        trig = self._data.setdefault("trigger", {})
        if not isinstance(trig, dict):
            trig = {}
            self._data["trigger"] = trig
        trig["key"] = self.trigger_key_edit.text().strip() or "numpad_divide"
        trig["require_numlock_off"] = self.numlock_off_check.isChecked()

        self._data["exit_on_other_key"] = self.exit_other_check.isChecked()
        self._data["paste_delay_ms"] = int(self.delay_spin.value())

        slots_obj: dict[str, str] = {}
        for s_key, edit in self.slot_edits.items():
            val = edit.text().strip()
            if val:
                slots_obj[s_key] = val
        self._data["slots"] = slots_obj

    def _on_add_snippet(self) -> None:
        label = self.snippet_label_edit.text().strip()
        text = self.snippet_text_edit.text()
        slot = self.snippet_slot_combo.currentText()
        idx = self.folder_combo.currentIndex()

        if not label:
            self.status_label.setText("Enter a snippet label first.")
            return
        if not text:
            self.status_label.setText("Enter snippet paste text first.")
            return

        self._apply_form_to_data()
        root = self._data.setdefault("root", {})
        if not isinstance(root, dict):
            root = {}
            self._data["root"] = root

        target_dict = root
        if 0 <= idx < len(self._folder_paths):
            path_parts = self._folder_paths[idx]
            if path_parts:
                cur: Any = root
                for part in path_parts:
                    if isinstance(cur, dict) and part in cur:
                        cur = cur[part]
                    else:
                        cur = None
                        break
                if isinstance(cur, dict):
                    target_dict = cur

        target_dict[slot] = {
            "type": "snippet",
            "label": label,
            "text": text,
        }

        save_config(self._data, self.config_path)
        self.snippet_label_edit.clear()
        self.snippet_text_edit.clear()
        self.status_label.setText(f"Added '{label}' to slot {slot}")
        self.config_saved.emit()

    def _on_save(self) -> None:
        self._apply_form_to_data()
        save_config(self._data, self.config_path)
        self.status_label.setText(f"Saved {self.config_path.name}")
        if self.startup_check.isEnabled():
            try:
                if self.startup_check.isChecked() != startup_enabled():
                    set_startup(self.startup_check.isChecked(), self.config_path)
            except OSError as exc:
                self.status_label.setText(f"Config saved; startup failed: {exc}")
        self.config_saved.emit()

    def _on_open_json(self) -> None:
        try:
            open_in_default_editor(self.config_path)
            self.status_label.setText(f"Opened {self.config_path.name} in default editor")
        except Exception as exc:
            self.status_label.setText(f"Failed to open editor: {exc}")

    def show_settings(self) -> None:
        self.load_from_disk()
        self.show()
        self.raise_()
        self.activateWindow()