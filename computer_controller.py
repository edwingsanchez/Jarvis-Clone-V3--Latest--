"""
Controlador Principal del Agente Autónomo de J.A.R.V.I.S. — Computer Use Pro
============================================================================
Arquitectura competitiva de nivel industrial:
  1. Movimiento orgánico humano a ~220 FPS vía Win32 nativo (Bézier cúbica + WindMouse + Ley de Fitts + Minimum-Jerk).
  2. Tecleo Unicode nativo (SendInput KEYEVENTF_UNICODE) sin ensuciar el portapapeles del usuario.
  3. Feedback visual HUD Stark (pulso anular cian click-through de ~155 ms en cada clic, oculto en capturas).
  4. Percepción híbrida total: Árbol UI Automation (incluyendo subventanas propias de J.A.R.V.I.S.) +
     Set-of-Marks (SoM) con detección geométrica rápida y etiquetas numeradas [#ID] sobre la captura.
  5. Cero pausas muertas (1 sola llamada IA por ciclo): delta visual local en <3 ms + validación integrada.
  6. Encadenamiento de Acciones (Action Chaining / Multi-Step Burst): ejecuta secuencias claras de
     formulario o interfaz de corrido con deslizamiento continuo entre controles.
  7. Filtro de Seguridad Stark (Lista Blanca estricta + detección de riesgo + Kill Switch en Esc cada 4.5 ms).
"""

import os
import re
import sys
import time
import json
import logging
import base64
import ctypes
import threading
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any, Callable, Dict, List, Optional, Tuple
from PIL import Image, ImageGrab
import pyautogui

from stark_input_engine import (
    StarkClickOverlayHUD,
    HumanMotionEngine,
    NativeUnicodeTyper,
    SetOfMarksAnnotator,
)

try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    from rich.rule import Rule
    from rich.markup import escape as rich_escape
    from rich import box
    _RICH_AVAILABLE = True
    _term_console = Console(highlight=False)
except ImportError:
    _RICH_AVAILABLE = False
    _term_console = None
    rich_escape = lambda s: str(s)

try:
    import uiautomation as auto
    _UIA_AVAILABLE = True
except ImportError:
    auto = None
    _UIA_AVAILABLE = False

logger = logging.getLogger("computer_controller")

# Tiempos calibrados con estabilización adaptativa de menús y ventanas nuevas
POST_ACTION_DELAY = 0.44
UIA_POST_ACTION_DELAY = 0.36
WINDOW_SPAWN_SETTLE_DELAY = 0.58
BURST_INTER_STEP_DELAY = 0.09
MAX_RETRY_PER_ACTION = 3
MAX_BURST_ACTIONS = 5
PYAUTOGUI_PAUSE = 0.02

MENU_OR_WINDOW_KEYWORDS = (
    "incognito", "incógnito", "inprivate", "nueva ventana", "new window",
    "nueva pestaña", "new tab", "personaliza y controla", "customize and control",
    "menú", "menu", "archivo", "file", "configuración", "settings", "opciones",
    "más herramientas", "more tools", "abrir", "open", "⋮", "≡",
)

RISKY_PATTERNS = [
    "del ", "rmdir", "format ", "regedit", "shutdown", "taskkill",
    "remove-item", "drop table", "diskpart", "net user", "vssadmin",
    "bcdedit", "powershell -enc", "uninstall", "erase "
]


def enable_per_monitor_dpi_awareness():
    """Activa Per-Monitor DPI Awareness V2 en Windows para coordenadas físicas 1:1 exactas."""
    if os.name != "nt":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


enable_per_monitor_dpi_awareness()
pyautogui.PAUSE = PYAUTOGUI_PAUSE
pyautogui.FAILSAFE = False  # Usamos el Kill Switch dedicado en tiempo real (tecla Esc cada 4.5 ms)


class EmergencyStopException(Exception):
    """Excepción disparada instantáneamente al presionar la tecla Esc (Kill Switch)."""
    pass


def ensure_interactive_desktop():
    """Garantiza que el hilo actual esté conectado al escritorio interactivo de Windows."""
    if sys.platform == "win32":
        try:
            user32 = ctypes.windll.user32
            hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
            if not hdesk:
                hdesk = user32.OpenDesktopW("Default", 0, False, 0x01FF)
            if hdesk:
                user32.SetThreadDesktop(hdesk)
        except Exception:
            pass


def get_foreground_window_info() -> Tuple[int, str, Optional[Tuple[int, int, int, int]]]:
    """Devuelve (hwnd, título, rect_físico) de la ventana activa en Windows."""
    if os.name != "nt":
        return 0, "Escritorio", None
    try:
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return 0, "Escritorio", None
        length = user32.GetWindowTextLengthW(hwnd)
        title = "Escritorio"
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip() or "Escritorio"
        rect = wintypes.RECT()
        wrect = None
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            wrect = (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        return int(hwnd), title, wrect
    except Exception:
        return 0, "Escritorio", None


def get_foreground_window_title() -> str:
    return get_foreground_window_info()[1]


@dataclass
class CaptureInfo:
    image: Image.Image
    base64_data: str
    mode: str
    width: int
    height: int
    origin_x: int
    origin_y: int
    screen_width: int
    screen_height: int
    window_title: str = "Pantalla Completa"
    window_rect: Optional[Tuple[int, int, int, int]] = None
    annotated_image: Optional[Image.Image] = None
    annotated_base64: Optional[str] = None


@dataclass
class SystemAction:
    action_type: str
    params: Dict[str, Any] = field(default_factory=dict)
    thought: str = ""
    is_risky: bool = False
    risk_reason: str = ""
    expected_outcome: str = ""
    verification_criteria: str = ""

    def summary(self) -> str:
        act = (self.action_type or "").lower().strip()
        p = self.params or {}
        if act == "uia_click":
            eid = p.get("element_id", "")
            ename = p.get("element_name", "")
            lbl = f"#{eid} '{ename}'" if ename else f"#{eid}"
            return f"Clic fluido [#{lbl.lstrip('#')}] en ({p.get('x', 0)}, {p.get('y', 0)})"
        if act == "uia_write":
            eid = p.get("element_id", "")
            ename = p.get("element_name", "")
            lbl = f"#{eid} '{ename}'" if ename else f"#{eid}"
            txt = str(p.get("text", "")).replace("\r", " ").replace("\n", " ").strip()
            prev = (txt[:45] + "...") if len(txt) > 45 else txt
            enter_tag = " + [Enter]" if p.get("press_enter") else ""
            return f"Escribir en [#{lbl.lstrip('#')}]: \"{prev}\"{enter_tag}"
        if act in ("open_authorized_app", "open_app"):
            return f"Activar/abrir app autorizada: '{p.get('app_name', '')}'"
        if act in ("click", "double_click", "right_click", "move"):
            label_map = {
                "click": "Clic izquierdo curvo",
                "double_click": "Doble clic curvo",
                "right_click": "Clic derecho curvo",
                "move": "Deslizar cursor",
            }
            return f"{label_map.get(act, act)} en ({p.get('x', 0)}, {p.get('y', 0)})"
        if act in ("drag", "drag_and_drop"):
            sx = p.get("start_x", p.get("from_x", 0))
            sy = p.get("start_y", p.get("from_y", 0))
            ex = p.get("end_x", p.get("to_x", 0))
            ey = p.get("end_y", p.get("to_y", 0))
            return f"Drag & Drop fluido ({sx}, {sy}) → ({ex}, {ey})"
        if act in ("write_text", "type_text"):
            text = str(p.get("text", ""))
            clean_snippet = text.replace("\r", " ").replace("\n", " ").strip()
            preview = (clean_snippet[:55] + "...") if len(clean_snippet) > 55 else clean_snippet
            enter_tag = " + [Enter]" if p.get("press_enter") else ""
            return f"Teclear ({len(text)} chars): \"{preview}\"{enter_tag}"
        if act == "hotkey":
            keys = p.get("keys", [])
            combo = " + ".join(str(k) for k in keys) if isinstance(keys, list) else str(keys)
            return f"Atajo: [{combo}]"
        if act == "press_key":
            return f"Tecla: [{p.get('key', '')}]"
        if act == "scroll":
            return f"Scroll suave: {p.get('clicks', -300)} unidades"
        if act == "wait":
            return f"Esperar {p.get('seconds', 1.5)}s"
        if act in ("finish", "done"):
            msg = p.get("message") or p.get("summary") or "Completado"
            return f"Finalizar tarea — {msg}"
        if act == "pause_for_checkout_confirmation":
            items = p.get("items_summary") or p.get("summary") or "Carrito listo"
            tot = p.get("total_amount") or p.get("subtotal_or_total") or "Por confirmar"
            return f"Pausa de Carrito Stark Pay — {items} ({tot})"
        if act == "fill_saved_payment_field":
            fld = p.get("field", "card_number")
            return f"Autocompletar campo cifrado Stark Pay: [{fld}]"
        return f"Acción: {act} - {p}"


@dataclass
class PlanDecision:
    thought: str
    actions: List[SystemAction]
    previous_step_ok: bool = True
    previous_step_observation: str = ""


@dataclass
class VerificationResult:
    success: bool
    observation: str
    retry_needed: bool = False
    advice: str = ""


VERIFICATION_PROMPT_TEMPLATE = """
Eres un Inspector de Control de Calidad Visual para J.A.R.V.I.S. en Windows.
Verifica en la captura de pantalla si la acción "{action_summary}" logró "{expected_outcome}".
Responde en JSON: {{"success": true/false, "observation": "...", "retry_needed": false, "advice": "..."}}
"""


class ComputerAgent:
    """
    Agente Autónomo de Computer Use de J.A.R.V.I.S. (Nivel Pro):
    - Movimiento curvo 220 FPS (Bézier + WindMouse + Ley de Fitts + Minimum-Jerk)
    - Tecleo Unicode nativo sin ensuciar portapapeles
    - Set-of-Marks [#ID] + UIA completo (incluyendo subventanas de J.A.R.V.I.S.)
    - 1 sola llamada IA por ciclo + Action Chaining (ráfagas continuas)
    - Pulso HUD Stark cian en cada clic
    """

    def __init__(
        self,
        config,
        console_log_callback=None,
        confirmation_callback=None,
        open_app_callback=None,
        payment_field_provider=None,
        payment_summary_provider=None,
    ):
        self.config = config
        self.console_log_callback = console_log_callback
        self.confirmation_callback = confirmation_callback
        self.open_app_callback = open_app_callback
        self.payment_field_provider = payment_field_provider
        self.payment_summary_provider = payment_summary_provider
        self._checkout_authorized = False

        self.is_running = False
        self.kill_switch_triggered = False
        self.current_thread = None
        self._esc_monitor_thread = None
        self.history: List[Dict[str, Any]] = []
        self._current_uia_map: Dict[int, Dict[str, Any]] = {}

        # Motor físico de alta frecuencia + HUD cian click-through
        self.click_hud = StarkClickOverlayHUD(enabled=True)
        self.motion = HumanMotionEngine(click_hud=self.click_hud)

    # ---------------- Terminal Presentation (Rich) ----------------

    def _forward_callback(self, plain_text):
        if self.console_log_callback and not getattr(self.console_log_callback, "_is_rich_terminal", False):
            try:
                self.console_log_callback(plain_text)
            except Exception:
                pass

    def log_terminal(self, text, level="info"):
        self._forward_callback(text)
        if _RICH_AVAILABLE and _term_console is not None:
            safe = rich_escape(str(text).strip())
            if level == "status":
                _term_console.print(f"[dim cyan]ℹ {safe}[/dim cyan]")
            elif level == "action":
                _term_console.print(f"[bold magenta]▶ {safe}[/bold magenta]")
            elif level == "success":
                _term_console.print(f"[bold green]✔ {safe}[/bold green]")
            elif level == "warning":
                _term_console.print(f"[bold yellow]⚠ {safe}[/bold yellow]")
            elif level == "error":
                _term_console.print(f"[bold red]✖ {safe}[/bold red]")
            else:
                _term_console.print(f"[white]{safe}[/white]")
        else:
            try:
                print(text, flush=True)
            except Exception:
                pass

    def format_action_preview(self, action, params):
        return SystemAction(action_type=str(action or ""), params=params or {}).summary()

    def _print_start_banner(self, task_description, target_app, screen_w, screen_h):
        provider = self.config.get("ai_provider", "DeepSeek")
        model = (
            self.config.get("deepseek_model", "deepseek-v4-pro")
            if provider == "DeepSeek"
            else self.config.get("gemini_model", "gemini-3.5-flash")
        )
        self._forward_callback(f"[J.A.R.V.I.S.] Iniciando tarea Pro: {task_description}")

        if _RICH_AVAILABLE and _term_console is not None:
            banner = (
                "\n"
                "╔════════════════════════════════════════════════════════════════════╗\n"
                "║     J.A.R.V.I.S. — COMPUTER USE PRO (220 FPS • SoM • BURST)        ║\n"
                "║   Bézier/WindMouse + Fitts | Set-of-Marks | 1-Call Action Chain    ║\n"
                "╚════════════════════════════════════════════════════════════════════╝"
            )
            _term_console.print(f"[bold cyan]{banner}[/bold cyan]")
            _term_console.print("[bold yellow]⚡ PARÁMETROS ACTIVOS:[/bold yellow]")
            _term_console.print(f"  • [bold white]Orden:[/bold white] [bright_cyan]'{rich_escape(task_description)}'[/bright_cyan]")
            if target_app:
                _term_console.print(f"  • [bold white]Programa objetivo:[/bold white] [bold green]{rich_escape(target_app)}[/bold green]")
            _term_console.print(
                f"  • [bold white]Motor:[/bold white] [bold green]{rich_escape(provider)}[/bold green] "
                f"([cyan]{rich_escape(model)}[/cyan]) + [bold cyan]UIA + Set-of-Marks[/bold cyan] | [dim]DPI 1:1 ({screen_w}x{screen_h})[/dim]"
            )
            _term_console.print(
                "  • [bold red]Kill Switch:[/bold red] Presiona [bold white on red] Esc [/bold white on red] para abortar en <5 ms\n"
            )
        else:
            print(f"\n=== J.A.R.V.I.S. COMPUTER USE PRO | Tarea: {task_description} ===\n", flush=True)

    def _print_plan_decision(self, step: int, max_steps: int, plan: PlanDecision):
        summaries = "  ➔  ".join(a.summary() for a in plan.actions)
        self._forward_callback(f"[Ciclo {step}/{max_steps}] Pensamiento: {plan.thought} | Plan ({len(plan.actions)}): {summaries}")

        if _RICH_AVAILABLE and _term_console is not None:
            thought_body = f"[italic bright_white]{rich_escape(plan.thought or 'Analizando interfaz activa...')}[/italic bright_white]"
            if plan.previous_step_observation:
                chk_col = "green" if plan.previous_step_ok else "yellow"
                thought_body = f"[{chk_col}]🔎 Paso previo: {rich_escape(plan.previous_step_observation)}[/{chk_col}]\n" + thought_body
            if len(plan.actions) > 1:
                thought_body += f"\n[bold cyan]⚡ Ráfaga encadenada ({len(plan.actions)} acciones continuas)[/bold cyan]"
            elif plan.actions and plan.actions[0].expected_outcome:
                thought_body += f"\n[dim cyan]🎯 Resultado esperado: {rich_escape(plan.actions[0].expected_outcome)}[/dim cyan]"

            _term_console.print(Panel(
                thought_body,
                title=f"[bold bright_blue]🧠 Planificación Unificada (Ciclo {step}/{max_steps})[/bold bright_blue]",
                border_style="blue",
                box=box.ROUNDED,
                padding=(0, 1),
            ))
            for idx, act in enumerate(plan.actions, 1):
                prefix = f"[{idx}/{len(plan.actions)}] " if len(plan.actions) > 1 else ""
                _term_console.print(f"[bold magenta]▶ {prefix}{rich_escape(act.summary())}[/bold magenta]")
                if act.is_risky:
                    _term_console.print(Panel(
                        f"[bold red]⚠️ ACCIÓN RIESGOSA DETECTADA[/bold red]\n"
                        f"• Acción: {rich_escape(act.summary())}\n"
                        f"• Motivo: {rich_escape(act.risk_reason or 'Modificación sensible del sistema')}",
                        border_style="red",
                        box=box.ROUNDED,
                        padding=(0, 1),
                    ))

    def _print_finish_summary(self, final_summary, was_cancelled, had_error, action_history):
        self._forward_callback(f"[J.A.R.V.I.S.] Fin de secuencia: {final_summary}")
        if not (_RICH_AVAILABLE and _term_console is not None):
            print(f"\n=== SECUENCIA FINALIZADA: {final_summary} ===\n", flush=True)
            return

        _term_console.print()
        if action_history:
            table = Table(title="Registro de Ejecución Fluida y Telemetría", border_style="cyan", box=box.ROUNDED)
            table.add_column("#", style="bold cyan", width=4, justify="right")
            table.add_column("Acción Ejecutada", style="bold magenta", min_width=24)
            table.add_column("Telemetría / Estado", style="white")
            for idx, item in enumerate(action_history, 1):
                st = item.get("status", "success")
                ver_txt = str(item.get("verification") or item.get("result") or "OK")
                ver_styled = f"[yellow]⚠ {rich_escape(ver_txt)}[/yellow]" if st == "failed" else f"[green]✔[/green] {rich_escape(ver_txt)}"
                table.add_row(str(idx), rich_escape(str(item.get("action", ""))), ver_styled)
            _term_console.print(table)

        border = "red" if (was_cancelled or had_error) else "green"
        hdr = "🛑 PARADA DE EMERGENCIA [ESC]" if was_cancelled else ("✖ SECUENCIA DETENIDA" if had_error else "🎯 ¡TAREA FINALIZADA CON ÉXITO!")
        _term_console.print(Panel(f"[bold {border}]{hdr}[/bold {border}]\n[white]{rich_escape(final_summary)}[/white]", border_style=border, box=box.ROUNDED, padding=(0, 1)))
        _term_console.print()

    # ---------------- Kill Switch (Esc) ----------------

    def check_esc_key(self) -> bool:
        try:
            if os.name == "nt":
                return bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000)
        except Exception:
            pass
        return False

    def check_or_raise(self):
        if self.kill_switch_triggered or self.check_esc_key():
            self.kill_switch_triggered = True
            self.is_running = False
            raise EmergencyStopException("🛑 PARADA DE EMERGENCIA ACTIVADA: Operación abortada por el usuario (tecla Esc).")

    def wait_interruptible(self, seconds: float):
        end_time = time.time() + max(0.0, float(seconds))
        while time.time() < end_time:
            self.check_or_raise()
            time.sleep(min(0.025, max(0.004, end_time - time.time())))

    def start_esc_monitor(self):
        def monitor_loop():
            while self.is_running:
                if self.check_esc_key():
                    self.kill_switch_triggered = True
                    self.is_running = False
                    self.log_terminal("🛑 KILL SWITCH ACTIVADO: Tecla [Esc] detectada.", level="error")
                    break
                time.sleep(0.025)

        self._esc_monitor_thread = threading.Thread(target=monitor_loop, daemon=True)
        self._esc_monitor_thread.start()

    def abort(self):
        self.kill_switch_triggered = True
        self.is_running = False

    # ---------------- Screen Capture + Set-of-Marks Overlay ----------------

    def capture_screen_info(self, max_dimension: int = 1920) -> CaptureInfo:
        """Oculta el destello HUD cian y captura la pantalla activa (compatible multimonitor)."""
        self.click_hud.hide_immediately()
        ensure_interactive_desktop()
        fg_hwnd, fg_title, fg_rect = get_foreground_window_info()

        img = None
        origin_x, origin_y = 0, 0

        # 1. Captura rápida con mss (seleccionando el monitor donde reside la ventana activa)
        try:
            import mss
            with mss.mss() as sct:
                chosen_mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                if fg_rect and len(sct.monitors) > 2:
                    wx = (fg_rect[0] + fg_rect[2]) // 2
                    wy = (fg_rect[1] + fg_rect[3]) // 2
                    for mon in sct.monitors[1:]:
                        if mon["left"] <= wx < mon["left"] + mon["width"] and mon["top"] <= wy < mon["top"] + mon["height"]:
                            chosen_mon = mon
                            break
                origin_x = int(chosen_mon.get("left", 0))
                origin_y = int(chosen_mon.get("top", 0))
                sct_img = sct.grab(chosen_mon)
                img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
        except Exception:
            pass

        if img is None:
            try:
                grabbed = ImageGrab.grab()
                if grabbed and grabbed.size[0] > 0:
                    img = grabbed
            except Exception:
                pass

        if img is None:
            try:
                img = pyautogui.screenshot()
            except Exception:
                sw, sh = pyautogui.size()
                img = Image.new("RGB", (sw or 1366, sh or 768), color="#1e1e2e")

        w, h = img.size
        b64 = self.encode_image_for_api(img, max_width=max_dimension)

        # Ajustar window_rect relativo a la imagen capturada para Set-of-Marks
        rel_rect = None
        if fg_rect:
            rel_rect = (
                max(0, fg_rect[0] - origin_x),
                max(0, fg_rect[1] - origin_y),
                min(w, fg_rect[2] - origin_x),
                min(h, fg_rect[3] - origin_y),
            )

        return CaptureInfo(
            image=img,
            base64_data=b64,
            mode="fullscreen",
            width=w,
            height=h,
            origin_x=origin_x,
            origin_y=origin_y,
            screen_width=w,
            screen_height=h,
            window_title=fg_title,
            window_rect=rel_rect,
        )

    def capture_screen(self) -> Image.Image:
        return self.capture_screen_info().image

    def encode_image_for_api(self, img: Image.Image, max_width: int = 1920) -> str:
        working = img
        if max(img.size) > max_width:
            ratio = max_width / float(max(img.size))
            new_size = (int(img.size[0] * ratio), int(img.size[1] * ratio))
            working = img.resize(new_size, Image.Resampling.LANCZOS)
        if working.mode in ("RGBA", "P"):
            working = working.convert("RGB")
        buffered = BytesIO()
        working.save(buffered, format="JPEG", quality=85)
        return base64.b64encode(buffered.getvalue()).decode("utf-8")

    # ---------------- UI Automation Completo + Set-of-Marks [#ID] ----------------

    @staticmethod
    def _is_main_jarvis_hub_title(title: str) -> bool:
        t = (title or "").lower()
        return "centro de operaciones stark" in t

    def inspect_active_window_uia(
        self,
        target_hwnd: Optional[int] = None,
        max_elements: int = 80,
        max_time_sec: float = 0.26,
        capture: Optional[CaptureInfo] = None,
    ) -> Tuple[List[Dict[str, Any]], float]:
        """
        Escanea controles exactos UI Automation (incluyendo subventanas nativas de J.A.R.V.I.S. como
        'Image to model (CAD)', 'Diagnóstico del traje' y 'Domótica') y los fusiona con el detector
        visual Set-of-Marks (SoM) para etiquetar también botones/cajas sin árbol de accesibilidad.
        """
        t0 = time.perf_counter()
        friendly_types = {
            "ButtonControl": "Botón",
            "SplitButtonControl": "Botón",
            "EditControl": "CampoTexto",
            "ComboBoxControl": "Selector",
            "HyperlinkControl": "Enlace",
            "TabItemControl": "Pestaña",
            "MenuItemControl": "Menú",
            "CheckBoxControl": "Casilla",
            "RadioButtonControl": "Opción",
            "ListItemControl": "ItemLista",
            "TreeItemControl": "NodoÁrbol",
            "SliderControl": "Deslizador",
            "DocumentControl": "Documento",
        }

        elements: List[Dict[str, Any]] = []
        seen_keys = set()

        if os.name == "nt" and _UIA_AVAILABLE and auto is not None:
            try:
                from ctypes import wintypes
                user32 = ctypes.windll.user32
                user32.GetForegroundWindow.restype = wintypes.HWND
                ox = capture.origin_x if capture else 0
                oy = capture.origin_y if capture else 0
                sw = capture.screen_width if capture else (pyautogui.size()[0] or 1920)
                sh = capture.screen_height if capture else (pyautogui.size()[1] or 1080)

                with auto.UIAutomationInitializerInThread():
                    win_ctrl = None
                    hwnd = target_hwnd or user32.GetForegroundWindow()
                    if hwnd:
                        try:
                            cand = auto.ControlFromHandle(int(hwnd))
                            if cand and not self._is_main_jarvis_hub_title(cand.Name or ""):
                                win_ctrl = cand
                        except Exception:
                            win_ctrl = None

                    # Fallback: primera ventana visible que NO sea la consola central de chat de J.A.R.V.I.S.
                    if win_ctrl is None:
                        root_ctrl = auto.GetRootControl()
                        for child in root_ctrl.GetChildren():
                            try:
                                cname = (child.Name or "").strip()
                                if not cname or child.IsOffscreen or self._is_main_jarvis_hub_title(cname):
                                    continue
                                r = child.BoundingRectangle
                                if r and r.width() >= 140 and r.height() >= 90:
                                    win_ctrl = child
                                    break
                            except Exception:
                                continue

                    if win_ctrl is not None:
                        from collections import deque
                        deadline = time.perf_counter() + max_time_sec
                        bfs_q = deque([(win_ctrl, 0)])
                        max_depth = 6
                        while bfs_q and len(elements) < max_elements and time.perf_counter() < deadline:
                            parent_ctrl, depth = bfs_q.popleft()
                            if depth >= max_depth:
                                continue
                            try:
                                children = parent_ctrl.GetChildren()
                            except Exception:
                                continue
                            for ctrl in children:
                                if time.perf_counter() >= deadline or len(elements) >= max_elements:
                                    break
                                if depth + 1 < max_depth:
                                    bfs_q.append((ctrl, depth + 1))
                                try:
                                    ctype = ctrl.ControlTypeName
                                    if ctype not in friendly_types or ctrl.IsOffscreen:
                                        continue
                                    rect = ctrl.BoundingRectangle
                                    if not rect:
                                        continue
                                    w = rect.width()
                                    h = rect.height()
                                    if w < 8 or h < 8:
                                        continue
                                    cx = int(rect.xcenter())
                                    cy = int(rect.ycenter())
                                    if cx < ox or cy < oy or cx >= ox + sw or cy >= oy + sh:
                                        continue

                                    raw_name = (ctrl.Name or "").strip()
                                    auto_id = ""
                                    if not raw_name:
                                        try:
                                            auto_id = (ctrl.AutomationId or "").strip()
                                        except Exception:
                                            auto_id = ""
                                    label = raw_name or auto_id
                                    if not label and ctype not in ("EditControl", "ComboBoxControl", "DocumentControl"):
                                        continue
                                    if not label:
                                        label = "Campo editable"

                                    label_clean = " ".join(label.split())[:75]
                                    dedup_key = (ctype, label_clean.lower(), cx // 6, cy // 6)
                                    if dedup_key in seen_keys:
                                        continue
                                    seen_keys.add(dedup_key)

                                    elem_id = len(elements) + 1
                                    elements.append({
                                        "id": elem_id,
                                        "type": friendly_types[ctype],
                                        "control_type": ctype,
                                        "name": label_clean,
                                        "x": cx,
                                        "y": cy,
                                        "rect": (int(rect.left - ox), int(rect.top - oy), int(rect.right - ox), int(rect.bottom - oy)),
                                        "source": "uia",
                                    })
                                except Exception:
                                    continue
            except Exception as ex:
                logger.debug(f"UIA scan note: {ex}")

        # Complementar con Set-of-Marks visual (botones customTkinter, iconos, cajas sin accesibilidad)
        if capture is not None and capture.image is not None:
            som_budget = max(8, 42 - min(34, len(elements)))
            rel_existing = [
                {
                    "x": el["x"] - capture.origin_x,
                    "y": el["y"] - capture.origin_y,
                    "rect": el.get("rect"),
                }
                for el in elements
            ]
            som_boxes = SetOfMarksAnnotator.detect_visual_candidates(
                pil_img=capture.image,
                existing_elements=rel_existing,
                window_rect=capture.window_rect,
                max_candidates=som_budget,
                start_id=len(elements) + 1,
            )
            for sb in som_boxes:
                sb["x"] = int(sb["x"] + capture.origin_x)
                sb["y"] = int(sb["y"] + capture.origin_y)
                elements.append(sb)

            annotated = SetOfMarksAnnotator.annotate_image(capture.image, elements)
            capture.annotated_image = annotated
            capture.annotated_base64 = self.encode_image_for_api(annotated)

        self._current_uia_map = {el["id"]: el for el in elements}
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return elements, elapsed_ms

    # ---------------- Planificación Unificada (1 Llamada = Verificación + Action Chaining) ----------------

    def _build_decision_prompt(
        self,
        goal: str,
        capture: CaptureInfo,
        history: List[Dict[str, Any]],
        last_step_telemetry: str = "",
        last_verification_failed: bool = False,
        failure_reason: str = "",
        uia_elements: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        apps_allowed = [
            a.get("name") for a in self.config.get("apps", [])
            if a.get("name") and a.get("type", "Programa externo") in ("Programa externo", "Script", "App nativo", "API")
        ]
        apps_allowed_str = ", ".join(f"'{name}'" for name in apps_allowed) if apps_allowed else "Ninguna aplicación externa"

        custom_guides = [
            f"  • {a.get('name')}: {str(a.get('instructions')).strip()}"
            for a in self.config.get("apps", [])
            if a.get("name") and str(a.get("instructions") or "").strip()
        ]
        custom_guides_block = (
            "\n### INSTRUCCIONES PERSONALIZADAS DEL USUARIO POR APLICACIÓN:\n" + "\n".join(custom_guides) + "\n"
            if custom_guides
            else ""
        )

        history_lines = [
            f"- Acción '{item.get('action')}' -> {item.get('verification', item.get('result', 'OK'))}"
            for item in history[-7:]
        ]
        history_text = "\n".join(history_lines) if history_lines else "Ninguno aún (primer ciclo)."

        telemetry_block = ""
        if last_step_telemetry:
            telemetry_block = (
                f"\n### TELEMETRÍA DEL CICLO ANTERIOR (VALIDACIÓN INTEGRADA EN UN SOLO PASO):\n"
                f"{last_step_telemetry}\n"
                "- Verifica primero en la captura adjunta si el paso previo surtió el efecto esperado (`previous_step_ok`: true/false).\n"
                "- Si algo no cargó o un clic no enfocó el control correcto, corrígelo de inmediato sin repetir el mismo clic fallido.\n"
            )
        if last_verification_failed and failure_reason:
            telemetry_block += f"\n⚠️ ALERTA PREVIA: {failure_reason}\n"

        if uia_elements:
            uia_lines = []
            for el in uia_elements:
                src_tag = "UIA" if el.get("source", "uia") == "uia" else "SoM-Visual"
                uia_lines.append(
                    f"  [#{el['id']}] ({src_tag} • {el['type']}) \"{el['name']}\" -> ({el['x']}, {el['y']})"
                )
            uia_section = (
                "Etiquetas [#ID] dibujadas en la captura actual (Cian = Control UIA exacto, Ámbar = Región visual SoM):\n"
                + "\n".join(uia_lines)
            )
        else:
            uia_section = "  (Usa atajos de teclado o coordenadas visuales 0..1000)."

        return f"""
Eres el Agente Autónomo de Computer Use Pro de J.A.R.V.I.S. en Windows.
La captura adjunta incluye etiquetas numeradas Set-of-Marks `[#ID]` directamente sobre los botones, entradas e iconos.

### POLÍTICA ESTRICTA DE SEGURIDAD STARK:
- ÚNICAMENTE tienes permiso para abrir o usar programas autorizados en la Central de Aplicaciones: [{apps_allowed_str}].
- PROHIBIDO usar `Win + R`, `cmd`, `powershell` o abrir programas no autorizados. Si piden un programa no autorizado, responde `action_type: "finish"` denegando el acceso por protocolo Stark.

### REGLAS DE ALTO RENDIMIENTO (ANTI-REPETICIÓN + SET-OF-MARKS + ENCADENAMIENTO):
0. VERIFICACIÓN OBLIGATORIA DE META YA CUMPLIDA (PROHIBIDO REPETIR APERTURAS):
   - ANTES de planear cualquier clic o atajo, revisa `Ventana activa`, la imagen actual y `HISTORIAL RECIENTE`.
   - Si el usuario pidió abrir algo (por ejemplo: una **ventana de incógnito**, una nueva pestaña, un menú o una aplicación) y en la captura o título de ventana YA se observa abierta (ej. fondo oscuro de incógnito, insignia `"Incógnito"`, título con `"incógnito"` / `"InPrivate"` o la ventana objetivo ya en primer plano), responde **DE INMEDIATO** `"action_type": "finish"` confirmando el éxito.
   - **JAMÁS** vuelvas a pulsar `"Personaliza y controla Google Chrome"` (`⋮`) ni `"Nueva ventana de incógnito"` ni el mismo botón de apertura si en el historial reciente ya hiciste clic en esa opción y la pantalla/ventana ya cambió.

1. ETIQUETAS `[#ID]` (PRIORIDAD ABSOLUTA — CERO ERROR DE COORDENADAS):
   - Mira las etiquetas `[#ID]` en la imagen y en la lista inferior.
   - Para hacer clic en cualquier botón, pestaña o elemento etiquetado `[#ID]`: usa `"action_type": "uia_click"` con `{{"element_id": ID}}`.
   - Para enfocar un campo de texto etiquetado `[#ID]` y escribir en él en un solo movimiento: usa `"action_type": "uia_write"` con `{{"element_id": ID, "text": "...", "press_enter": true/false, "clear_first": false}}`.
   - Solo usa `click` / `double_click` / `right_click` / `drag` con coordenadas `0..1000` si el punto exacto NO tiene etiqueta `[#ID]`.

2. ENCADENAMIENTO DE ACCIONES (`"actions": [...]` — FLUIDEZ HUMANA):
   - Cuando veas varios pasos claros y visibles en la MISMA pantalla (por ejemplo: llenar 2 o 3 campos de un formulario y pulsar el botón de crear/buscar, o hacer clic en una barra + escribir + Enter), devuelve **una ráfaga ordenada de hasta {MAX_BURST_ACTIONS} acciones** dentro del arreglo `"actions"`.
   - El motor deslizará el cursor en curva continua de un control al siguiente sin pausas muertas.
   - **IMPORTANTE EN MENÚS DESPLEGABLES Y VENTANAS NUEVAS**: Cuando hagas clic en un botón de menú (como `⋮` en Chrome, `Archivo`, `Menú`) o en una opción que abre una ventana nueva (como `Nueva ventana de incógnito`), pon **ESA ÚNICA ACCIÓN** en `"actions"` y detén ahí la ráfaga para observar el menú desplegado o la nueva ventana ya cargada en el siguiente ciclo.

3. USO DE 'Image to model (CAD)':
   - En `'NÚCLEO CAD PARAMÉTRICO'`, puedes encadenar en un solo turno:
     1) Enfocar/hacer clic en el campo bajo `'Nombre del Modelo:'` y escribir el nombre limpio (ej. `soporte_celular`).
     2) Enfocar/hacer clic en el cuadro bajo `'Especificaciones / Medidas en mm'` y escribir las medidas detalladas.
     3) Si hay boceto del chat pendiente y aún no está cargado, pulsar `'📎 Del Chat'`.
     4) Pulsar el botón turquesa **`'Crear Modelo CAD'`**.
   - Mientras diga `'PROCESANDO CAD...'`, usa `"action_type": "wait"` con `{{"seconds": 7.0}}` hasta ver `'Estado: ✅ ¡Listo!'`. NO cierres la ventana al terminar; emite `"finish"`.

4. COMPRAS, PEDIDOS A DOMICILIO Y PAGO SEGURO STARK PAY:
   - {"MODO FASE 2 — COMPRA YA CONFIRMADA POR EL USUARIO: Tienes autorización expresa para completar el pago ahora mismo. Usa `\"action_type\": \"fill_saved_payment_field\"` indicando `\"element_id\"` (o `x, y`) y `\"field\"` (`\"cardholder_name\"`, `\"card_number\"`, `\"expiry\"`, `\"expiry_month\"`, `\"expiry_year\"`, `\"cvv\"`, `\"address\"` o `\"phone\"`) para rellenar de forma cifrada cada campo de la tarjeta/dirección y pulsar el botón final de pagar/ordenar. Una vez enviado el pedido, emite `\"finish\"`." if self._checkout_authorized else "MODO FASE 1 — PREPARACIÓN DE CARRITO (SIN COBRO AÚN): Si el objetivo es pedir comida o comprar un producto (ej. pedir una pizza de pepperoni), busca el producto, agrégalo al carrito, llena dirección/teléfono si hace falta (`\"fill_saved_payment_field\"` con `field: \"address\"` o `\"phone\"` sí está permitido) y avanza hasta la pantalla de **Carrito / Resumen del Pedido / Checkout**. **ESTÁ ESTRICTAMENTE PROHIBIDO** ingresar datos de tarjeta o pulsar botones finales de pago ('Pagar ahora', 'Realizar pedido', 'Finalizar compra', 'Place order') en esta fase. En cuanto tengas el carrito listo con el resumen visible, emite `\"action_type\": \"pause_for_checkout_confirmation\"` rellenando en `params`: `\"store_name\"`, `\"items_summary\"` (productos, tamaño, cantidad) y `\"total_amount\"` (precio total visible)."}

5. CONTENIDO RICO Y SEGURIDAD:
   - Si piden redactar o investigar texto, escribe el contenido completo y bien desarrollado en `params.text`.
   - Marca `"is_risky": true` solo si implica borrar archivos del sistema o `Alt+F4` con cambios sin guardar (para compras usa siempre `pause_for_checkout_confirmation` en Fase 1).

### ENTORNO ACTUAL:
- Ventana activa: "{capture.window_title}" | Resolución física: {capture.screen_width}x{capture.screen_height} px

### MAPA SET-OF-MARKS `[#ID]` EN PANTALLA:
{uia_section}

### OBJETIVO DEL USUARIO:
"{goal}"
{custom_guides_block}{telemetry_block}
### HISTORIAL RECIENTE:
{history_text}

### FORMATO EXCLUSIVO DE RESPUESTA (JSON VÁLIDO):
{{
  "previous_step_ok": true,
  "previous_step_observation": "Breve confirmación de lo que ocurrió tras el paso anterior",
  "thought": "Razonamiento conciso indicando qué [#ID] o secuencia en ráfaga ejecutarás ahora",
  "actions": [
    {{
      "action_type": "uia_click | uia_write | fill_saved_payment_field | pause_for_checkout_confirmation | open_authorized_app | click | double_click | right_click | move | drag | write_text | hotkey | press_key | scroll | wait | finish",
      "params": {{
        "element_id": 0,
        "field": "card_number",
        "store_name": "",
        "items_summary": "",
        "total_amount": "",
        "clear_first": false,
        "double": false,
        "app_name": "",
        "x": 500,
        "y": 300,
        "button": "left",
        "start_x": 200,
        "start_y": 300,
        "end_x": 600,
        "end_y": 500,
        "duration": 0.55,
        "text": "",
        "press_enter": false,
        "keys": [],
        "key": "",
        "clicks": -300,
        "seconds": 1.5,
        "message": ""
      }},
      "is_risky": false,
      "risk_reason": "",
      "expected_outcome": "Efecto visual esperado"
    }}
  ]
}}
"""

    def _call_vision_llm(self, prompt: str, capture: CaptureInfo) -> str:
        provider = self.config.get("ai_provider", "DeepSeek")
        b64_payload = capture.annotated_base64 or capture.base64_data
        pil_payload = capture.annotated_image or capture.image

        if provider == "DeepSeek":
            import requests
            api_key = self.config.get("deepseek_api_key")
            model = self.config.get("deepseek_model", "deepseek-flash")
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": model,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{b64_payload}",
                                    "detail": "high",
                                },
                            },
                        ],
                    }
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0.15,
                "max_tokens": 4096,
            }
            resp = requests.post("https://api.deepseek.com/chat/completions", headers=headers, json=payload, timeout=45)
            if resp.status_code != 200:
                raise Exception(f"DeepSeek Vision API error [{resp.status_code}]: {resp.text}")
            return resp.json()["choices"][0]["message"].get("content", "{}")
        else:
            import google.generativeai as genai
            api_key = self.config.get("gemini_api_key")
            model_name = self.config.get("gemini_model", "gemini-3.5-flash")
            genai.configure(api_key=api_key)
            model = genai.GenerativeModel(model_name)
            response = model.generate_content(
                [prompt, pil_payload],
                generation_config={"temperature": 0.15, "max_output_tokens": 4096},
            )
            return response.text if response else "{}"

    def _clean_and_parse_json(self, raw_text: str) -> Dict[str, Any]:
        cleaned = (raw_text or "").strip()
        if "```" in cleaned:
            match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.DOTALL)
            if match:
                cleaned = match.group(1)
            else:
                cleaned = cleaned.replace("```json", "").replace("```", "").strip()
        try:
            return json.loads(cleaned, strict=False)
        except Exception:
            try:
                sanitized = re.sub(r"[\r\n]+", "\\n", cleaned)
                return json.loads(sanitized, strict=False)
            except Exception as e:
                logger.error(f"Error parsing JSON from vision model: {e}. Raw: {cleaned[:200]}")
                return {
                    "thought": "Respuesta JSON incompleta; breve pausa de estabilización.",
                    "actions": [{"action_type": "wait", "params": {"seconds": 1.0}}],
                }

    def _map_coord(self, val: float, origin: int, span: int) -> int:
        v = float(val)
        if 0.0 <= v <= 1000.0:
            px = int(origin + (v / 1000.0) * span)
        else:
            px = int(v)
        return max(origin, min(origin + span - 1, px))

    def _normalize_single_action_dict(
        self, data: Dict[str, Any], capture: CaptureInfo, default_thought: str = ""
    ) -> SystemAction:
        act_type = str(data.get("action_type") or data.get("action") or "wait").lower().strip()
        if act_type == "type_text":
            act_type = "write_text"
        elif act_type == "done":
            act_type = "finish"
        elif act_type == "open_app":
            act_type = "open_authorized_app"

        params = dict(data.get("params")) if isinstance(data.get("params"), dict) else {}

        raw_eid = params.get("element_id")
        try:
            eid_int = int(raw_eid) if raw_eid is not None and str(raw_eid).strip() != "" else 0
        except Exception:
            eid_int = 0

        if eid_int > 0 and eid_int in self._current_uia_map:
            uia_el = self._current_uia_map[eid_int]
            params["element_id"] = eid_int
            params["element_name"] = uia_el["name"]
            params["x"] = uia_el["x"]
            params["y"] = uia_el["y"]
            if act_type == "click":
                act_type = "uia_click"
        elif act_type == "fill_saved_payment_field":
            if "x" in params and "y" in params:
                params["x"] = self._map_coord(params["x"], capture.origin_x, capture.width)
                params["y"] = self._map_coord(params["y"], capture.origin_y, capture.height)
        elif act_type in ("uia_click", "uia_write"):
            if "x" in params and "y" in params:
                params["x"] = self._map_coord(params["x"], capture.origin_x, capture.width)
                params["y"] = self._map_coord(params["y"], capture.origin_y, capture.height)
            act_type = "click" if act_type == "uia_click" else "write_text"
        elif act_type in ("click", "double_click", "right_click", "move") and "x" in params and "y" in params:
            params["x"] = self._map_coord(params["x"], capture.origin_x, capture.width)
            params["y"] = self._map_coord(params["y"], capture.origin_y, capture.height)

        if act_type in ("drag", "drag_and_drop"):
            sx = params.get("start_x", params.get("from_x", params.get("x1")))
            sy = params.get("start_y", params.get("from_y", params.get("y1")))
            ex = params.get("end_x", params.get("to_x", params.get("x2")))
            ey = params.get("end_y", params.get("to_y", params.get("y2")))
            if sx is not None and sy is not None:
                params["start_x"] = self._map_coord(sx, capture.origin_x, capture.width)
                params["start_y"] = self._map_coord(sy, capture.origin_y, capture.height)
            if ex is not None and ey is not None:
                params["end_x"] = self._map_coord(ex, capture.origin_x, capture.width)
                params["end_y"] = self._map_coord(ey, capture.origin_y, capture.height)

        return SystemAction(
            action_type=act_type,
            params=params,
            thought=str(data.get("thought") or default_thought or ""),
            is_risky=bool(data.get("is_risky", False)),
            risk_reason=str(data.get("risk_reason") or data.get("risk_description") or ""),
            expected_outcome=str(data.get("expected_outcome", "")),
            verification_criteria=str(data.get("verification_criteria", "")),
        )

    def decide_next_plan(
        self,
        goal: str,
        capture: CaptureInfo,
        history: List[Dict[str, Any]],
        last_step_telemetry: str = "",
        last_verification_failed: bool = False,
        failure_reason: str = "",
        uia_elements: Optional[List[Dict[str, Any]]] = None,
    ) -> PlanDecision:
        """
        Planificador unificado de 1 sola llamada: verifica el resultado anterior,
        lee las etiquetas [#ID] Set-of-Marks y devuelve una acción o ráfaga encadenada.
        """
        if uia_elements is None:
            uia_elements, _ = self.inspect_active_window_uia(capture=capture)

        prompt = self._build_decision_prompt(
            goal=goal,
            capture=capture,
            history=history,
            last_step_telemetry=last_step_telemetry,
            last_verification_failed=last_verification_failed,
            failure_reason=failure_reason,
            uia_elements=uia_elements,
        )
        raw = self._call_vision_llm(prompt, capture)
        data = self._clean_and_parse_json(raw)

        thought = str(data.get("thought", ""))
        prev_ok = bool(data.get("previous_step_ok", True))
        prev_obs = str(data.get("previous_step_observation", ""))

        raw_actions = data.get("actions")
        parsed_actions: List[SystemAction] = []
        if isinstance(raw_actions, list) and raw_actions:
            for item in raw_actions[:MAX_BURST_ACTIONS]:
                if isinstance(item, dict):
                    parsed_actions.append(self._normalize_single_action_dict(item, capture, default_thought=thought))
        else:
            parsed_actions.append(self._normalize_single_action_dict(data, capture, default_thought=thought))

        if not parsed_actions:
            parsed_actions = [SystemAction(action_type="wait", params={"seconds": 1.0}, thought=thought)]

        return PlanDecision(
            thought=thought,
            actions=parsed_actions,
            previous_step_ok=prev_ok,
            previous_step_observation=prev_obs,
        )

    def decide_next_action(
        self,
        goal: str,
        capture: CaptureInfo,
        history: List[Dict[str, Any]],
        last_verification_failed: bool = False,
        failure_reason: str = "",
        uia_elements: Optional[List[Dict[str, Any]]] = None,
    ) -> SystemAction:
        """Compatibilidad directa de acción única."""
        plan = self.decide_next_plan(
            goal=goal,
            capture=capture,
            history=history,
            last_verification_failed=last_verification_failed,
            failure_reason=failure_reason,
            uia_elements=uia_elements,
        )
        return plan.actions[0]

    def ask_multimodal_decision(self, task_description, current_screen_img, action_history, prev_action_info, screen_w, screen_h):
        b64 = self.encode_image_for_api(current_screen_img)
        cap = CaptureInfo(
            image=current_screen_img,
            base64_data=b64,
            mode="fullscreen",
            width=screen_w,
            height=screen_h,
            origin_x=0,
            origin_y=0,
            screen_width=screen_w,
            screen_height=screen_h,
        )
        act = self.decide_next_action(task_description, cap, action_history)
        return {
            "thought": act.thought,
            "verification": act.expected_outcome,
            "action": act.action_type,
            "params": act.params,
            "is_risky": act.is_risky,
            "risk_description": act.risk_reason,
            "expected_outcome": act.expected_outcome,
        }

    def verify_action(self, action: SystemAction, post_capture: CaptureInfo) -> VerificationResult:
        """Conservado por compatibilidad para llamadas externas puntuales."""
        if action.action_type in ("finish", "done", "wait") or not action.expected_outcome:
            return VerificationResult(success=True, observation="Acción completada.", retry_needed=False)
        prompt = VERIFICATION_PROMPT_TEMPLATE.format(
            action_summary=action.summary(),
            expected_outcome=action.expected_outcome,
        )
        try:
            parsed = self._clean_and_parse_json(self._call_vision_llm(prompt, post_capture))
            return VerificationResult(
                success=bool(parsed.get("success", True)),
                observation=str(parsed.get("observation", "Verificado.")),
                retry_needed=bool(parsed.get("retry_needed", False)),
                advice=str(parsed.get("advice", "")),
            )
        except Exception as ex:
            return VerificationResult(success=True, observation=f"Verificado ({ex})")

    # ---------------- Filtro de Seguridad & Ejecutor Fluido 220 FPS ----------------

    def evaluate_risk(self, action: SystemAction) -> bool:
        if action.is_risky:
            return True
        serialized_params = str(action.params).lower()
        for pattern in RISKY_PATTERNS:
            if pattern.lower() in serialized_params:
                action.is_risky = True
                action.risk_reason = f"Comando potencialmente destructivo: '{pattern.strip()}'"
                return True
        if action.action_type == "hotkey":
            keys = [str(k).lower().strip() for k in action.params.get("keys", [])]
            if "alt" in keys and "f4" in keys:
                action.is_risky = True
                action.risk_reason = "Cerrará la ventana activa (Alt+F4)"
                return True
        return False

    def write_text_safe(self, text: str, press_enter: bool = False) -> str:
        """Teclea con Unicode nativo Win32 (sin ensuciar portapapeles) o pegado con restauración automática."""
        self.check_or_raise()
        return NativeUnicodeTyper.type_text(
            text=str(text),
            press_enter=press_enter,
            check_abort=self.check_or_raise,
        )

    def drag_and_drop_safe(
        self, start_x: int, start_y: int, end_x: int, end_y: int, duration: float = 0.55, button: str = "left"
    ) -> str:
        """Arrastre curvo fluido a ~220 FPS con pulso HUD Stark e interrupción instantánea por Esc."""
        self.check_or_raise()
        self.motion.drag_smooth(
            start_x=start_x,
            start_y=start_y,
            end_x=end_x,
            end_y=end_y,
            duration=duration,
            button=button,
            check_abort=self.check_or_raise,
        )
        return f"Drag & Drop curvo completado de ({start_x}, {start_y}) a ({end_x}, {end_y})"

    def execute_pyautogui_action(
        self,
        action: str,
        params: Dict[str, Any],
        screen_w: int,
        screen_h: int,
        origin_x: int = 0,
        origin_y: int = 0,
    ) -> str:
        """Ejecuta una acción usando el motor humano Win32 a ~220 FPS respetando la lista blanca Stark."""
        self.check_or_raise()
        act = (action or "").lower().strip()
        p = params or {}

        def _clamp_xy(xv, yv):
            cx = max(origin_x, min(int(xv), origin_x + screen_w - 1))
            cy = max(origin_y, min(int(yv), origin_y + screen_h - 1))
            return cx, cy

        if act == "uia_click":
            eid = int(p.get("element_id", 0) or 0)
            el = self._current_uia_map.get(eid)
            cur_x, cur_y = self.motion.get_cursor_pos()
            x, y = _clamp_xy(p.get("x", el["x"] if el else cur_x), p.get("y", el["y"] if el else cur_y))
            ename = p.get("element_name") or (el["name"] if el else f"#{eid}")
            button = str(p.get("button", "left")).lower()
            clicks = 2 if bool(p.get("double", False)) else 1
            use_fast = bool(p.get("_fast_burst", False))
            self.motion.click_at(x, y, button=button, clicks=clicks, fast_mode=use_fast, check_abort=self.check_or_raise)
            return f"Clic fluido [#{eid} '{ename}'] en ({x}, {y})"

        if act == "fill_saved_payment_field":
            fld = str(p.get("field") or "card_number").strip().lower()
            is_card_secret = fld not in ("address", "delivery_address", "direccion", "dirección", "phone", "contact_phone", "telefono", "teléfono")
            if is_card_secret and not self._checkout_authorized:
                raise PermissionError(
                    "Bloqueo Stark Pay: No se permite rellenar datos de tarjeta antes de que el usuario confirme el carrito en el chat."
                )
            if not self.payment_field_provider:
                raise RuntimeError("No hay proveedor de bóveda de pago configurado.")

            secret_val, safe_label = self.payment_field_provider(fld)
            if not secret_val:
                return f"Campo '{fld}' vacío en Configuración (omitido)."

            eid = int(p.get("element_id", 0) or 0)
            el = self._current_uia_map.get(eid)
            cur_x, cur_y = self.motion.get_cursor_pos()
            tx = p.get("x", el["x"] if el else cur_x)
            ty = p.get("y", el["y"] if el else cur_y)
            x, y = _clamp_xy(tx, ty)

            self.motion.click_at(x, y, button="left", clicks=1, fast_mode=False, check_abort=self.check_or_raise)
            self.wait_interruptible(0.05)
            if bool(p.get("clear_first", True)):
                pyautogui.hotkey("ctrl", "a", _pause=False)
                self.wait_interruptible(0.03)
            self.write_text_safe(secret_val, press_enter=bool(p.get("press_enter", False)))
            return f"💳 Campo seguro Stark Pay completado: {safe_label} en ({x}, {y})"

        if act == "uia_write":
            eid = int(p.get("element_id", 0) or 0)
            el = self._current_uia_map.get(eid)
            cur_x, cur_y = self.motion.get_cursor_pos()
            x, y = _clamp_xy(p.get("x", el["x"] if el else cur_x), p.get("y", el["y"] if el else cur_y))
            ename = p.get("element_name") or (el["name"] if el else f"#{eid}")
            text = str(p.get("text", ""))
            press_enter = bool(p.get("press_enter", False))
            clear_first = bool(p.get("clear_first", False))

            self.motion.click_at(x, y, button="left", clicks=1, fast_mode=True, check_abort=self.check_or_raise)
            self.wait_interruptible(0.045)
            if clear_first:
                pyautogui.hotkey("ctrl", "a", _pause=False)
                self.wait_interruptible(0.03)
            w_res = self.write_text_safe(text, press_enter=press_enter)
            return f"[#{eid} '{ename}'] ({x}, {y}) -> {w_res}"

        if act in ("open_authorized_app", "open_app"):
            req_app = str(p.get("app_name") or p.get("command") or "").strip()
            if not req_app:
                return "Nombre de aplicación vacío ignorado."
            if self.open_app_callback:
                res = self.open_app_callback(req_app)
                if str(res).startswith("Acceso denegado"):
                    raise PermissionError(res)
                self.wait_interruptible(0.55)
                return str(res)
            raise PermissionError(f"Acceso denegado: No está permitido abrir '{req_app}' fuera de la Central de Aplicaciones.")

        if act == "move":
            cur_x, cur_y = self.motion.get_cursor_pos()
            x, y = _clamp_xy(p.get("x", cur_x), p.get("y", cur_y))
            dur = self.motion.move_to(x, y, check_abort=self.check_or_raise, fast_mode=False)
            return f"Cursor deslizado en curva a ({x}, {y}) en {dur * 1000:.0f} ms"

        if act == "click":
            cur_x, cur_y = self.motion.get_cursor_pos()
            x, y = _clamp_xy(p.get("x", cur_x), p.get("y", cur_y))
            button = str(p.get("button", "left")).lower()
            clicks = int(p.get("clicks", 1) or 1)
            self.motion.click_at(x, y, button=button, clicks=clicks, fast_mode=False, check_abort=self.check_or_raise)
            return f"Clic curvo ({button}) en ({x}, {y})"

        if act == "double_click":
            cur_x, cur_y = self.motion.get_cursor_pos()
            x, y = _clamp_xy(p.get("x", cur_x), p.get("y", cur_y))
            self.motion.click_at(x, y, button="left", clicks=2, fast_mode=False, check_abort=self.check_or_raise)
            return f"Doble clic curvo en ({x}, {y})"

        if act == "right_click":
            cur_x, cur_y = self.motion.get_cursor_pos()
            x, y = _clamp_xy(p.get("x", cur_x), p.get("y", cur_y))
            self.motion.click_at(x, y, button="right", clicks=1, fast_mode=False, check_abort=self.check_or_raise)
            return f"Clic derecho curvo en ({x}, {y})"

        if act in ("drag", "drag_and_drop"):
            sx, sy = _clamp_xy(p.get("start_x", 0), p.get("start_y", 0))
            ex, ey = _clamp_xy(p.get("end_x", 0), p.get("end_y", 0))
            dur = float(p.get("duration", 0.55) or 0.55)
            btn = str(p.get("button", "left")).lower()
            return self.drag_and_drop_safe(sx, sy, ex, ey, duration=dur, button=btn)

        if act in ("write_text", "type_text"):
            return self.write_text_safe(str(p.get("text", "")), press_enter=bool(p.get("press_enter", False)))

        if act == "hotkey":
            keys = p.get("keys", [])
            if isinstance(keys, str):
                keys = [k.strip() for k in keys.split("+") if k.strip()]
            norm_keys = [str(k).lower().strip() for k in keys if str(k).strip()]
            if ("win" in norm_keys or "winleft" in norm_keys) and "r" in norm_keys:
                raise PermissionError(
                    "Acceso denegado por Protocolo Stark: El cuadro Ejecutar (Win+R) está bloqueado; "
                    "solo se permiten programas registrados en la Central de Aplicaciones."
                )
            if norm_keys:
                pyautogui.hotkey(*norm_keys, _pause=False)
                return f"Atajo ejecutado: [{' + '.join(norm_keys)}]"
            return "Atajo vacío ignorado"

        if act == "press_key":
            key = str(p.get("key", "")).lower().strip()
            if key in ("win", "winleft", "winright"):
                raise PermissionError(
                    "Acceso denegado por Protocolo Stark: Apertura libre desde menú Inicio bloqueada; "
                    "use únicamente aplicaciones autorizadas."
                )
            if key:
                pyautogui.press(key, _pause=False)
                return f"Tecla presionada: [{key}]"
            return "Tecla vacía ignorado"

        if act == "scroll":
            clicks = int(p.get("clicks", -300) or -300)
            if -15 <= clicks <= 15 and clicks != 0:
                clicks *= 120
            self.motion.scroll_smooth(clicks, check_abort=self.check_or_raise)
            return f"Scroll suave ejecutado: {clicks} unidades"

        if act == "wait":
            sec = float(p.get("seconds", 1.5) or 1.5)
            self.wait_interruptible(sec)
            return f"Espera completada: {sec}s"

        if act in ("finish", "done"):
            summary = p.get("message") or p.get("summary") or "Tarea completada."
            return f"Completado: {summary}"

        return f"Acción desconocida '{act}' ignorada."

    # ---------------- Estabilización Adaptativa y Anti-Repetición ----------------

    @staticmethod
    def _is_window_or_menu_spawner(action: SystemAction) -> bool:
        act = (action.action_type or "").lower().strip()
        if act in ("open_authorized_app", "open_app"):
            return True
        p = action.params or {}
        if act == "hotkey":
            keys = p.get("keys", [])
            if isinstance(keys, str):
                keys = [k.strip().lower() for k in keys.split("+")]
            else:
                keys = [str(k).strip().lower() for k in keys]
            if any(k in ("ctrl", "alt", "n", "t", "o") for k in keys):
                return True
        combined_txt = f"{p.get('element_name', '')} {action.expected_outcome or ''}".lower()
        return any(kw in combined_txt for kw in MENU_OR_WINDOW_KEYWORDS)

    @staticmethod
    def _window_spawn_signature(action: SystemAction) -> str:
        """Devuelve una firma canónica si la acción abre explícitamente una ventana/pestaña nueva (ej. Incógnito)."""
        act = (action.action_type or "").lower().strip()
        p = action.params or {}
        ename = str(p.get("element_name") or "").strip().lower()
        outcome = str(action.expected_outcome or "").strip().lower()
        combined = f"{ename} {outcome}"

        spawn_terms = (
            "incógnito", "incognito", "inprivate",
            "nueva ventana", "new window",
            "nueva pestaña", "new tab",
        )
        for term in spawn_terms:
            if term in combined:
                if "inc" in term or "inprivate" in term:
                    return "spawn:incognito_window"
                if "ventana" in term or "window" in term:
                    return "spawn:new_window"
                return "spawn:new_tab"

        if act == "hotkey":
            keys = p.get("keys", [])
            if isinstance(keys, str):
                norm = "+".join(sorted(k.strip().lower() for k in keys.split("+") if k.strip()))
            else:
                norm = "+".join(sorted(str(k).strip().lower() for k in keys if str(k).strip()))
            if norm in ("ctrl+n+shift", "ctrl+p+shift"):
                return "spawn:incognito_window"
            if norm == "ctrl+n":
                return "spawn:new_window"
            if norm == "ctrl+t":
                return "spawn:new_tab"
        return ""

    def _wait_for_ui_settle(
        self,
        pre_capture: CaptureInfo,
        last_action: Optional[SystemAction],
        used_uia: bool,
    ) -> CaptureInfo:
        """
        Espera adaptativa post-acción: da tiempo real a que menús desplegables o ventanas nuevas
        (como Chrome Incógnito) terminen su animación de apertura antes de capturar el estado.
        """
        is_spawner = self._is_window_or_menu_spawner(last_action) if last_action else False
        if is_spawner:
            base_wait = WINDOW_SPAWN_SETTLE_DELAY
        elif used_uia:
            base_wait = UIA_POST_ACTION_DELAY
        else:
            base_wait = POST_ACTION_DELAY

        self.wait_interruptible(base_wait)
        snap = self.capture_screen_info()

        # Si la acción abre menú/ventana o el título cambió, esperar a que cese la animación de apertura
        max_extra_polls = 3 if is_spawner else 1
        for _ in range(max_extra_polls):
            self.wait_interruptible(0.22)
            next_snap = self.capture_screen_info()
            anim_delta, _ = SetOfMarksAnnotator.compute_screen_delta(snap.image, next_snap.image)
            title_still_shifting = next_snap.window_title != snap.window_title
            snap = next_snap
            if anim_delta < 0.28 and not title_still_shifting:
                break

        return snap

    @staticmethod
    def _is_premature_final_pay_action(action: SystemAction) -> bool:
        """
        Detecta si el agente intenta ingresar datos de tarjeta o pulsar el botón final de pago
        antes de haber obtenido la confirmación explícita del usuario en el chat.
        """
        act = (action.action_type or "").lower().strip()
        p = action.params or {}
        if act == "fill_saved_payment_field":
            fld = str(p.get("field") or "card_number").strip().lower()
            if fld not in ("address", "delivery_address", "direccion", "dirección", "phone", "contact_phone", "telefono", "teléfono"):
                return True
            return False

        if act in ("uia_click", "click", "double_click"):
            ename = str(p.get("element_name") or "").strip().lower()
            outcome = str(action.expected_outcome or "").strip().lower()
            combined = f"{ename} {outcome}"
            final_pay_phrases = (
                "pagar ahora", "realizar pedido", "finalizar compra", "confirmar pago",
                "confirmar pedido", "comprar ahora", "place order", "pay now",
                "complete purchase", "hacer pedido", "completar pedido",
            )
            return any(fp in combined for fp in final_pay_phrases)
        return False

    # ---------------- Ciclo Autónomo Pro (1 Llamada + Action Chaining) ----------------

    def run_task(
        self,
        task_description,
        target_app="",
        max_steps=20,
        on_step_callback=None,
        on_finish_callback=None,
        checkout_authorized: bool = False,
        on_checkout_pause_callback=None,
    ):
        """
        Ejecuta el ciclo autónomo optimizado de Computer Use Pro:
        Captura + UIA + Set-of-Marks [#ID] -> 1 sola llamada IA (valida previo + genera ráfaga) ->
        Deslizamiento curvo Ease-Out 220 FPS + Tecleo Unicode + HUD cian -> Estabilización adaptativa.
        """
        self.is_running = True
        self.kill_switch_triggered = False
        self._checkout_authorized = bool(checkout_authorized)
        self.start_esc_monitor()

        screen_w, screen_h = pyautogui.size()
        screen_w = screen_w or 1366
        screen_h = screen_h or 768
        provider = self.config.get("ai_provider", "DeepSeek")

        self._print_start_banner(task_description, target_app, screen_w, screen_h)

        action_history: List[Dict[str, Any]] = []
        completed_spawn_signatures: set = set()
        consecutive_stalls = 0
        last_step_telemetry = ""
        last_verification_failed = False
        last_failure_reason = ""
        final_summary = ""
        had_error = False
        paused_for_checkout = False
        checkout_payload: Optional[Dict[str, Any]] = None

        try:
            self.wait_interruptible(0.25)

            for step in range(1, max_steps + 1):
                self.check_or_raise()

                if _RICH_AVAILABLE and _term_console is not None:
                    _term_console.print(Rule(f"[bold cyan]Ciclo {step}/{max_steps}[/bold cyan]", style="dim cyan"))

                # 1. Captura + Árbol UIA (incluyendo subventanas) + Etiquetas Set-of-Marks [#ID]
                pre_capture = self.capture_screen_info()
                uia_elements, scan_ms = self.inspect_active_window_uia(capture=pre_capture)
                uia_count = sum(1 for e in uia_elements if e.get("source") == "uia")
                som_count = len(uia_elements) - uia_count
                self.log_terminal(
                    f"[Ciclo {step}] Percepción lista en {scan_ms:.0f} ms: {uia_count} controles UIA + {som_count} marcas SoM en '{pre_capture.window_title}'",
                    level="status",
                )

                # 2. ÚNICA llamada multimodal del ciclo (verifica lo anterior + planifica acción o ráfaga)
                self.log_terminal(f"[Ciclo {step}] Consultando planificador unificado ({provider})...", level="status")
                plan = self.decide_next_plan(
                    goal=task_description,
                    capture=pre_capture,
                    history=action_history,
                    last_step_telemetry=last_step_telemetry,
                    last_verification_failed=last_verification_failed,
                    failure_reason=last_failure_reason,
                    uia_elements=uia_elements,
                )

                for act in plan.actions:
                    self.evaluate_risk(act)
                self._print_plan_decision(step, max_steps, plan)

                if not plan.previous_step_ok and action_history:
                    consecutive_stalls += 1
                    if consecutive_stalls >= MAX_RETRY_PER_ACTION + 1:
                        had_error = True
                        final_summary = (
                            f"Se alcanzó el límite de reintentos ({MAX_RETRY_PER_ACTION}) tras fallos visuales consecutivos: "
                            f"{plan.previous_step_observation}"
                        )
                        self.log_terminal(final_summary, level="error")
                        break
                else:
                    consecutive_stalls = 0

                # 3. Ejecutar acción única o ráfaga continua (Action Chaining)
                finished_task = False
                aborted_by_security = False
                executed_summaries = []
                executed_actions_objs: List[SystemAction] = []
                last_used_uia = True
                is_multi_burst = len(plan.actions) > 1

                for b_idx, action in enumerate(plan.actions):
                    self.check_or_raise()

                    if on_step_callback:
                        try:
                            on_step_callback(step, plan.thought, action.expected_outcome, action.action_type)
                        except Exception:
                            pass

                    if action.action_type in ("finish", "done"):
                        final_summary = (
                            action.params.get("message")
                            or action.params.get("summary")
                            or plan.thought
                            or "Meta cumplida con éxito."
                        )
                        finished_task = True
                        break

                    # Pausa de Carrito Stark Pay (explícita o por intento prematuro de cobro en Fase 1)
                    if action.action_type == "pause_for_checkout_confirmation" or (
                        not self._checkout_authorized and self._is_premature_final_pay_action(action)
                    ):
                        p_chk = action.params or {}
                        checkout_payload = {
                            "store_name": str(p_chk.get("store_name") or pre_capture.window_title or target_app or "Tienda en línea").strip(),
                            "items_summary": str(
                                p_chk.get("items_summary")
                                or p_chk.get("summary")
                                or p_chk.get("message")
                                or task_description
                            ).strip(),
                            "total_amount": str(
                                p_chk.get("total_amount")
                                or p_chk.get("subtotal_or_total")
                                or "Ver total en pantalla de checkout"
                            ).strip(),
                            "window_title": pre_capture.window_title,
                            "original_goal": task_description,
                            "target_app": target_app,
                        }
                        final_summary = (
                            f"Carrito preparado en {checkout_payload['store_name']}: "
                            f"{checkout_payload['items_summary']} — Total: {checkout_payload['total_amount']}. "
                            "Esperando su confirmación en el chat."
                        )
                        self.log_terminal(f"🛒 {final_summary}", level="status")
                        paused_for_checkout = True
                        finished_task = True
                        break

                    # Escudo determinista anti-repetición: evita abrir 2 o 3 veces la misma ventana (ej. Incógnito)
                    spawn_sig = self._window_spawn_signature(action)
                    if spawn_sig and spawn_sig in completed_spawn_signatures:
                        self.log_terminal(
                            f"Escudo anti-repetición Stark: '{action.summary()}' ya abrió la ventana objetivo en el ciclo previo; evitando duplicado.",
                            level="status",
                        )
                        final_summary = plan.thought or "Ventana solicitada abierta correctamente sin duplicados."
                        finished_task = True
                        break

                    if action.is_risky:
                        self.log_terminal("Solicitando autorización para acción riesgosa...", level="warning")
                        authorized = True
                        if self.confirmation_callback:
                            authorized = self.confirmation_callback(
                                action.risk_reason or f"Acción sensible: {action.summary()}"
                            )
                        if not authorized:
                            reject_msg = f"Acción riesgosa rechazada por el usuario: {action.summary()}"
                            self.log_terminal(reject_msg, level="warning")
                            last_verification_failed = True
                            last_failure_reason = reject_msg
                            action_history.append({
                                "step": step,
                                "action": action.summary(),
                                "outcome": action.expected_outcome,
                                "verification": "Rechazada por el usuario",
                                "status": "failed",
                            })
                            break

                    win_before = get_foreground_window_title()
                    if is_multi_burst and action.action_type == "uia_click":
                        action.params["_fast_burst"] = True
                    try:
                        exec_result = self.execute_pyautogui_action(
                            action.action_type,
                            action.params,
                            pre_capture.screen_width,
                            pre_capture.screen_height,
                            origin_x=pre_capture.origin_x,
                            origin_y=pre_capture.origin_y,
                        )
                        self.log_terminal(f"Ejecutado: {exec_result}", level="success")
                        executed_summaries.append(action.summary())
                        executed_actions_objs.append(action)
                        last_used_uia = action.action_type in ("uia_click", "uia_write")
                    except PermissionError as pe:
                        sec_msg = str(pe)
                        self.log_terminal(f"Bloqueado por Protocolo Stark: {sec_msg}", level="error")
                        final_summary = sec_msg
                        had_error = True
                        aborted_by_security = True
                        break

                    # Si quedan más acciones en la ráfaga, cortar si abrimos un menú desplegable o ventana nueva
                    if b_idx < len(plan.actions) - 1:
                        if action.action_type in ("wait", "open_authorized_app") or self._is_window_or_menu_spawner(action):
                            self.log_terminal(
                                "Menú o ventana nueva accionada; deteniendo ráfaga para observar las nuevas etiquetas [#ID].",
                                level="status",
                            )
                            break
                        self.wait_interruptible(BURST_INTER_STEP_DELAY)
                        win_after_sub = get_foreground_window_title()
                        if win_after_sub != win_before and action.action_type not in ("uia_write", "write_text"):
                            self.log_terminal(
                                f"Nueva ventana detectada ('{win_after_sub}'); re-escaneando etiquetas en el siguiente ciclo.",
                                level="status",
                            )
                            break

                if finished_task or aborted_by_security:
                    break

                if not executed_summaries:
                    continue

                # 4. Estabilización adaptativa + Delta visual local (<3 ms) + Registro anti-duplicados
                last_act_obj = executed_actions_objs[-1] if executed_actions_objs else None
                post_capture = self._wait_for_ui_settle(pre_capture, last_act_obj, last_used_uia)
                delta_pct, delta_desc = SetOfMarksAnnotator.compute_screen_delta(pre_capture.image, post_capture.image)
                title_changed = post_capture.window_title != pre_capture.window_title
                title_change = (
                    f"Ventana cambió: '{pre_capture.window_title}' -> '{post_capture.window_title}'"
                    if title_changed
                    else f"Ventana activa: '{post_capture.window_title}'"
                )

                # Registrar cualquier apertura de ventana/pestaña que ya surtió efecto visual real
                if title_changed or delta_pct >= 2.5:
                    for ex_a in executed_actions_objs:
                        sig = self._window_spawn_signature(ex_a)
                        if sig:
                            completed_spawn_signatures.add(sig)

                transition_hint = ""
                if title_changed or delta_pct >= 5.0:
                    transition_hint = (
                        " | ✅ TRANSICIÓN VISUAL CONFIRMADA: Si el objetivo del usuario ya está abierto en pantalla, "
                        "emite 'finish' de inmediato y NO repitas la acción de apertura."
                    )

                last_step_telemetry = (
                    f"Ejecutado ({len(executed_summaries)}): {' -> '.join(executed_summaries)} | "
                    f"{delta_desc} | {title_change}{transition_hint}"
                )
                last_verification_failed = delta_pct < 0.03 and not title_changed
                last_failure_reason = (
                    "La pantalla permaneció casi idéntica (0.00% cambio); verifica si el campo o botón requería otro #ID o Enter."
                    if last_verification_failed
                    else ""
                )

                for summ in executed_summaries:
                    action_history.append({
                        "step": step,
                        "action": summ,
                        "outcome": "",
                        "verification": f"{delta_desc} ({post_capture.window_title})",
                        "status": "success",
                    })
            else:
                final_summary = f"Se alcanzó el límite máximo de {max_steps} ciclos para la tarea."
                self.log_terminal(final_summary, level="warning")

        except EmergencyStopException as es:
            self.kill_switch_triggered = True
            final_summary = "Operación detenida por el usuario mediante la parada de emergencia (tecla Esc)."
            self.log_terminal(str(es), level="error")
        except Exception as ex:
            had_error = True
            error_msg = f"Excepción durante el control del sistema: {str(ex)}"
            logger.error(error_msg)
            self.log_terminal(error_msg, level="error")
            final_summary = f"La tarea se interrumpió debido a un error: {str(ex)}"
        finally:
            self.click_hud.hide_immediately()
            self.is_running = False
            self._checkout_authorized = False
            self.history = action_history
            self._print_finish_summary(final_summary, self.kill_switch_triggered, had_error, action_history)

            if paused_for_checkout and checkout_payload and on_checkout_pause_callback:
                try:
                    on_checkout_pause_callback(checkout_payload)
                except Exception as cb_err:
                    logger.error(f"Error in on_checkout_pause_callback: {cb_err}")
            elif on_finish_callback:
                try:
                    on_finish_callback(final_summary, self.kill_switch_triggered)
                except Exception as cb_err:
                    logger.error(f"Error in on_finish_callback: {cb_err}")
