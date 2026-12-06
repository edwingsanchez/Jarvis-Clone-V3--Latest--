"""
Motor Físico y Visual de Bajo Nivel Stark — Computer Use Pro
============================================================
1. HumanMotionEngine:
   - Trayectorias orgánicas combinando curvas de Bézier cúbicas + micro-deriva WindMouse.
   - Duración dinámica por Ley de Fitts + perfil de velocidad Minimum-Jerk (10t³ - 15t⁴ + 6t⁵).
   - Inyección directa Win32 a ~200 FPS (SetCursorPos / SendInput) libre de pausas de PyAutoGUI.
2. NativeUnicodeTyper:
   - Tecleo Unicode real vía Win32 SendInput (KEYEVENTF_UNICODE) con tildes/ñ y cadencia humana
     ultrarrápida sin tocar el portapapeles en textos cortos/medianos, y respaldo con restauración
     automática del portapapeles para textos largos.
3. StarkClickOverlayHUD:
   - Destello/anillo cian transparente click-through de ~155 ms en cada clic sin interferir en capturas.
4. SetOfMarksAnnotator:
   - Detector geométrico rápido (NumPy + SciPy) de botones/campos adicionales + renderizado de
     etiquetas numeradas [#ID] de alto contraste y cálculo instantáneo de cambio visual en pantalla.
"""

import os
import math
import time
import queue
import random
import ctypes
import logging
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pyperclip
from PIL import Image, ImageDraw, ImageFont

try:
    from scipy import ndimage as _ndimage
    _SCIPY_AVAILABLE = True
except ImportError:
    _ndimage = None
    _SCIPY_AVAILABLE = False

logger = logging.getLogger("stark_input_engine")


# ==============================================================================
# ESTRUCTURAS NATIVAS WIN32 (SendInput / Cursor / Click-Through Styles)
# ==============================================================================
if os.name == "nt":
    from ctypes import wintypes

    ULONG_PTR = wintypes.WPARAM

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", MOUSEINPUT),
            ("ki", KEYBDINPUT),
            ("hi", HARDWAREINPUT),
        ]

    class INPUT(ctypes.Structure):
        _fields_ = [
            ("type", wintypes.DWORD),
            ("union", _INPUT_UNION),
        ]

    INPUT_MOUSE = 0
    INPUT_KEYBOARD = 1

    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_RIGHTDOWN = 0x0008
    MOUSEEVENTF_RIGHTUP = 0x0010
    MOUSEEVENTF_MIDDLEDOWN = 0x0020
    MOUSEEVENTF_MIDDLEUP = 0x0040
    MOUSEEVENTF_WHEEL = 0x0800

    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004
    VK_RETURN = 0x0D
    VK_TAB = 0x09

    _user32 = ctypes.windll.user32
    _user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    _user32.SendInput.restype = wintypes.UINT
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL
    _user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    _user32.SetCursorPos.restype = wintypes.BOOL


# ==============================================================================
# 1. DESTELLO / ANILLO HUD STARK EN CADA CLIC (CLICK-THROUGH 155 ms)
# ==============================================================================
class StarkClickOverlayHUD:
    """
    Dibuja un pulso anular cian transparente y click-through (no intercepta mouse ni foco)
    durante ~155 ms en las coordenadas donde J.A.R.V.I.S. hace clic.
    Se oculta instantáneamente antes de cualquier captura de pantalla.
    """

    def __init__(self, enabled: bool = True):
        self.enabled = enabled and (os.name == "nt")
        self._q: "queue.Queue[Optional[Tuple[str, int, int, str]]]" = queue.Queue()
        self._hidden_event = threading.Event()
        self._hidden_event.set()
        self._thread: Optional[threading.Thread] = None
        if self.enabled:
            self._thread = threading.Thread(target=self._overlay_worker, daemon=True, name="stark_hud_ripple")
            self._thread.start()

    def pulse(self, x: int, y: int, color: str = "#00e5ff"):
        if not self.enabled:
            return
        try:
            self._q.put_nowait(("pulse", int(x), int(y), color))
        except Exception:
            pass

    def hide_immediately(self):
        """Garantiza que ningún anillo HUD sea visible antes de tomar una captura de pantalla."""
        if not self.enabled:
            return
        try:
            self._q.put_nowait(("hide", 0, 0, ""))
            self._hidden_event.wait(timeout=0.05)
        except Exception:
            pass

    def _overlay_worker(self):
        """
        Ventana nativa Win32 GDI pura (sin crear instancias secundarias de Tkinter)
        con WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        desde su creación atómica: 100% click-through, jamás roba foco ni intercepta clics.
        """
        try:
            u32 = ctypes.windll.user32
            gdi32 = ctypes.windll.gdi32
            k32 = ctypes.windll.kernel32

            WNDPROCTYPE = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
            u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u32.DefWindowProcW.restype = ctypes.c_ssize_t

            def _wnd_proc(hwnd, msg, wparam, lparam):
                return u32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._wnd_proc_ref = WNDPROCTYPE(_wnd_proc)

            class WNDCLASSW(ctypes.Structure):
                _fields_ = [
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROCTYPE),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HANDLE),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HANDLE),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                ]

            hinst = k32.GetModuleHandleW(None)
            cls_name = f"StarkHudRipple_{os.getpid()}_{id(self)}"
            bg_colorref = 0x00030201  # RGB(1, 2, 3) clave transparente
            bg_brush = gdi32.CreateSolidBrush(bg_colorref)

            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wnd_proc_ref
            wc.hInstance = hinst
            wc.hbrBackground = bg_brush
            wc.lpszClassName = cls_name
            u32.RegisterClassW(ctypes.byref(wc))

            WS_POPUP = 0x80000000
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            WS_EX_TOPMOST = 0x00000008
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_NOACTIVATE = 0x08000000
            LWA_COLORKEY = 0x00000001
            LWA_ALPHA = 0x00000002
            SW_HIDE = 0
            SW_SHOWNOACTIVATE = 4
            HWND_TOPMOST = wintypes.HWND(-1)
            SWP_NOACTIVATE = 0x0010
            NULL_BRUSH = 5

            size = 64
            half = size // 2
            hwnd = u32.CreateWindowExW(
                WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
                cls_name,
                "",
                WS_POPUP,
                0, 0, size, size,
                None, None, hinst, None,
            )
            if not hwnd:
                self._hidden_event.set()
                return

            u32.SetLayeredWindowAttributes(hwnd, bg_colorref, 225, LWA_COLORKEY | LWA_ALPHA)
            null_brush = gdi32.GetStockObject(NULL_BRUSH)

            def _hex_to_colorref(hx: str) -> int:
                s = (hx or "#00e5ff").lstrip("#")
                if len(s) == 6:
                    r, g, b = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
                    return (b << 16) | (g << 8) | r
                return 0x00FFE500

            anim_start = 0.0
            anim_cref = 0x00FFE500
            active_pulse = False
            duration = 0.155
            msg = wintypes.MSG()

            while True:
                while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    u32.TranslateMessage(ctypes.byref(msg))
                    u32.DispatchMessageW(ctypes.byref(msg))

                try:
                    while True:
                        cmd, px, py, col = self._q.get_nowait()
                        if cmd == "hide":
                            active_pulse = False
                            u32.ShowWindow(hwnd, SW_HIDE)
                            self._hidden_event.set()
                        elif cmd == "pulse":
                            self._hidden_event.clear()
                            anim_start = time.perf_counter()
                            anim_cref = _hex_to_colorref(col)
                            active_pulse = True
                            u32.SetWindowPos(hwnd, HWND_TOPMOST, int(px - half), int(py - half), size, size, SWP_NOACTIVATE)
                            u32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                except queue.Empty:
                    pass

                if active_pulse:
                    elapsed = time.perf_counter() - anim_start
                    if elapsed >= duration:
                        active_pulse = False
                        u32.ShowWindow(hwnd, SW_HIDE)
                        self._hidden_event.set()
                    else:
                        prog = elapsed / duration
                        r_out = int(6 + prog * 22)
                        w_pen = max(1, int(round(3.0 * (1.0 - prog * 0.6))))
                        hdc = u32.GetDC(hwnd)
                        if hdc:
                            rc = wintypes.RECT(0, 0, size, size)
                            u32.FillRect(hdc, ctypes.byref(rc), bg_brush)
                            pen = gdi32.CreatePen(0, w_pen, anim_cref)
                            old_pen = gdi32.SelectObject(hdc, pen)
                            old_br = gdi32.SelectObject(hdc, null_brush)
                            gdi32.Ellipse(hdc, half - r_out, half - r_out, half + r_out, half + r_out)
                            gdi32.SelectObject(hdc, old_br)
                            gdi32.SelectObject(hdc, old_pen)
                            gdi32.DeleteObject(pen)
                            u32.ReleaseDC(hwnd, hdc)
                    time.sleep(0.012)
                else:
                    time.sleep(0.020)
        except Exception as ex:
            logger.debug(f"Overlay HUD disabled cleanly: {ex}")
            self._hidden_event.set()


# ==============================================================================
# 2. MOTOR DE MOVIMIENTO HUMANO 220 FPS (CURVAS PRONUNCIADAS + EASE-OUT BALÍSTICO)
# ==============================================================================
class HumanMotionEngine:
    """
    Genera y ejecuta movimientos de cursor orgánicos y expresivos:
    - Duración adaptativa mediante Ley de Fitts calibrada.
    - Curvas pronunciadas (arcos amplios en C y curvas dinámicas en S con inflexión suave)
      que respetan los bordes del monitor y convergen con precisión exacta en el punto B.
    - Perfil cinemático Balístico Ease-Out (s(t) = 1 - (1 - t)^4): desplazamiento rápido al
      salir del punto A y desaceleración suave, progresiva y lenta al aproximarse al punto B.
    - Actualización nativa Win32 cada ~4.5 ms (~220 Hz) sin pausas de PyAutoGUI.
    """

    SAMPLE_DT = 0.0045  # ~220 FPS

    def __init__(self, click_hud: Optional[StarkClickOverlayHUD] = None):
        self.click_hud = click_hud

    @staticmethod
    def get_cursor_pos() -> Tuple[int, int]:
        if os.name == "nt":
            pt = wintypes.POINT()
            if _user32.GetCursorPos(ctypes.byref(pt)):
                return int(pt.x), int(pt.y)
        import pyautogui
        p = pyautogui.position()
        return int(p[0]), int(p[1])

    @staticmethod
    def set_cursor_pos(x: int, y: int):
        if os.name == "nt":
            _user32.SetCursorPos(int(x), int(y))
        else:
            import pyautogui
            pyautogui.moveTo(int(x), int(y), _pause=False)

    @staticmethod
    def _get_virtual_screen_bounds() -> Tuple[int, int, int, int]:
        if os.name == "nt":
            try:
                vx = int(_user32.GetSystemMetrics(76))
                vy = int(_user32.GetSystemMetrics(77))
                vw = int(_user32.GetSystemMetrics(78))
                vh = int(_user32.GetSystemMetrics(79))
                if vw > 0 and vh > 0:
                    return vx, vy, vx + vw - 1, vy + vh - 1
            except Exception:
                pass
        return 0, 0, 1919, 1079

    @staticmethod
    def compute_fitts_duration(dist_px: float, target_width: float = 34.0, fast_mode: bool = False) -> float:
        """Ley de Fitts calibrada para apreciar el arranque rápido y el frenado suave en el destino."""
        if dist_px <= 3.0:
            return 0.030
        # ID = log2(1 + D / W)
        index_of_difficulty = math.log2(1.0 + dist_px / max(12.0, target_width))
        if fast_mode:
            dur = 0.145 + 0.058 * index_of_difficulty
            return max(0.175, min(0.48, dur))
        dur = 0.205 + 0.078 * index_of_difficulty
        return max(0.24, min(0.64, dur))

    @staticmethod
    def ballistic_ease_out(t: float) -> float:
        """
        Perfil asimétrico rápido-al-inicio / lento-al-llegar (Ease-Out Cuártico):
        - En el primer 35% del tiempo recorre ~82% de la distancia (impulso inicial veloz).
        - En el 65% restante frena gradualmente hasta posarse con velocidad ~0 en el punto B.
        """
        t = max(0.0, min(1.0, t))
        return 1.0 - ((1.0 - t) ** 4.0)

    @staticmethod
    def minimum_jerk(t: float) -> float:
        """Alias de compatibilidad que delega al perfil cinemático activo."""
        return HumanMotionEngine.ballistic_ease_out(t)

    @classmethod
    def generate_trajectory(
        cls,
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        num_steps: int,
        seed: Optional[int] = None,
    ) -> List[Tuple[int, int]]:
        """
        Construye los puntos (x, y) a lo largo de curvas Bézier pronunciadas (arcos amplios en C
        o curvas fluidas en S con armónico secundario) evaluadas con progreso Balístico Ease-Out,
        saliendo rápido de (x0, y0) y frenando suavemente hasta converger exactamente en (x1, y1).
        """
        dx = float(x1 - x0)
        dy = float(y1 - y0)
        dist = math.hypot(dx, dy)
        if dist < 2.0 or num_steps <= 2:
            return [(int(x1), int(y1))]

        rng = random.Random(seed)
        ux, uy = dx / dist, dy / dist
        # Vector perpendicular unitario para curvar la trayectoria
        px, py = -uy, ux

        # Amplitud real garantizada de la curva en píxeles (20% a 30% de la distancia, hasta 155 px)
        raw_amp = max(min(dist * 0.34, 24.0), dist * rng.uniform(0.20, 0.30))
        arc_amp = min(155.0, raw_amp)

        # Elegir orientación principal respetando los bordes de la pantalla
        sx_min, sy_min, sx_max, sy_max = cls._get_virtual_screen_bounds()
        mid_x = x0 + dx * 0.40
        mid_y = y0 + dy * 0.40
        margin = 24.0
        pos_ok = (sx_min + margin <= mid_x + px * arc_amp <= sx_max - margin) and (
            sy_min + margin <= mid_y + py * arc_amp <= sy_max - margin
        )
        neg_ok = (sx_min + margin <= mid_x - px * arc_amp <= sx_max - margin) and (
            sy_min + margin <= mid_y - py * arc_amp <= sy_max - margin
        )
        if pos_ok and not neg_ok:
            arc_sign = 1.0
        elif neg_ok and not pos_ok:
            arc_sign = -1.0
        else:
            arc_sign = rng.choice((-1.0, 1.0))

        # Alternar entre curva en S pronunciada (dos curvas fluidas de A a B) y arco envolvente amplio
        use_s_curve = (dist >= 110.0) and (rng.random() < 0.65)
        if use_s_curve and not (pos_ok and neg_ok):
            use_s_curve = False

        secondary_ripple = arc_amp * rng.uniform(0.16, 0.26) * rng.choice((-1.0, 1.0))
        s_skew = rng.uniform(0.80, 0.92)
        wind_x = 0.0
        wind_y = 0.0
        wind_scale = min(4.0, dist * 0.005)

        points: List[Tuple[int, int]] = []
        for i in range(1, num_steps + 1):
            tau = i / float(num_steps)
            # Avance longitudinal Ease-Out: rápido al salir de A, lento y sedoso al llegar a B
            s = cls.ballistic_ease_out(tau)
            inv = 1.0 - s

            base_x = x0 + dx * s
            base_y = y0 + dy * s

            if use_s_curve:
                # Curva en S pronunciada sin cancelación: primera curva amplia (+arc_amp) y contra-curva suave
                phase = s ** s_skew
                lat = arc_sign * arc_amp * math.sin(2.0 * math.pi * phase) * (0.78 + 0.35 * (1.0 - phase))
                lat *= math.sin(math.pi * s) ** 0.32
            else:
                # Arco amplio pronunciado + ondulación secundaria orgánica
                lat = (
                    arc_sign * arc_amp * (math.sin(math.pi * (s ** s_skew)) ** 0.88)
                    + secondary_ripple * math.sin(2.0 * math.pi * s) * inv
                )

            damping = (math.sin(math.pi * s) ** 1.35) * inv
            wind_x = wind_x * 0.84 + rng.uniform(-1.0, 1.0) * wind_scale * 0.25
            wind_y = wind_y * 0.84 + rng.uniform(-1.0, 1.0) * wind_scale * 0.25

            fx = int(round(base_x + px * lat + wind_x * damping))
            fy = int(round(base_y + py * lat + wind_y * damping))
            fx = max(sx_min, min(sx_max, fx))
            fy = max(sy_min, min(sy_max, fy))
            points.append((fx, fy))

        points[-1] = (int(x1), int(y1))
        return points

    def move_to(
        self,
        target_x: int,
        target_y: int,
        check_abort: Optional[Callable[[], None]] = None,
        fast_mode: bool = False,
        duration_override: Optional[float] = None,
    ) -> float:
        """Desliza el cursor suavemente a ~220 Hz hasta (target_x, target_y). Devuelve duración real en seg."""
        x0, y0 = self.get_cursor_pos()
        dist = math.hypot(target_x - x0, target_y - y0)
        duration = (
            float(duration_override)
            if duration_override is not None and duration_override > 0
            else self.compute_fitts_duration(dist, fast_mode=fast_mode)
        )
        num_steps = max(4, int(round(duration / self.SAMPLE_DT)))
        pts = self.generate_trajectory(x0, y0, target_x, target_y, num_steps)

        t_start = time.perf_counter()
        for idx, (px, py) in enumerate(pts, 1):
            if check_abort:
                check_abort()
            self.set_cursor_pos(px, py)
            target_t = t_start + (idx / float(num_steps)) * duration
            rem = target_t - time.perf_counter()
            if rem > 0.0005:
                time.sleep(rem)

        self.set_cursor_pos(target_x, target_y)
        return time.perf_counter() - t_start

    @staticmethod
    def _send_mouse_flag(flag: int, mouse_data: int = 0) -> bool:
        if os.name == "nt":
            inp = INPUT(type=INPUT_MOUSE)
            inp.union.mi = MOUSEINPUT(0, 0, int(mouse_data), flag, 0, 0)
            sent = _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            if sent == 0:
                _user32.mouse_event(flag, 0, 0, int(mouse_data), 0)
            return sent > 0
        else:
            import pyautogui
            if flag == 0x0002:
                pyautogui.mouseDown(_pause=False)
            elif flag == 0x0004:
                pyautogui.mouseUp(_pause=False)
            return True

    def click_at(
        self,
        x: int,
        y: int,
        button: str = "left",
        clicks: int = 1,
        fast_mode: bool = False,
        check_abort: Optional[Callable[[], None]] = None,
    ):
        self.move_to(x, y, check_abort=check_abort, fast_mode=fast_mode)
        if check_abort:
            check_abort()

        btn = (button or "left").lower().strip()
        if btn == "right":
            down_f, up_f = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
            hud_col = "#ffb300"
        elif btn == "middle":
            down_f, up_f = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
            hud_col = "#a55eea"
        else:
            down_f, up_f = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
            hud_col = "#00e5ff"

        total_clicks = max(1, int(clicks))
        for i in range(total_clicks):
            if check_abort:
                check_abort()
            self._send_mouse_flag(down_f)
            time.sleep(0.022)
            self._send_mouse_flag(up_f)
            if i < total_clicks - 1:
                time.sleep(0.055)

        if self.click_hud:
            self.click_hud.pulse(x, y, color=hud_col)

    def drag_smooth(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        duration: float = 0.55,
        button: str = "left",
        check_abort: Optional[Callable[[], None]] = None,
    ):
        self.move_to(start_x, start_y, check_abort=check_abort, fast_mode=False)
        if check_abort:
            check_abort()
        btn = (button or "left").lower().strip()
        down_f = MOUSEEVENTF_RIGHTDOWN if btn == "right" else MOUSEEVENTF_LEFTDOWN
        up_f = MOUSEEVENTF_RIGHTUP if btn == "right" else MOUSEEVENTF_LEFTUP

        if self.click_hud:
            self.click_hud.pulse(start_x, start_y, color="#00ffcc")

        self._send_mouse_flag(down_f)
        time.sleep(0.06)
        try:
            self.move_to(
                end_x,
                end_y,
                check_abort=check_abort,
                duration_override=max(0.22, float(duration)),
            )
            time.sleep(0.05)
        finally:
            self._send_mouse_flag(up_f)
            if self.click_hud:
                self.click_hud.pulse(end_x, end_y, color="#2ed573")

    def scroll_smooth(self, total_delta: int, check_abort: Optional[Callable[[], None]] = None):
        """Desplaza la rueda suavemente en micro-pasos en vez de un salto brusco."""
        if os.name != "nt":
            import pyautogui
            pyautogui.scroll(int(total_delta), _pause=False)
            return
        steps = 6
        per_step = int(round(total_delta / float(steps))) or int(total_delta)
        for _ in range(steps):
            if check_abort:
                check_abort()
            self._send_mouse_flag(MOUSEEVENTF_WHEEL, mouse_data=per_step)
            time.sleep(0.016)


# ==============================================================================
# 3. TECLEO UNICODE NATIVO SIN ENSUCIAR EL PORTAPAPELES
# ==============================================================================
class NativeUnicodeTyper:
    """
    Escribe textos cortos/medianos (<= 160 caracteres) inyectando pulsaciones Unicode reales
    vía Win32 SendInput (KEYEVENTF_UNICODE), soportando tildes, ñ, símbolos y emojis sin tocar
    el portapapeles del usuario.
    Para textos extensos (> 160 caracteres), respalda el portapapeles actual, pega en bloque
    y restaura el portapapeles original intacto.
    """

    DIRECT_MAX_CHARS = 160

    @staticmethod
    def _send_ctrl_v():
        VK_CONTROL = 0x11
        VK_V = 0x56
        c_down = INPUT(type=INPUT_KEYBOARD)
        c_down.union.ki = KEYBDINPUT(VK_CONTROL, 0, 0, 0, 0)
        v_down = INPUT(type=INPUT_KEYBOARD)
        v_down.union.ki = KEYBDINPUT(VK_V, 0, 0, 0, 0)
        v_up = INPUT(type=INPUT_KEYBOARD)
        v_up.union.ki = KEYBDINPUT(VK_V, 0, KEYEVENTF_KEYUP, 0, 0)
        c_up = INPUT(type=INPUT_KEYBOARD)
        c_up.union.ki = KEYBDINPUT(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0, 0)
        arr = (INPUT * 4)(c_down, v_down, v_up, c_up)
        _user32.SendInput(4, arr, ctypes.sizeof(INPUT))

    @staticmethod
    def _send_vk(vk_code: int):
        down = INPUT(type=INPUT_KEYBOARD)
        down.union.ki = KEYBDINPUT(vk_code, 0, 0, 0, 0)
        up = INPUT(type=INPUT_KEYBOARD)
        up.union.ki = KEYBDINPUT(vk_code, 0, KEYEVENTF_KEYUP, 0, 0)
        arr = (INPUT * 2)(down, up)
        _user32.SendInput(2, arr, ctypes.sizeof(INPUT))

    @staticmethod
    def _send_unicode_char(ch: str) -> bool:
        # Codificar en UTF-16LE para soportar BMP (tildes, ñ) y pares subrogados (emojis)
        utf16_bytes = ch.encode("utf-16-le")
        code_units = [
            int.from_bytes(utf16_bytes[i : i + 2], "little")
            for i in range(0, len(utf16_bytes), 2)
        ]
        inputs = []
        for u16 in code_units:
            kd = INPUT(type=INPUT_KEYBOARD)
            kd.union.ki = KEYBDINPUT(0, u16, KEYEVENTF_UNICODE, 0, 0)
            ku = INPUT(type=INPUT_KEYBOARD)
            ku.union.ki = KEYBDINPUT(0, u16, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)
            inputs.extend((kd, ku))
        arr = (INPUT * len(inputs))(*inputs)
        sent = _user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
        return sent == len(inputs)

    @classmethod
    def type_text(
        cls,
        text: str,
        press_enter: bool = False,
        check_abort: Optional[Callable[[], None]] = None,
    ) -> str:
        clean = str(text or "").replace("\r\n", "\n")
        if os.name == "nt" and len(clean) <= cls.DIRECT_MAX_CHARS and clean.count("\n") <= 3:
            for ch in clean:
                if check_abort:
                    check_abort()
                if ch == "\n":
                    cls._send_vk(VK_RETURN)
                    time.sleep(0.02)
                elif ch == "\t":
                    cls._send_vk(VK_TAB)
                    time.sleep(0.015)
                else:
                    cls._send_unicode_char(ch)
                    # Cadencia orgánica ultrarrápida (~95-120 WPM)
                    time.sleep(random.uniform(0.006, 0.013))
            if press_enter:
                time.sleep(0.03)
                cls._send_vk(VK_RETURN)
            mode_tag = "Unicode directo"
        else:
            # Bloque largo: preservar y restaurar el portapapeles del usuario
            import pyautogui
            prior_clip = None
            try:
                prior_clip = pyperclip.paste()
            except Exception:
                prior_clip = None

            try:
                formatted = clean.replace("\n", "\r\n")
                pyperclip.copy(formatted)
                time.sleep(0.04)
                if os.name == "nt":
                    cls._send_ctrl_v()
                else:
                    import pyautogui
                    pyautogui.hotkey("ctrl", "v", _pause=False)
                time.sleep(0.09)
                if press_enter:
                    if os.name == "nt":
                        cls._send_vk(VK_RETURN)
                    else:
                        import pyautogui
                        pyautogui.press("enter", _pause=False)
                    time.sleep(0.04)
            finally:
                if prior_clip is not None:
                    try:
                        pyperclip.copy(prior_clip)
                    except Exception:
                        pass
            mode_tag = "Pegado protegido"

        snippet = clean.replace("\n", " ").strip()
        if len(snippet) > 45:
            snippet = snippet[:45] + "..."
        return f"Texto escrito [{mode_tag}] ({len(clean)} chars): '{snippet}'" + (" + [Enter]" if press_enter else "")


# ==============================================================================
# 4. DETECTOR VISUAL SET-OF-MARKS (SoM) + DELTA RÁPIDO DE PANTALLA
# ==============================================================================
class SetOfMarksAnnotator:
    """
    Combina controles exactos UI Automation con detección geométrica rápida de botones/campos
    (NumPy + SciPy) y dibuja etiquetas numeradas [#ID] nítidas sobre una copia de la captura
    para eliminar los fallos de cálculo de coordenadas visuales.
    """

    @staticmethod
    def detect_visual_candidates(
        pil_img: Image.Image,
        existing_elements: List[Dict[str, Any]],
        window_rect: Optional[Tuple[int, int, int, int]] = None,
        max_candidates: int = 30,
        start_id: int = 1,
    ) -> List[Dict[str, Any]]:
        """
        Detecta regiones rectangulares interactivas adicionales (botones custom, iconos, cajas de texto)
        que no estén ya cubiertas por el árbol UI Automation, en ~15-30 ms.
        """
        if not _SCIPY_AVAILABLE or _ndimage is None:
            return []

        w, h = pil_img.size
        if w < 100 or h < 100:
            return []

        x1_roi, y1_roi, x2_roi, y2_roi = window_rect if window_rect else (0, 0, w, h)
        x1_roi = max(0, min(w - 1, int(x1_roi)))
        y1_roi = max(0, min(h - 1, int(y1_roi)))
        x2_roi = max(x1_roi + 1, min(w, int(x2_roi)))
        y2_roi = max(y1_roi + 1, min(h, int(y2_roi)))

        roi_w = x2_roi - x1_roi
        roi_h = y2_roi - y1_roi
        if roi_w < 80 or roi_h < 60:
            return []

        # Reducir a mitad de escala para detección ultrarrápida (<20 ms)
        scale = 0.5
        sw = max(40, int(roi_w * scale))
        sh = max(30, int(roi_h * scale))
        crop_gray = pil_img.crop((x1_roi, y1_roi, x2_roi, y2_roi)).convert("L").resize(
            (sw, sh), Image.Resampling.BILINEAR
        )
        arr = np.asarray(crop_gray, dtype=np.float32)

        # Magnitud de gradiente (bordes de botones, cajas de entrada e iconos)
        gx = np.abs(np.diff(arr, axis=1, prepend=arr[:, :1]))
        gy = np.abs(np.diff(arr, axis=0, prepend=arr[:1, :]))
        edges = (gx + gy) > 26.0

        # Cerrar pequeños huecos horizontales para agrupar texto/icono dentro de su botón
        struct = np.ones((3, 7), dtype=bool)
        closed = _ndimage.binary_closing(edges, structure=struct)
        labeled, num_feats = _ndimage.label(closed)
        if num_feats <= 0:
            return []

        slices = _ndimage.find_objects(labeled)
        existing_centers = [(el["x"], el["y"], el.get("rect")) for el in existing_elements]

        candidates = []
        for sl in slices:
            if sl is None:
                continue
            sy, sx = sl
            bw = int((sx.stop - sx.start) / scale)
            bh = int((sy.stop - sy.start) / scale)
            # Filtrar tamaños típicos de botones, iconos clicables y cajas de entrada
            if bw < 24 or bh < 16 or bw > int(roi_w * 0.75) or bh > 110:
                continue
            aspect = bw / float(max(1, bh))
            if aspect < 0.45 or aspect > 18.0:
                continue

            rx1 = x1_roi + int(sx.start / scale)
            ry1 = y1_roi + int(sy.start / scale)
            rx2 = rx1 + bw
            ry2 = ry1 + bh
            cx = (rx1 + rx2) // 2
            cy = (ry1 + ry2) // 2

            # Descartar si ya cae encima o muy cerca de un control exacto de UI Automation
            overlaps = False
            for ex_x, ex_y, ex_r in existing_centers:
                if abs(cx - ex_x) < 26 and abs(cy - ex_y) < 18:
                    overlaps = True
                    break
                if ex_r:
                    ex1, ey1, ex2, ey2 = ex_r
                    if ex1 - 6 <= cx <= ex2 + 6 and ey1 - 6 <= cy <= ey2 + 6:
                        overlaps = True
                        break
            if overlaps:
                continue

            area_score = bw * bh
            candidates.append((area_score, rx1, ry1, rx2, ry2, cx, cy))

        # Priorizar controles medianos bien definidos y ordenar de arriba-abajo, izq-der
        candidates.sort(key=lambda item: (item[2] // 32, item[1]))
        selected: List[Dict[str, Any]] = []
        next_id = start_id

        for _, rx1, ry1, rx2, ry2, cx, cy in candidates:
            if len(selected) >= max_candidates:
                break
            if any(abs(cx - s["x"]) < 24 and abs(cy - s["y"]) < 18 for s in selected):
                continue
            selected.append({
                "id": next_id,
                "type": "RegiónVisual",
                "control_type": "VisualSoM",
                "name": f"Elemento visual ({rx2 - rx1}x{ry2 - ry1}px)",
                "x": cx,
                "y": cy,
                "rect": (rx1, ry1, rx2, ry2),
                "source": "som",
            })
            next_id += 1

        return selected

    @staticmethod
    def annotate_image(pil_img: Image.Image, elements: List[Dict[str, Any]]) -> Image.Image:
        """
        Dibuja marcos sutiles y etiquetas compactas [#ID] en la esquina superior izquierda
        de cada control detectado sin tapar el texto interno del botón.
        """
        if not elements:
            return pil_img

        annotated = pil_img.convert("RGB").copy()
        draw = ImageDraw.Draw(annotated)
        w, h = annotated.size

        try:
            font = ImageFont.truetype("consola.ttf", 12)
        except Exception:
            font = ImageFont.load_default()

        for el in elements:
            eid = el.get("id")
            rect = el.get("rect")
            is_som = el.get("source") == "som"
            border_col = "#ffb300" if is_som else "#00ffcc"
            tag_bg = "#1f1500" if is_som else "#031626"

            if rect:
                x1, y1, x2, y2 = rect
                x1 = max(0, min(w - 2, int(x1)))
                y1 = max(0, min(h - 2, int(y1)))
                x2 = max(x1 + 2, min(w - 1, int(x2)))
                y2 = max(y1 + 2, min(h - 1, int(y2)))
                draw.rectangle([x1, y1, x2, y2], outline=border_col, width=1)
                tx, ty = x1, max(0, y1 - 15)
            else:
                cx, cy = int(el.get("x", 0)), int(el.get("y", 0))
                tx, ty = max(0, cx - 14), max(0, cy - 16)

            tag = f"{eid}"
            tw = max(14, 7 * len(tag) + 6)
            th = 14
            tx = min(w - tw - 1, tx)
            ty = min(h - th - 1, ty)

            draw.rectangle([tx, ty, tx + tw, ty + th], fill=tag_bg, outline=border_col, width=1)
            draw.text((tx + 3, ty + 1), tag, fill="#ffffff", font=font)

        return annotated

    @staticmethod
    def compute_screen_delta(img_before: Image.Image, img_after: Image.Image) -> Tuple[float, str]:
        """
        Compara en <3 ms dos capturas de pantalla y devuelve (porcentaje_píxeles_cambiados, resumen).
        Permite detectar instantáneamente si un clic o tecla surtió efecto visual sin gastar otra llamada LLM.
        """
        try:
            a = np.asarray(img_before.convert("L").resize((160, 90), Image.Resampling.BILINEAR), dtype=np.int16)
            b = np.asarray(img_after.convert("L").resize((160, 90), Image.Resampling.BILINEAR), dtype=np.int16)
            diff = np.abs(a - b)
            changed_pct = float(np.mean(diff > 14) * 100.0)
            if changed_pct >= 12.0:
                desc = f"Cambio visual amplio detectado ({changed_pct:.1f}% de la pantalla actualizado)"
            elif changed_pct >= 0.45:
                desc = f"Cambio visual localizado detectado ({changed_pct:.2f}% de píxeles modificados)"
            else:
                desc = f"Cambio visual mínimo ({changed_pct:.2f}%)"
            return changed_pct, desc
        except Exception:
            return 1.0, "Delta visual evaluado"
