# PowerPaste
import ctypes
import re
import sys
import threading
import traceback
from pathlib import Path
from typing import Any

from pynput import keyboard
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from config import (
    DEFAULT_CONFIG,
    SettingsWindow,
    get_exit_on_other_key,
    get_paste_delay_ms,
    get_slots_map,
    get_trigger_config,
    resolve_config_path,
    safe_load_config,
)

VAR_PATTERN = re.compile(r"\{([a-zA-Z0-9_]+)\}")
SETTINGS_TRIGGER_KEY = "numpad_multiply"


def log(msg: str) -> None:
    print(f"[QuickPaste] {msg}", flush=True)


def install_exception_logging() -> None:
    def _excepthook(exc_type: Any, exc_value: Any, exc_tb: Any) -> None:
        log("Unhandled exception:")
        traceback.print_exception(exc_type, exc_value, exc_tb)

    sys.excepthook = _excepthook

    if hasattr(threading, "excepthook"):
        def _thread_hook(args: threading.ExceptHookArgs) -> None:
            log(f"Unhandled thread exception in {args.thread}:")
            traceback.print_exception(args.exc_type, args.exc_value, args.exc_traceback)

        threading.excepthook = _thread_hook



# OS Keymaps

WIN_VK_MAP: dict[str, set[int]] = {
    "numpad_0": {0x60, 0x2D},
    "numpad_1": {0x61, 0x23},
    "numpad_2": {0x62, 0x28},
    "numpad_3": {0x63, 0x22},
    "numpad_4": {0x64, 0x25},
    "numpad_5": {0x65, 0x0C},
    "numpad_6": {0x66, 0x27},
    "numpad_7": {0x67, 0x24},
    "numpad_8": {0x68, 0x26},
    "numpad_9": {0x69, 0x21},
    "numpad_divide": {0x6F},
    "numpad_multiply": {0x6A},
    "numpad_subtract": {0x6D},
    "numpad_add": {0x6B},
    "numpad_decimal": {0x6E, 0x2E},
    "numpad_enter": {0x0D},
}

X11_KEYSYM_MAP: dict[str, set[int]] = {
    "numpad_0": {0xFFB0, 0xFF9E},
    "numpad_1": {0xFFB1, 0xFF9C},
    "numpad_2": {0xFFB2, 0xFF99},
    "numpad_3": {0xFFB3, 0xFF9B},
    "numpad_4": {0xFFB4, 0xFF96},
    "numpad_5": {0xFFB5, 0xFF9D},
    "numpad_6": {0xFFB6, 0xFF98},
    "numpad_7": {0xFFB7, 0xFF95},
    "numpad_8": {0xFFB8, 0xFF97},
    "numpad_9": {0xFFB9, 0xFF9A},
    "numpad_divide": {0xFFAF},
    "numpad_multiply": {0xFFAA},
    "numpad_subtract": {0xFFAD},
    "numpad_add": {0xFFAB},
    "numpad_decimal": {0xFFAE, 0xFF9F},
    "numpad_enter": {0xFF8D},
}


def is_numlock_on() -> bool:
    if sys.platform == "win32":
        return bool(ctypes.windll.user32.GetKeyState(0x90) & 1)
    try:
        x11 = ctypes.cdll.LoadLibrary("libX11.so.6")
        x11.XOpenDisplay.restype = ctypes.c_void_p
        dpy = x11.XOpenDisplay(None)
        if dpy:
            state = ctypes.c_uint()
            x11.XkbGetIndicatorState(ctypes.c_void_p(dpy), 0x0100, ctypes.byref(state))
            x11.XCloseDisplay(ctypes.c_void_p(dpy))
            return bool(state.value & 0x02)
    except Exception:
        pass
    return False


def key_matches(key: Any, target_name: str, injected: bool = False) -> bool:
    if injected or key is None:
        return False

    target = target_name.lower().strip()
    vk = key if isinstance(key, int) else getattr(key, "vk", None)

    if sys.platform == "win32":
        if isinstance(vk, int) and target in WIN_VK_MAP and vk in WIN_VK_MAP[target]:
            return True
    else:
        if isinstance(vk, int) and target in X11_KEYSYM_MAP and vk in X11_KEYSYM_MAP[target]:
            return True

    if isinstance(key, int):
        return False

    key_name = getattr(key, "name", None)
    if key_name and key_name.lower() == target:
        return True

    char = getattr(key, "char", None)
    if char and len(target) == 1 and char.lower() == target:
        return True

    if target == "numpad_divide" and char == "/":
        return True

    if target == "numpad_multiply" and char == "*":
        return True

    return False



# State stuff

class PickerBridge(QObject):
    state_changed = Signal()
    paste_requested = Signal(str, int)
    settings_requested = Signal()


class QuickPasteController:
    def __init__(self, config_path: Path) -> None:
        self.config_path = config_path
        self.bridge = PickerBridge()
        self.lock = threading.RLock()
        self.config: dict[str, Any] = safe_load_config(DEFAULT_CONFIG, self.config_path)
        self.is_open: bool = False

        self.folder_stack: list[dict[str, Any]] = []
        self.active_snippet: dict[str, Any] | None = None
        self.pending_vars: list[str] = []
        self.resolved_vars: dict[str, str] = {}

    def reload_config(self) -> None:
        self.config = safe_load_config(self.config, self.config_path)

    @property
    def slots_map(self) -> dict[str, str]:
        return get_slots_map(self.config)

    @property
    def exit_on_other_key(self) -> bool:
        return get_exit_on_other_key(self.config)

    def current_folder(self) -> dict[str, Any] | None:
        return self.folder_stack[-1] if self.folder_stack else None

    def current_items(self) -> dict[str, Any]:
        folder = self.current_folder()
        if folder is None:
            root = self.config.get("root", {})
            return root if isinstance(root, dict) else {}
        items = folder.get("items", {})
        return items if isinstance(items, dict) else {}

    def current_variable_options(self) -> dict[str, Any] | None:
        if not self.pending_vars:
            return None
        var_name = self.pending_vars[0]
        folder = self.current_folder()
        if folder is None:
            return {}
        variables = folder.get("variables", {})
        if not isinstance(variables, dict):
            return {}
        opts = variables.get(var_name, {})
        return opts if isinstance(opts, dict) else {}

    def active_slot_entries(self) -> dict[str, str]:
        var_opts = self.current_variable_options()
        if var_opts is not None:
            return {
                str(slot): str(entry.get("label", entry.get("value", "")))
                for slot, entry in sorted(var_opts.items(), key=lambda x: str(x[0]))
                if isinstance(entry, dict)
            }
        items = self.current_items()
        return {
            str(slot): str(entry.get("label", f"Item {slot}"))
            for slot, entry in sorted(items.items(), key=lambda x: str(x[0]))
            if isinstance(entry, dict)
        }

    def breadcrumb_title(self) -> str:
        parts = ["Quick Paste"]
        for folder in self.folder_stack:
            parts.append(str(folder.get("label", "Folder")))
        if self.active_snippet and self.pending_vars:
            parts.append(f"{{{self.pending_vars[0]}}}")
        return "  ›  ".join(parts)

    def open_picker(self) -> None:
        with self.lock:
            self.reload_config()
            self.folder_stack = []
            self.active_snippet = None
            self.pending_vars = []
            self.resolved_vars = {}
            self.is_open = True
        self.bridge.state_changed.emit()

    def close_picker(self) -> None:
        with self.lock:
            if not self.is_open:
                return
            self.is_open = False
            self.folder_stack = []
            self.active_snippet = None
            self.pending_vars = []
            self.resolved_vars = {}
        self.bridge.state_changed.emit()

    def open_settings_from_picker(self) -> None:
        with self.lock:
            if not self.is_open:
                return
            self.is_open = False
            self.folder_stack = []
            self.active_snippet = None
            self.pending_vars = []
            self.resolved_vars = {}
        self.bridge.state_changed.emit()
        self.bridge.settings_requested.emit()

    def handle_slot_selection(self, slot: str) -> None:
        paste_text: str | None = None
        delay_ms: int = get_paste_delay_ms(self.config)

        with self.lock:
            if not self.is_open:
                return

            if self.pending_vars:
                var_name = self.pending_vars[0]
                var_opts = self.current_variable_options() or {}
                chosen = var_opts.get(slot)
                if not isinstance(chosen, dict):
                    self.close_picker()
                    return

                self.resolved_vars[var_name] = str(chosen.get("value", ""))
                self.pending_vars.pop(0)

                if not self.pending_vars and self.active_snippet is not None:
                    paste_text = self._render_snippet(self.active_snippet)
                    self.is_open = False
                    self.folder_stack = []
                    self.active_snippet = None
                    self.resolved_vars = {}
            else:
                items = self.current_items()
                node = items.get(slot)
                if not isinstance(node, dict):
                    self.close_picker()
                    return

                if node.get("type", "snippet") == "folder":
                    self.folder_stack.append(node)
                else:
                    text = str(node.get("text", ""))
                    seen: set[str] = set()
                    vars_needed: list[str] = []
                    for match in VAR_PATTERN.finditer(text):
                        vname = match.group(1)
                        if vname not in seen:
                            seen.add(vname)
                            vars_needed.append(vname)

                    if not vars_needed:
                        paste_text = text
                        self.is_open = False
                        self.folder_stack = []
                    else:
                        self.active_snippet = node
                        self.pending_vars = vars_needed
                        self.resolved_vars = {}

        self.bridge.state_changed.emit()
        if paste_text is not None:
            self.bridge.paste_requested.emit(paste_text, delay_ms)

    def finish_variables_early(self) -> None:
        """Paste only the prefix containing already selected variables."""
        with self.lock:
            if not self.is_open or not self.pending_vars or self.active_snippet is None:
                return
            raw = str(self.active_snippet.get("text", ""))
            paste_text = None
            if self.resolved_vars:
                for match in VAR_PATTERN.finditer(raw):
                    if match.group(1) not in self.resolved_vars:
                        prefix = raw[:match.start()]
                        # Remove the unfinished numbered vote entry and its separator.
                        prefix = re.sub(r"[,;]?\s*\d+[.)]\s*$", "", prefix)
                        prefix = prefix.rstrip(" ,;\t\r\n")
                        paste_text = self._render_snippet({"text": prefix})
                        break
            delay_ms = get_paste_delay_ms(self.config)
            self.is_open = False
            self.folder_stack = []
            self.active_snippet = None
            self.pending_vars = []
            self.resolved_vars = {}
        self.bridge.state_changed.emit()
        if paste_text:
            self.bridge.paste_requested.emit(paste_text, delay_ms)

    def _render_snippet(self, snippet: dict[str, Any]) -> str:
        raw = str(snippet.get("text", ""))

        def repl(match: re.Match[str]) -> str:
            vname = match.group(1)
            return self.resolved_vars.get(vname, match.group(0))

        return VAR_PATTERN.sub(repl, raw)



# All the keys

class SelectiveKeyHook:
    def __init__(self, controller: QuickPasteController) -> None:
        self.controller = controller
        self._listener: keyboard.Listener | None = None
        self._enter_consumed = False

    def start(self) -> None:
        if sys.platform == "win32":
            self._listener = keyboard.Listener(
                on_press=self._on_press,
                win32_event_filter=self._win32_filter,
            )
        else:
            self._listener = keyboard.Listener(on_press=self._on_press)
        self._listener.start()
        log("Global key listener started")

    def stop(self) -> None:
        if self._listener:
            self._listener.stop()

    def _suppress(self) -> None:
        if self._listener is not None and hasattr(self._listener, "suppress_event"):
            self._listener.suppress_event()

    def _is_trigger(self, key: Any, injected: bool) -> bool:
        trig_key, req_numlock_off = get_trigger_config(self.controller.config)
        if not key_matches(key, trig_key, injected=injected):
            return False
        if req_numlock_off and is_numlock_on():
            return False
        return True

    def _match_active_slot(self, key: Any, injected: bool) -> str | None:
        with self.controller.lock:
            if not self.controller.is_open:
                return None
            active_slots = self.controller.active_slot_entries()
            slots_map = self.controller.slots_map

        for slot_num in active_slots:
            bound_key = slots_map.get(slot_num)
            if bound_key and key_matches(key, bound_key, injected=injected):
                return slot_num
        return None

    def _win32_filter(self, msg: int, data: Any) -> bool:
        suppress_cls = getattr(keyboard.Listener, "SuppressException", ())
        try:
            is_keydown = msg in (0x0100, 0x0104)
            is_keyup = msg in (0x0101, 0x0105)
            if not (is_keydown or is_keyup):
                return True

            if data is None:
                return True

            flags = int(getattr(data, "flags", 0) or 0)
            if flags & 0x10:
                return True

            raw_vk = getattr(data, "vkCode", None)
            if raw_vk is None:
                return True
            vk = int(raw_vk)

            if vk == 0x0D:
                if self._enter_consumed:
                    if is_keyup:
                        self._enter_consumed = False
                    self._suppress()
                    return False
                if is_keydown and self.controller.is_open and self.controller.pending_vars:
                    self._enter_consumed = True
                    self.controller.finish_variables_early()
                    self._suppress()
                    return False

            # Block Key
            if self._is_trigger(vk, injected=False):
                if is_keydown:
                    if self.controller.is_open:
                        self.controller.close_picker()
                    else:
                        self.controller.open_picker()
                self._suppress()
                return False

            # Settings Keybind
            if self.controller.is_open:
                if key_matches(vk, SETTINGS_TRIGGER_KEY, injected=False):
                    if is_keydown:
                        self.controller.open_settings_from_picker()
                    self._suppress()
                    return False

                matched_slot = self._match_active_slot(vk, injected=False)
                if matched_slot is not None:
                    if is_keydown:
                        self.controller.handle_slot_selection(matched_slot)
                    self._suppress()
                    return False

                if is_keydown and self.controller.exit_on_other_key:
                    self.controller.close_picker()

            return True
        except Exception as exc:
            if suppress_cls and isinstance(exc, suppress_cls):
                raise
            if type(exc).__name__ == "SuppressException":
                raise
            log(f"Error in _win32_filter:\n{traceback.format_exc()}")
            return True

    def _on_press(self, key: Any) -> None:
        if sys.platform == "win32":
            return
        try:
            if self._is_trigger(key, injected=False):
                if self.controller.is_open:
                    self.controller.close_picker()
                else:
                    self.controller.open_picker()
                return

            if self.controller.is_open:
                if self.controller.pending_vars and (key == keyboard.Key.enter or key_matches(key, "numpad_enter")):
                    self.controller.finish_variables_early()
                    return
                if key_matches(key, SETTINGS_TRIGGER_KEY, injected=False):
                    self.controller.open_settings_from_picker()
                    return

                matched_slot = self._match_active_slot(key, injected=False)
                if matched_slot is not None:
                    self.controller.handle_slot_selection(matched_slot)
                elif self.controller.exit_on_other_key:
                    self.controller.close_picker()
        except Exception:
            log(f"Error in _on_press:\n{traceback.format_exc()}")



# UI

def apply_windows_blur(hwnd: int) -> None:
    if sys.platform != "win32":
        return

    class ACCENT_POLICY(ctypes.Structure):
        _fields_ = [
            ("AccentState", ctypes.c_int),
            ("AccentFlags", ctypes.c_int),
            ("GradientColor", ctypes.c_uint),
            ("AnimationId", ctypes.c_int),
        ]

    class WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
        _fields_ = [
            ("Attribute", ctypes.c_int),
            ("Data", ctypes.c_void_p),
            ("SizeOfData", ctypes.c_size_t),
        ]

    # ACCENT_ENABLE_BLURBEHIND = 3; WCA_ACCENT_POLICY = 19
    accent = ACCENT_POLICY(3, 0, 0x99191B1F, 0)
    data = WINDOWCOMPOSITIONATTRIBDATA(
        19,
        ctypes.cast(ctypes.pointer(accent), ctypes.c_void_p),
        ctypes.sizeof(accent),
    )
    ctypes.windll.user32.SetWindowCompositionAttribute(hwnd, ctypes.byref(data))


class QuickPasteOverlay(QWidget):
    def __init__(self, controller: QuickPasteController) -> None:
        super().__init__()
        self.controller = controller
        self._kbd_controller = keyboard.Controller()

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        if sys.platform == "win32":
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._build_ui()
        self._apply_win32_styles()

        self.controller.bridge.state_changed.connect(self.refresh_ui)
        self.controller.bridge.paste_requested.connect(self.execute_paste)

    def _apply_win32_styles(self) -> None:
        if sys.platform != "win32":
            return
        try:
            hwnd = int(self.winId())
            GWL_EXSTYLE = -20
            WS_EX_NOACTIVATE = 0x08000000
            WS_EX_TOPMOST = 0x00000008
            WS_EX_TOOLWINDOW = 0x00000080
            user32 = ctypes.windll.user32
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(
                hwnd,
                GWL_EXSTYLE,
                style | WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            )
            apply_windows_blur(hwnd)
        except Exception as exc:
            log(f"Failed applying Win32 styles: {exc}")

    def _pin_win32_topmost_no_activate(self) -> None:
        if sys.platform != "win32":
            return
        try:
            hwnd = int(self.winId())
            HWND_TOPMOST = -1
            SWP_NOACTIVATE = 0x0010
            SWP_NOMOVE = 0x0002
            SWP_NOSIZE = 0x0001
            ctypes.windll.user32.SetWindowPos(
                hwnd,
                HWND_TOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )
            apply_windows_blur(hwnd)
        except Exception as exc:
            log(f"Failed pinning Win32 topmost: {exc}")

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)

        self.card = QFrame()
        self.card.setObjectName("Card")
        self.card.setStyleSheet(
            """
            QFrame#Card {
                background-color: rgba(25, 27, 31, 175);
                border: 1px solid rgba(255, 255, 255, 36);
                border-radius: 6px;
                font-family: "Segoe UI", sans-serif;
            }
            QLabel#Title {
                color: #D6DBE3;
                font-weight: 600;
                font-size: 12px;
            }
            QLabel#SlotBadge {
                background-color: rgba(255, 255, 255, 18);
                color: #E8ECF2;
                border: 1px solid rgba(255, 255, 255, 32);
                border-radius: 4px;
                padding: 2px 6px;
                font-weight: 600;
                font-size: 12px;
            }
            QLabel#ItemLabel {
                color: #F2F4F7;
                font-size: 13px;
            }
            QLabel#Hint {
                color: #A0A8B5;
                font-size: 11px;
            }
            """
        )

        self.card_layout = QVBoxLayout(self.card)
        self.card_layout.setContentsMargins(12, 10, 12, 10)
        self.card_layout.setSpacing(6)

        self.title_label = QLabel("Quick Paste")
        self.title_label.setObjectName("Title")
        self.card_layout.addWidget(self.title_label)

        self.list_container = QVBoxLayout()
        self.list_container.setSpacing(4)
        self.card_layout.addLayout(self.list_container)

        self.hint_label = QLabel("* Settings")
        self.hint_label.setObjectName("Hint")
        self.card_layout.addWidget(self.hint_label)

        root_layout.addWidget(self.card)

    def refresh_ui(self) -> None:
        try:
            with self.controller.lock:
                is_open = self.controller.is_open
                title = self.controller.breadcrumb_title()
                entries = self.controller.active_slot_entries()
                exit_other = self.controller.exit_on_other_key
                choosing_vars = bool(self.controller.pending_vars)
                has_choices = bool(self.controller.resolved_vars)

            if not is_open:
                self.hide()
                return

            self.title_label.setText(title)
            hint = "* Settings  ·  Any other key exits" if exit_other else "* Settings"
            if choosing_vars:
                hint = ("Enter: finish and paste selected choices" if has_choices
                        else "Enter: cancel (no choices selected)") + "\n" + hint
            self.hint_label.setText(hint)

            while self.list_container.count():
                child = self.list_container.takeAt(0)
                if child.widget():
                    child.widget().deleteLater()
                elif child.layout():
                    while child.layout().count():
                        sub = child.layout().takeAt(0)
                        if sub.widget():
                            sub.widget().deleteLater()

            if not entries:
                empty = QLabel("(Empty)")
                empty.setObjectName("Hint")
                self.list_container.addWidget(empty)
            else:
                for slot, label_text in entries.items():
                    row = QHBoxLayout()
                    row.setSpacing(8)

                    badge = QLabel(slot)
                    badge.setObjectName("SlotBadge")
                    badge.setFixedWidth(24)
                    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

                    lbl = QLabel(label_text)
                    lbl.setObjectName("ItemLabel")

                    row.addWidget(badge)
                    row.addWidget(lbl, 1)
                    self.list_container.addLayout(row)

            self.adjustSize()
            self._position_overlay()
            self.show()
            self._pin_win32_topmost_no_activate()
        except Exception:
            log(f"Error in refresh_ui:\n{traceback.format_exc()}")

    def _position_overlay(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if not screen:
            return
        geo = screen.availableGeometry()
        self.move(geo.x() + 24, geo.y() + 24)

    def execute_paste(self, text: str, delay_ms: int) -> None:
        try:
            self.hide()
            clipboard = QGuiApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(text)
            QTimer.singleShot(delay_ms, self._send_ctrl_v)
        except Exception:
            log(f"Error in execute_paste:\n{traceback.format_exc()}")

    def _send_ctrl_v(self) -> None:
        try:
            modifier = keyboard.Key.cmd if sys.platform == "darwin" else keyboard.Key.ctrl
            with self._kbd_controller.pressed(modifier):
                self._kbd_controller.press("v")
                self._kbd_controller.release("v")
        except Exception:
            log(f"Error in _send_ctrl_v:\n{traceback.format_exc()}")



# Entry Point

def main() -> None:
    install_exception_logging()
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    cfg_path = resolve_config_path()
    controller = QuickPasteController(cfg_path)
    overlay = QuickPasteOverlay(controller)
    settings_win = SettingsWindow(cfg_path)

    controller.bridge.settings_requested.connect(settings_win.show_settings)
    settings_win.config_saved.connect(controller.reload_config)

    hook = SelectiveKeyHook(controller)
    hook.start()

    log(f"Config: {cfg_path}")
    log("Hello World! Use Numpad / when NumLock is off.")

    try:
        sys.exit(app.exec())
    finally:
        hook.stop()


if __name__ == "__main__":
    main()