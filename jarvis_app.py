import os
import sys
import re
import math
import json
import webbrowser
import threading
import logging
import requests
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox
import customtkinter as ctk
from PIL import Image

# Import local modules
from config_manager import load_config, save_config
from gemini_client import JarvisAI
from deepseek_client import JarvisDeepSeekAI
from computer_controller import ComputerAgent
from memory_scheduler import UserMemoryStore, ScheduleManager, ConversationHistoryStore, ProtocolManager
from cad_generator import CADGeneratorEngine
from armor_controller import RealtimeHardwareController
from payment_vault import StarkPaymentVault, PurchaseSpecificityAnalyzer

try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    from rich.console import Console as _RichConsole
    from rich.panel import Panel as _RichPanel
    from rich.logging import RichHandler as _RichHandler
    from rich.markup import escape as _rich_escape
    from rich import box as _rich_box
    _JARVIS_CONSOLE = _RichConsole(highlight=False)
    logging.basicConfig(
        level=logging.INFO,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[_RichHandler(console=_JARVIS_CONSOLE, rich_tracebacks=True, show_path=False)]
    )
except ImportError:
    _JARVIS_CONSOLE = None
    _rich_escape = lambda s: str(s)
    logging.basicConfig(level=logging.INFO)

logger = logging.getLogger("jarvis_app")

# Set customtkinter appearance
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")  # Default theme, we will customize colors


class MarkdownBubbleText(tk.Text):
    """
    Lightweight rich-text Markdown renderer for J.A.R.V.I.S. chat bubbles.
    Renders **bold**, *italic*, ***bold-italic***, `inline code`, ```code blocks```,
    headings (# / ## / ###), bullet/numbered lists, blockquotes, and [links](url)
    without displaying raw Markdown asterisks or backticks.
    """

    _CODE_SPAN_RE = re.compile(r"(`[^`\n]+`)")
    _LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")
    _BOLD_ITALIC_RE = re.compile(r"(\*\*\*(.+?)\*\*\*|___(.+?)___)")
    _BOLD_RE = re.compile(r"(\*\*(.+?)\*\*|__(.+?)__)")
    _ITALIC_RE = re.compile(r"((?<!\*)\*([^*\n]+?)\*(?!\*)|(?<!\w)_([^_\n]+?)_(?!\w))")
    _HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$")
    _BULLET_RE = re.compile(r"^(\s*)[-*•]\s+(.*)$")
    _NUMBERED_RE = re.compile(r"^(\s*)(\d+\.)\s+(.*)$")
    _QUOTE_RE = re.compile(r"^>\s?(.*)$")
    _HR_RE = re.compile(r"^\s*([-*_])\1{2,}\s*$")

    def __init__(
        self,
        master,
        markdown_text: str,
        pt_size: int = 13,
        wrap_px: int = 550,
        bg_color: str = "#0d1b2a",
        fg_color: str = "#ffffff",
        accent_color: str = "#00e5ff",
        scroll_canvas=None,
        on_double_click=None,
    ):
        self._raw_markdown = str(markdown_text or "")
        self._pt_size = max(10, min(22, int(pt_size or 13)))
        self._wrap_px = max(160, int(wrap_px or 550))
        self._bg_color = bg_color
        self._fg_color = fg_color
        self._accent_color = accent_color
        self._scroll_canvas = scroll_canvas
        self._logical_lines = []
        self._link_counter = 0

        try:
            self._scale = float(ctk.ScalingTracker.get_widget_scaling(master))
        except Exception:
            self._scale = 1.0

        self._init_fonts()

        super().__init__(
            master,
            wrap="word",
            bg=self._bg_color,
            fg=self._fg_color,
            font=self._font_normal,
            borderwidth=0,
            highlightthickness=0,
            relief="flat",
            padx=0,
            pady=0,
            spacing1=1,
            spacing2=2,
            spacing3=1,
            cursor="arrow",
            exportselection=True,
            selectbackground="#1b4f72",
            selectforeground="#ffffff",
            insertbackground=self._bg_color,
        )

        self._configure_tags()
        self._render_markdown()
        self._recompute_geometry()

        # Re-sincronizar líneas reales en cuanto Tk asigne ancho real en pantalla (>30 px)
        self.bind("<Configure>", self._on_self_configure)
        # Forward mouse wheel scrolling smoothly to the parent CTkScrollableFrame canvas
        self.bind("<MouseWheel>", self._on_mousewheel)
        if on_double_click is not None:
            self.bind("<Double-1>", on_double_click)

    def _px(self, pt: float) -> int:
        return -max(9, int(round(pt * self._scale)))

    def _init_fonts(self):
        pt = self._pt_size
        code_pt = max(9, pt - 1)
        self._font_normal = tkfont.Font(family="Segoe UI", size=self._px(pt), weight="normal", slant="roman")
        self._font_bold = tkfont.Font(family="Segoe UI", size=self._px(pt), weight="bold", slant="roman")
        self._font_italic = tkfont.Font(family="Segoe UI", size=self._px(pt), weight="normal", slant="italic")
        self._font_bold_italic = tkfont.Font(family="Segoe UI", size=self._px(pt), weight="bold", slant="italic")
        self._font_code = tkfont.Font(family="Consolas", size=self._px(code_pt), weight="normal")
        self._font_h1 = tkfont.Font(family="Segoe UI", size=self._px(pt + 4), weight="bold")
        self._font_h2 = tkfont.Font(family="Segoe UI", size=self._px(pt + 2), weight="bold")
        self._font_h3 = tkfont.Font(family="Segoe UI", size=self._px(pt + 1), weight="bold")

    def _update_fonts_in_place(self):
        pt = self._pt_size
        code_pt = max(9, pt - 1)
        self._font_normal.configure(size=self._px(pt))
        self._font_bold.configure(size=self._px(pt))
        self._font_italic.configure(size=self._px(pt))
        self._font_bold_italic.configure(size=self._px(pt))
        self._font_code.configure(size=self._px(code_pt))
        self._font_h1.configure(size=self._px(pt + 4))
        self._font_h2.configure(size=self._px(pt + 2))
        self._font_h3.configure(size=self._px(pt + 1))

    def _configure_tags(self):
        indent_px = int(round(16 * self._scale))
        code_pad_px = int(round(10 * self._scale))
        self.tag_configure("bold", font=self._font_bold, foreground="#ffffff")
        self.tag_configure("italic", font=self._font_italic, foreground=self._fg_color)
        self.tag_configure("bold_italic", font=self._font_bold_italic, foreground="#ffffff")
        self.tag_configure("code", font=self._font_code, background="#071322", foreground="#00e5ff")
        self.tag_configure(
            "code_block",
            font=self._font_code,
            background="#060d18",
            foreground="#7bed9f",
            lmargin1=code_pad_px,
            lmargin2=code_pad_px,
            rmargin=code_pad_px,
            spacing1=3,
            spacing3=3,
        )
        self.tag_configure("h1", font=self._font_h1, foreground=self._accent_color, spacing1=5, spacing3=3)
        self.tag_configure("h2", font=self._font_h2, foreground=self._accent_color, spacing1=4, spacing3=2)
        self.tag_configure("h3", font=self._font_h3, foreground="#48dbfb", spacing1=3, spacing3=2)
        self.tag_configure("bullet_prefix", font=self._font_bold, foreground=self._accent_color)
        self.tag_configure("list_item", lmargin2=indent_px)
        self.tag_configure("quote_bar", font=self._font_bold, foreground=self._accent_color)
        self.tag_configure("quote_text", font=self._font_italic, foreground="#b8c6db", lmargin2=indent_px)
        self.tag_configure("hr", foreground="#2f3e56")

    def _emit_styled_span(self, text: str, active_tags: tuple):
        """Recursively parses inline Markdown (**bold**, *italic*, ***both***, `code`, [link](url))."""
        if not text:
            return

        # 1. Split out literal `code` spans first so asterisks/underscores inside code are untouched
        parts = self._CODE_SPAN_RE.split(text)
        if len(parts) > 1:
            for idx, part in enumerate(parts):
                if not part:
                    continue
                if idx % 2 == 1 and part.startswith("`") and part.endswith("`") and len(part) >= 2:
                    self.insert("end", part[1:-1], active_tags + ("code",))
                else:
                    self._emit_styled_span(part, active_tags)
            return

        # 2. Find earliest inline token among links, ***bold+italic***, **bold**, *italic*
        candidates = []
        m_lnk = self._LINK_RE.search(text)
        if m_lnk:
            candidates.append((m_lnk.start(), "link", m_lnk))
        m_bi = self._BOLD_ITALIC_RE.search(text)
        if m_bi:
            candidates.append((m_bi.start(), "bold_italic", m_bi))
        m_b = self._BOLD_RE.search(text)
        if m_b:
            candidates.append((m_b.start(), "bold", m_b))
        m_i = self._ITALIC_RE.search(text)
        if m_i:
            candidates.append((m_i.start(), "italic", m_i))

        if not candidates:
            # Merge bold + italic into bold_italic tag so Tkinter applies both weight and slant
            final_tags = self._normalize_style_tags(active_tags)
            self.insert("end", text, final_tags)
            return

        candidates.sort(key=lambda item: item[0])
        _, kind, match = candidates[0]

        if match.start() > 0:
            self.insert("end", text[:match.start()], self._normalize_style_tags(active_tags))

        if kind == "link":
            label, url = match.group(1), match.group(2)
            self._link_counter += 1
            link_tag = f"md_link_{self._link_counter}"
            self.tag_configure(link_tag, foreground="#00e5ff", underline=True, font=self._font_bold)
            self.tag_bind(link_tag, "<Enter>", lambda e: self.configure(cursor="hand2"))
            self.tag_bind(link_tag, "<Leave>", lambda e: self.configure(cursor="arrow"))
            self.tag_bind(link_tag, "<Button-1>", lambda e, u=url: webbrowser.open(u))
            self.insert("end", label, self._normalize_style_tags(active_tags) + (link_tag,))
        elif kind == "bold_italic":
            inner = match.group(2) if match.group(2) is not None else match.group(3)
            self._emit_styled_span(inner, active_tags + ("bold", "italic"))
        elif kind == "bold":
            inner = match.group(2) if match.group(2) is not None else match.group(3)
            self._emit_styled_span(inner, active_tags + ("bold",))
        elif kind == "italic":
            inner = match.group(2) if match.group(2) is not None else match.group(3)
            self._emit_styled_span(inner, active_tags + ("italic",))

        if match.end() < len(text):
            self._emit_styled_span(text[match.end():], active_tags)

    @staticmethod
    def _normalize_style_tags(tags: tuple) -> tuple:
        tag_set = set(tags)
        out = [t for t in tags if t not in ("bold", "italic", "bold_italic")]
        if ("bold" in tag_set and "italic" in tag_set) or "bold_italic" in tag_set:
            out.append("bold_italic")
        elif "bold" in tag_set:
            out.append("bold")
        elif "italic" in tag_set:
            out.append("italic")
        return tuple(out)

    def _render_markdown(self):
        self.configure(state="normal")
        self.delete("1.0", "end")
        self._logical_lines = []

        raw = self._raw_markdown.replace("\r\n", "\n").strip("\n")
        lines = raw.split("\n")

        in_code_block = False
        code_buffer = []
        first_visual_line = True

        def emit_newline():
            nonlocal first_visual_line
            if not first_visual_line:
                self.insert("end", "\n")
            first_visual_line = False

        for line in lines:
            stripped = line.strip()
            if stripped.startswith("```"):
                if not in_code_block:
                    in_code_block = True
                    code_buffer = []
                else:
                    in_code_block = False
                    code_txt = "\n".join(code_buffer)
                    if code_txt:
                        emit_newline()
                        self.insert("end", code_txt, ("code_block",))
                        self._logical_lines.extend(code_buffer)
                    code_buffer = []
                continue

            if in_code_block:
                code_buffer.append(line)
                continue

            emit_newline()

            if not stripped:
                self._logical_lines.append("")
                continue

            if self._HR_RE.match(stripped):
                hr_str = "────────────────────────"
                self.insert("end", hr_str, ("hr",))
                self._logical_lines.append(hr_str)
                continue

            m_h = self._HEADING_RE.match(line)
            if m_h:
                level = len(m_h.group(1))
                h_txt = m_h.group(2).strip()
                h_tag = "h1" if level == 1 else ("h2" if level == 2 else "h3")
                start_idx = self.index("end-1c")
                self._emit_styled_span(h_txt, (h_tag,))
                self.tag_add(h_tag, start_idx, "end-1c")
                self._logical_lines.append(self._strip_inline_markers(h_txt) + "    ")
                continue

            m_q = self._QUOTE_RE.match(line)
            if m_q:
                q_txt = m_q.group(1)
                self.insert("end", "▎ ", ("quote_bar",))
                self._emit_styled_span(q_txt, ("quote_text",))
                self._logical_lines.append("▎ " + self._strip_inline_markers(q_txt))
                continue

            m_bul = self._BULLET_RE.match(line)
            if m_bul:
                indent_spaces = "  " * (len(m_bul.group(1)) // 2)
                item_txt = m_bul.group(2)
                prefix = f"{indent_spaces}• "
                self.insert("end", prefix, ("bullet_prefix", "list_item"))
                self._emit_styled_span(item_txt, ("list_item",))
                self._logical_lines.append(prefix + self._strip_inline_markers(item_txt))
                continue

            m_num = self._NUMBERED_RE.match(line)
            if m_num:
                indent_spaces = "  " * (len(m_num.group(1)) // 2)
                num_lbl = m_num.group(2)
                item_txt = m_num.group(3)
                prefix = f"{indent_spaces}{num_lbl} "
                self.insert("end", prefix, ("bullet_prefix", "list_item"))
                self._emit_styled_span(item_txt, ("list_item",))
                self._logical_lines.append(prefix + self._strip_inline_markers(item_txt))
                continue

            self._emit_styled_span(line, ())
            self._logical_lines.append(self._strip_inline_markers(line))

        # Flush unclosed code block if the AI forgot the closing fence
        if in_code_block and code_buffer:
            emit_newline()
            self.insert("end", "\n".join(code_buffer), ("code_block",))
            self._logical_lines.extend(code_buffer)

        self.configure(state="disabled")

    @classmethod
    def _strip_inline_markers(cls, text: str) -> str:
        s = cls._LINK_RE.sub(r"\1", text)
        s = re.sub(r"(\*\*\*|___|\*\*|__|`)", "", s)
        s = re.sub(r"(?<!\*)\*([^*\n]+?)\*(?!\*)", r"\1", s)
        s = re.sub(r"(?<!\w)_([^_\n]+?)_(?!\w)", r"\1", s)
        return s

    def _recompute_geometry(self):
        wrap_px_scaled = max(140, int(round(self._wrap_px * self._scale)))
        # Tkinter Text(width=N) mide exactamente múltiplos del ancho del carácter '0' de su fuente base
        zero_px = max(4, self._font_normal.measure("0"))
        pad_px = max(10, int(round(12 * self._scale)))

        longest_px = 0
        for ln in self._logical_lines:
            w = self._font_bold.measure(ln)
            if w > longest_px:
                longest_px = w

        self._longest_line_px = longest_px
        non_empty_lines = self._logical_lines or [""]
        self._is_single_unwrapped_line = (
            len(non_empty_lines) == 1 and (longest_px + pad_px) <= wrap_px_scaled
        )

        # Ajustar de forma compacta al texto real sin estirar textos cortos
        target_px = min(max(longest_px + pad_px, zero_px * 2), wrap_px_scaled)
        char_w = max(2, int(math.ceil(target_px / float(zero_px))))

        if self._is_single_unwrapped_line:
            est_lines = 1
        else:
            avail_line_px = max(40, char_w * zero_px - int(round(4 * self._scale)))
            est_lines = 0
            for ln in non_empty_lines:
                if not ln:
                    est_lines += 1
                else:
                    ln_px = self._font_bold.measure(ln)
                    est_lines += max(1, int(math.ceil(ln_px / float(avail_line_px))))

        self._last_synced_w = 0
        self.configure(width=char_w, height=max(1, est_lines))
        if not self._is_single_unwrapped_line:
            self.after(35, self._sync_exact_display_lines)

    def _on_self_configure(self, event=None):
        try:
            if getattr(self, "_is_single_unwrapped_line", False):
                if int(self.cget("height")) != 1:
                    self.configure(height=1)
                return
            w = int(getattr(event, "width", 0) or self.winfo_width())
            if w >= 30 and abs(w - getattr(self, "_last_synced_w", 0)) >= 4:
                self._last_synced_w = w
                self._sync_exact_display_lines()
        except Exception:
            pass

    def _sync_exact_display_lines(self, attempt: int = 0):
        try:
            if not self.winfo_exists():
                return
            if getattr(self, "_is_single_unwrapped_line", False):
                if int(self.cget("height")) != 1:
                    self.configure(height=1)
                return

            actual_w = int(self.winfo_width())
            # Nunca medir displaylines cuando el widget aún mide 1 px (sin mapear), pues envuelve letra por letra
            if not self.winfo_ismapped() or actual_w < 30:
                if attempt < 8:
                    self.after(45, lambda: self._sync_exact_display_lines(attempt + 1))
                return

            res = self.count("1.0", "end-1c", "displaylines")
            if res is not None:
                n_disp = int(res[0]) if isinstance(res, (tuple, list)) else int(res)
                exact_h = max(1, n_disp + 1)
                if int(self.cget("height")) != exact_h:
                    self.configure(height=exact_h)
        except Exception:
            pass

    def set_font_size(self, pt_size: int):
        self._pt_size = max(10, min(22, int(pt_size or 13)))
        self._update_fonts_in_place()
        self._recompute_geometry()

    def set_wrap_px(self, wrap_px: int):
        self._wrap_px = max(160, int(wrap_px or 550))
        self._recompute_geometry()

    def _on_mousewheel(self, event):
        if self._scroll_canvas is not None:
            try:
                units = int(-1 * (event.delta / 120))
                if units != 0:
                    self._scroll_canvas.yview_scroll(units, "units")
                return "break"
            except Exception:
                pass
        return None


class ImageToCADWindow(ctk.CTkToplevel):
    """
    Aplicación nativa 'Image to model (CAD)' de un solo panel ('NÚCLEO CAD PARAMÉTRICO').
    Al finalizar la creación, la ventana permanece abierta por si deseas crear más modelos
    y abre automáticamente el modelo generado en el programa CAD configurado (FreeCAD por defecto).
    """
    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.title("Image to model (CAD)")
        self.geometry("500x575")
        self.minsize(420, 480)
        self.resizable(True, True)

        # Bring cleanly to foreground without modal grab deadlock so J.A.R.V.I.S. ComputerAgent can operate it freely
        self.lift()
        self.focus_force()
        try:
            self.attributes("-topmost", True)
            self.after(350, lambda: self.winfo_exists() and self.attributes("-topmost", False))
        except Exception:
            pass

        self.image_path = None
        self.generating = False

        self.models_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
        os.makedirs(self.models_dir, exist_ok=True)

        # Single-column layout: ONLY "NÚCLEO CAD PARAMÉTRICO"
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        main_f = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541")
        main_f.grid(row=0, column=0, sticky="nsew", padx=15, pady=15)
        main_f.grid_columnconfigure(0, weight=1)
        main_f.pack_propagate(False)

        hdr_row = ctk.CTkFrame(main_f, fg_color="transparent")
        hdr_row.pack(fill="x", padx=20, pady=(18, 6))
        ctk.CTkLabel(
            hdr_row,
            text="NÚCLEO CAD PARAMÉTRICO",
            font=("Segoe UI", 16, "bold"),
            text_color="#00ffcc"
        ).pack(side="left")

        cad_prog_lbl = self.parent.config.get("cad_default_program", "FreeCAD")
        ctk.CTkLabel(
            hdr_row,
            text=f"Auto: {cad_prog_lbl}",
            font=("Consolas", 10, "bold"),
            text_color="#00e5ff"
        ).pack(side="right", pady=2)

        form_f = ctk.CTkFrame(main_f, fg_color="transparent")
        form_f.pack(fill="both", expand=True, padx=20, pady=(0, 15))

        # 1. Model Name Entry
        ctk.CTkLabel(form_f, text="Nombre del Modelo:", font=("Segoe UI", 11), text_color="#a5b1c2").pack(anchor="w", pady=(4, 2))
        self.ent_name = ctk.CTkEntry(form_f, placeholder_text="ej. soporte de celular")
        self.ent_name.pack(fill="x", pady=(0, 8))

        # 2. Specifications / Dimensions Entry
        ctk.CTkLabel(
            form_f,
            text="Especificaciones / Medidas en mm (ej. soporte de celular, ángulos, grosor):",
            font=("Segoe UI", 11),
            text_color="#a5b1c2"
        ).pack(anchor="w", pady=(2, 2))
        self.ent_specs = ctk.CTkEntry(
            form_f,
            placeholder_text="ej. Soporte de celular 80mm ancho, ranura 15mm, ángulo 65° con pasacables"
        )
        self.ent_specs.pack(fill="x", pady=(0, 8))

        # 3. Reference Sketch / Crayon Drawing / Image / Blueprint Box
        ctk.CTkLabel(
            form_f,
            text="Boceto de Referencia (Crayón, Dibujo, Imagen o Blueprint):",
            font=("Segoe UI", 11),
            text_color="#a5b1c2"
        ).pack(anchor="w", pady=(2, 2))

        self.preview_frame = ctk.CTkFrame(form_f, fg_color="#03071e", border_width=1, border_color="#3a0ca3", height=150)
        self.preview_frame.pack(fill="x", pady=(0, 6))
        self.preview_frame.pack_propagate(False)

        self.lbl_preview = ctk.CTkLabel(
            self.preview_frame,
            text="🖍️ Clic para adjuntar boceto con crayón, imagen o blueprint\n(Soporta PNG, JPG, WEBP — Opcional si describes la pieza arriba)",
            font=("Segoe UI", 11, "italic"),
            text_color="#718093",
            justify="center",
            wraplength=410
        )
        self.lbl_preview.pack(expand=True)

        self.preview_frame.bind("<Button-1>", lambda e: self.select_image())
        self.lbl_preview.bind("<Button-1>", lambda e: self.select_image())

        # Quick Sketch Bar (Path input + From Chat + Paste Clipboard)
        quick_bar = ctk.CTkFrame(form_f, fg_color="transparent")
        quick_bar.pack(fill="x", pady=(0, 12))

        self.ent_img_path = ctk.CTkEntry(
            quick_bar,
            placeholder_text="Ruta opcional de boceto/imagen...",
            height=28,
            font=("Segoe UI", 10)
        )
        self.ent_img_path.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.ent_img_path.bind("<Return>", lambda e: self.load_image_from_path(self.ent_img_path.get().strip()))
        self.ent_img_path.bind("<FocusOut>", lambda e: self.load_image_from_path(self.ent_img_path.get().strip(), silent=True))

        has_chat_img = bool(
            (getattr(self.parent, "attached_image_path", None) and os.path.exists(self.parent.attached_image_path))
            or (getattr(self.parent, "last_image_path", None) and os.path.exists(self.parent.last_image_path))
        )
        self.btn_from_chat = ctk.CTkButton(
            quick_bar,
            text="📎 Del Chat",
            font=("Segoe UI", 10, "bold"),
            width=78,
            height=28,
            fg_color="#00a8ff" if has_chat_img else "#1c2541",
            hover_color="#00c0ff",
            text_color="#ffffff",
            command=self.use_chat_sketch
        )
        self.btn_from_chat.pack(side="left", padx=2)

        self.btn_paste_clip = ctk.CTkButton(
            quick_bar,
            text="📋 Pegar",
            font=("Segoe UI", 10, "bold"),
            width=66,
            height=28,
            fg_color="#1c2541",
            hover_color="#3a0ca3",
            text_color="#ffffff",
            command=self.paste_sketch_from_clipboard
        )
        self.btn_paste_clip.pack(side="left", padx=(2, 0))

        # 4. Create CAD Model Button
        self.btn_create = ctk.CTkButton(
            form_f,
            text="Crear Modelo CAD",
            font=("Segoe UI", 13, "bold"),
            fg_color="#00ffcc",
            hover_color="#00b894",
            text_color="#03071e",
            height=40,
            command=self.start_generation
        )
        self.btn_create.pack(fill="x", pady=(4, 10))

        # 5. Status & Progress Bar
        self.status_lbl = ctk.CTkLabel(
            form_f,
            text="Estado: Listo",
            font=("Segoe UI", 11, "bold"),
            text_color="#a5b1c2",
            wraplength=420,
            justify="left"
        )
        self.status_lbl.pack(anchor="w", pady=(2, 4))

        self.progress_bar = ctk.CTkProgressBar(form_f, progress_color="#00ffcc", fg_color="#1c2541")
        self.progress_bar.set(0)
        self.progress_bar.pack(fill="x", pady=(0, 8))

        # Auto-preload sketch only if attached in the active chat turn or draft
        active_sketch = getattr(self.parent, "attached_image_path", None) or getattr(self.parent, "_turn_image_path", None)
        if active_sketch and os.path.exists(active_sketch):
            self.load_image_from_path(active_sketch, silent=True)

    def load_image_from_path(self, path: str, silent: bool = False):
        clean_p = str(path or "").strip().strip('"')
        if not clean_p:
            self.image_path = None
            return False
        if not os.path.exists(clean_p):
            if not silent:
                messagebox.showerror("Archivo no encontrado", f"No existe la imagen en:\n{clean_p}")
            return False
        self.image_path = clean_p
        self.ent_img_path.delete(0, "end")
        self.ent_img_path.insert(0, clean_p)
        try:
            pil_img = Image.open(clean_p)
            pil_img.thumbnail((240, 130))
            self.photo = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=pil_img.size)
            self.lbl_preview.configure(image=self.photo, text="")
        except Exception:
            self.lbl_preview.configure(image=None, text=f"📎 {os.path.basename(clean_p)}")
        return True

    def select_image(self):
        if self.generating:
            return
        path = filedialog.askopenfilename(
            title="Seleccionar Boceto, Dibujo a Crayón, Imagen o Blueprint",
            filetypes=[("Archivos de Imagen", "*.png *.jpg *.jpeg *.webp *.bmp")]
        )
        if path:
            self.load_image_from_path(path)

    def use_chat_sketch(self):
        if self.generating:
            return
        candidate = (
            getattr(self.parent, "attached_image_path", None)
            or getattr(self.parent, "last_image_path", None)
        )
        if candidate and os.path.exists(candidate):
            self.load_image_from_path(candidate)
            self.update_status(f"Boceto cargado desde el chat: {os.path.basename(candidate)}", 0.0)
        else:
            self.update_status("No hay imagen adjunta reciente en el chat.", 0.0)

    def paste_sketch_from_clipboard(self):
        if self.generating:
            return
        try:
            from PIL import ImageGrab
            clip = ImageGrab.grabclipboard()
            if isinstance(clip, Image.Image):
                os.makedirs(self.parent.images_dir, exist_ok=True)
                save_p = os.path.join(self.parent.images_dir, f"boceto_clip_{time.strftime('%Y%m%d_%H%M%S')}.png")
                clip.save(save_p)
                self.load_image_from_path(save_p)
                self.update_status("Boceto pegado desde el portapapeles.", 0.0)
            elif isinstance(clip, list) and clip and os.path.exists(str(clip[0])):
                self.load_image_from_path(str(clip[0]))
            else:
                self.update_status("El portapapeles no contiene una imagen.", 0.0)
        except Exception as ex:
            self.update_status(f"No se pudo leer el portapapeles: {ex}", 0.0)

    def start_generation(self):
        if self.generating:
            return

        proj_name = self.ent_name.get().strip()
        specs_txt = self.ent_specs.get().strip()
        typed_path = self.ent_img_path.get().strip()

        if typed_path and typed_path != (self.image_path or ""):
            self.load_image_from_path(typed_path, silent=True)

        if not proj_name:
            proj_name = f"pieza_cad_{time.strftime('%H%M%S')}"
            self.ent_name.insert(0, proj_name)

        if not specs_txt and not self.image_path:
            self.update_status("⚠️ Adjunta un boceto/imagen o escribe las especificaciones de la pieza.", 0.0)
            return

        self.generating = True
        self.btn_create.configure(state="disabled", text="PROCESANDO CAD...")
        self.update_status("Iniciando motor CAD paramétrico...", 0.08)

        threading.Thread(
            target=self.generation_worker,
            args=(proj_name, specs_txt, self.image_path),
            daemon=True
        ).start()

    def generation_worker(self, proj_name, specs_txt, sketch_path):
        try:
            engine = CADGeneratorEngine(config=self.parent.config, cad_dir=self.models_dir)
            info = engine.generate_cad(
                description=specs_txt or f"Modelo CAD mecánico funcional '{proj_name}' basado en el boceto adjunto.",
                sketch_image_path=sketch_path,
                model_name=proj_name,
                status_callback=self.update_status,
            )

            dims = info["dimensions_mm"]
            # Automatically open the generated model in the configured CAD program (FreeCAD by default)!
            launch_ok, launch_note = self.parent.open_cad_in_configured_app(
                step_path=info.get("step_path"),
                stl_path=info.get("stl_path"),
                glb_path=info.get("glb_path"),
                model_name=info["name"],
                notify=False,
            )

            done_msg = (
                f"✅ ¡Listo! '{info['name']}' ({dims['width_x']}×{dims['depth_y']}×{dims['height_z']} mm) — "
                f"{launch_note}"
            )

            def _on_ui_success():
                if self.winfo_exists():
                    self.status_lbl.configure(text=f"Estado: {done_msg}", text_color="#2ed573")
                    self.progress_bar.set(1.0)
                self.parent.notify_task_completion(
                    "✅ Image to model (CAD) — Pieza Lista",
                    f"'{info['name']}' guardado en models/{info['name']}/ y abierto ({launch_note}).",
                    level="success"
                )

            self.after(0, _on_ui_success)

        except Exception as e:
            logger.error(f"CAD generation error: {e}")
            err_short = str(e)
            if len(err_short) > 130:
                err_short = err_short[:127] + "..."
            self.after(0, lambda msg=err_short: self.winfo_exists() and self.status_lbl.configure(text=f"Estado: ❌ Error — {msg}", text_color="#ff4757"))
            self.after(0, lambda: self.winfo_exists() and self.progress_bar.set(0.0))
        finally:
            self.generating = False
            # Window stays open so the user can create more models right away!
            self.after(0, lambda: self.winfo_exists() and self.btn_create.configure(state="normal", text="Crear Modelo CAD"))

    def update_status(self, text, progress_val):
        def _upd():
            if self.winfo_exists():
                self.status_lbl.configure(text=f"Estado: {text}", text_color="#a5b1c2")
                self.progress_bar.set(progress_val)
        self.after(0, _upd)


class DomoticaWindow(ctk.CTkToplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.title("Domótica (Home Assistant)")
        self.geometry("950x650")
        self.resizable(True, True)
        
        # Ensure it appears on top
        self.transient(parent)
        self.grab_set()
        
        # State
        self.connecting = False
        self.entities = []
        
        # Layout
        self.grid_rowconfigure(0, weight=0) # Top Panel (credentials)
        self.grid_rowconfigure(1, weight=1) # Main Scrollable content
        self.grid_columnconfigure(0, weight=1)
        
        # TOP PANEL: Credentials & Status
        top_f = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541", height=80)
        top_f.grid(row=0, column=0, sticky="ew", padx=15, pady=15)
        top_f.grid_propagate(False)
        
        # URL Label & Entry
        lbl_url = ctk.CTkLabel(top_f, text="HA URL:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2")
        lbl_url.pack(side="left", padx=(15, 5), pady=25)
        
        self.ent_url = ctk.CTkEntry(top_f, placeholder_text="http://192.168.1.X:8123", width=200)
        self.ent_url.pack(side="left", padx=5, pady=25)
        self.ent_url.insert(0, self.parent.config.get("homeassistant_url", "http://localhost:8123"))
        
        # Token Label & Entry
        lbl_tok = ctk.CTkLabel(top_f, text="Token:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2")
        lbl_tok.pack(side="left", padx=(15, 5), pady=25)
        
        self.ent_token = ctk.CTkEntry(top_f, placeholder_text="Acceso de Larga Duración...", show="*", width=220)
        self.ent_token.pack(side="left", padx=5, pady=25)
        self.ent_token.insert(0, self.parent.config.get("homeassistant_token", ""))
        
        # Connect Button
        self.btn_connect = ctk.CTkButton(
            top_f, text="Conectar y Guardar", font=("Segoe UI", 11, "bold"),
            fg_color="#00ffcc", hover_color="#00b894", text_color="#03071e",
            width=130, command=self.save_and_connect
        )
        self.btn_connect.pack(side="left", padx=15, pady=25)
        
        # Status Light Indicator
        self.status_indicator = ctk.CTkLabel(top_f, text="● Desconectado", font=("Segoe UI", 11, "bold"), text_color="#ff4757")
        self.status_indicator.pack(side="left", padx=10, pady=25)
        
        # Refresh Button
        self.btn_refresh = ctk.CTkButton(
            top_f, text="🔄 Refrescar", font=("Segoe UI", 11, "bold"),
            fg_color="#1c2541", hover_color="#3a0ca3", text_color="#ffffff",
            width=90, command=self.fetch_devices_async
        )
        self.btn_refresh.pack(side="right", padx=15, pady=25)
        
        # MAIN SCROLLABLE CONTENT: Scrollable frame to show cards
        self.scroll_devices = ctk.CTkScrollableFrame(self, fg_color="#03071e", border_width=1, border_color="#1c2541")
        self.scroll_devices.grid(row=1, column=0, sticky="nsew", padx=15, pady=(0, 15))
        self.scroll_devices.grid_columnconfigure(0, weight=1)
        self.scroll_devices.grid_columnconfigure(1, weight=1) # 2 columns grid for cards
        
        # If credentials exist, try connecting initially
        if self.parent.config.get("homeassistant_token"):
            self.fetch_devices_async()
            
    def save_and_connect(self):
        url = self.ent_url.get().strip()
        token = self.ent_token.get().strip()
        
        if not url:
            messagebox.showerror("Error", "Por favor ingrese la URL de Home Assistant.")
            return
        if not token:
            messagebox.showerror("Error", "Por favor ingrese su Token de Acceso.")
            return
            
        # Remove trailing slash from URL
        if url.endswith("/"):
            url = url[:-1]
            
        self.parent.config["homeassistant_url"] = url
        self.parent.config["homeassistant_token"] = token
        save_config(self.parent.config)
        
        self.fetch_devices_async()
        
    def fetch_devices_async(self):
        if self.connecting:
            return
        self.connecting = True
        self.btn_refresh.configure(state="disabled", text="Cargando...")
        self.status_indicator.configure(text="● Consultando API...", text_color="#eccc68")
        
        threading.Thread(target=self.fetch_devices_worker, daemon=True).start()
        
    def fetch_devices_worker(self):
        url = self.parent.config.get("homeassistant_url", "")
        token = self.parent.config.get("homeassistant_token", "")
        
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }
        
        try:
            # First, check API connection status
            test_resp = requests.get(f"{url}/api/", headers=headers, timeout=10)
            if test_resp.status_code != 200:
                raise Exception(f"Código de estado HTTP: {test_resp.status_code}")
                
            # Fetch all states
            states_resp = requests.get(f"{url}/api/states", headers=headers, timeout=15)
            if states_resp.status_code != 200:
                raise Exception(f"Error al obtener estados: HTTP {states_resp.status_code}")
                
            entities_data = states_resp.json()
            
            # Filter entities we can show and control
            allowed_domains = ("light", "switch", "input_boolean", "sensor", "binary_sensor", "climate")
            filtered_entities = []
            
            for ent in entities_data:
                ent_id = ent.get("entity_id", "")
                domain = ent_id.split(".")[0] if "." in ent_id else ""
                if domain in allowed_domains:
                    filtered_entities.append(ent)
                    
            # Sort by friendly name
            filtered_entities.sort(key=lambda e: e.get("attributes", {}).get("friendly_name") or e.get("entity_id"))
            
            self.entities = filtered_entities
            self.after(0, lambda: self.status_indicator.configure(text="● Conectado", text_color="#2ed573"))
            self.after(0, self.render_entities)
            
        except Exception as e:
            self.entities = []
            self.after(0, lambda: self.status_indicator.configure(text="● Error", text_color="#ff4757"))
            self.after(0, lambda err=str(e): messagebox.showerror("Error de Conexión", f"No se pudo establecer conexión con Home Assistant:\n{err}"))
            self.after(0, self.render_entities)
            
        finally:
            self.connecting = False
            self.after(0, lambda: self.btn_refresh.configure(state="normal", text="🔄 Refrescar"))
            
    def render_entities(self):
        # Clear main area
        for w in self.scroll_devices.winfo_children():
            w.destroy()
            
        if not self.entities:
            lbl_empty = ctk.CTkLabel(
                self.scroll_devices,
                text="No hay dispositivos compatibles listados o no se pudo conectar.\nVerifique sus credenciales de Home Assistant.",
                font=("Segoe UI", 12, "italic"),
                text_color="#718093"
            )
            lbl_empty.pack(pady=60)
            return
            
        # Draw 2 columns layout
        for i, ent in enumerate(self.entities):
            ent_id = ent.get("entity_id", "")
            domain = ent_id.split(".")[0]
            state = ent.get("state", "unknown")
            attrs = ent.get("attributes", {})
            friendly_name = attrs.get("friendly_name") or ent_id
            
            # Map Emojis
            emoji = "⚙️"
            if domain == "light":
                emoji = "💡"
            elif domain in ("switch", "input_boolean"):
                emoji = "🔌"
            elif domain == "sensor":
                emoji = "🌡️"
            elif domain == "binary_sensor":
                emoji = "🚪"
            elif domain == "climate":
                emoji = "❄️" if state == "cool" else "🔥" if state == "heat" else "🍃"
                
            unit = attrs.get("unit_of_measurement", "")
            state_text = f"{state} {unit}".strip()
            
            # Card Container
            card = ctk.CTkFrame(self.scroll_devices, fg_color="#0b132b", border_width=1, border_color="#1c2541", height=75)
            # Grid layout for cards in 2 columns
            r = i // 2
            c = i % 2
            card.grid(row=r, column=c, sticky="nsew", padx=10, pady=8)
            card.grid_propagate(False)
            
            # Grid internally for card: 3 columns (Icon/Name, State, Control)
            card.columnconfigure(0, weight=2)
            card.columnconfigure(1, weight=1)
            card.columnconfigure(2, weight=1)
            card.rowconfigure(0, weight=1)
            
            # Icon + Name
            info_f = ctk.CTkFrame(card, fg_color="transparent")
            info_f.grid(row=0, column=0, sticky="w", padx=10, pady=10)
            
            lbl_emoji_name = ctk.CTkLabel(
                info_f, 
                text=f"{emoji} {friendly_name}", 
                font=("Segoe UI", 12, "bold"), 
                text_color="#ffffff",
                anchor="w",
                justify="left"
            )
            lbl_emoji_name.pack(anchor="w")
            
            lbl_ent_id = ctk.CTkLabel(info_f, text=ent_id, font=("Consolas", 9), text_color="#718093", anchor="w")
            lbl_ent_id.pack(anchor="w")
            
            # State label
            lbl_state = ctk.CTkLabel(
                card, 
                text=state_text.upper(), 
                font=("Segoe UI", 11, "bold"), 
                text_color="#00ffcc" if state in ("on", "open", "active") or domain == "sensor" else "#a5b1c2"
            )
            lbl_state.grid(row=0, column=1, sticky="center", padx=5)
            
            # Controls
            control_f = ctk.CTkFrame(card, fg_color="transparent")
            control_f.grid(row=0, column=2, sticky="e", padx=10)
            
            if domain in ("light", "switch", "input_boolean"):
                # Toggle Switch
                is_on = state == "on"
                
                # Switch command
                def make_toggle_cmd(eid=ent_id, cur_st=state, label=lbl_state):
                    return lambda val: self.toggle_entity(eid, cur_st, label)
                    
                switch_widget = ctk.CTkSwitch(
                    control_f, text="", width=40, height=20,
                    progress_color="#00ffcc", fg_color="#1c2541"
                )
                if is_on:
                    switch_widget.select()
                switch_widget.configure(command=make_toggle_cmd(ent_id, state, lbl_state))
                switch_widget.pack()
                
            elif domain == "climate":
                # Temperature target controls
                tgt_temp = attrs.get("temperature") or attrs.get("target_temp_high") or 22
                
                lbl_tgt = ctk.CTkLabel(control_f, text=f"{tgt_temp}°", font=("Segoe UI", 11, "bold"), text_color="#ffffff")
                
                def make_temp_cmd(eid=ent_id, cur_t=tgt_temp, diff=1, label=lbl_tgt):
                    return lambda: self.adjust_temperature(eid, cur_t, diff, label)
                    
                btn_down = ctk.CTkButton(
                    control_f, text="-", font=("Segoe UI", 11, "bold"),
                    fg_color="#1c2541", hover_color="#3a0ca3", text_color="#ffffff",
                    width=22, height=22, command=make_temp_cmd(ent_id, tgt_temp, -1, lbl_tgt)
                )
                btn_down.pack(side="left", padx=2)
                
                lbl_tgt.pack(side="left", padx=2)
                
                btn_up = ctk.CTkButton(
                    control_f, text="+", font=("Segoe UI", 11, "bold"),
                    fg_color="#1c2541", hover_color="#3a0ca3", text_color="#ffffff",
                    width=22, height=22, command=make_temp_cmd(ent_id, tgt_temp, 1, lbl_tgt)
                )
                btn_up.pack(side="left", padx=2)
                
            else:
                # Sensors and binary sensors don't have control widgets, just display a check icon or state info
                lbl_no_ctrl = ctk.CTkLabel(control_f, text="Lectura", font=("Segoe UI", 9, "italic"), text_color="#718093")
                lbl_no_ctrl.pack()
                
    def toggle_entity(self, entity_id, current_state, label_to_update):
        domain = entity_id.split(".")[0]
        service = "turn_off" if current_state == "on" else "turn_on"
        
        # UI optimistic update
        new_state = "off" if current_state == "on" else "on"
        label_to_update.configure(
            text=new_state.upper(),
            text_color="#a5b1c2" if new_state == "off" else "#00ffcc"
        )
        
        threading.Thread(
            target=self.call_service_worker,
            args=(domain, service, {"entity_id": entity_id}),
            daemon=True
        ).start()
        
    def adjust_temperature(self, entity_id, current_temp, difference, label_to_update):
        new_temp = float(current_temp) + difference
        label_to_update.configure(text=f"{new_temp}°")
        
        threading.Thread(
            target=self.call_service_worker,
            args=("climate", "set_temperature", {"entity_id": entity_id, "temperature": new_temp}),
            daemon=True
        ).start()
        
    def call_service_worker(self, domain, service, service_data):
        url = self.parent.config.get("homeassistant_url", "")
        token = self.parent.config.get("homeassistant_token", "")
        
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }
        
        try:
            resp = requests.post(
                f"{url}/api/services/{domain}/{service}",
                headers=headers,
                json=service_data,
                timeout=10
            )
            if resp.status_code not in (200, 201):
                logger.error(f"Error calling service: HTTP {resp.status_code} - {resp.text}")
                
            # Trigger list update after a short delay to get the new state correctly from HA
            time.sleep(1)
            self.after(0, self.fetch_devices_async)
        except Exception as e:
            logger.error(f"Failed to trigger service call: {e}")


class SuitDiagnosticsWindow(ctk.CTkToplevel):
    """
    Aplicación nativa 'Diagnóstico del traje' (Protocolo Mark HUD).
    Muestra en tiempo real la silueta holográfica de la armadura, estado Online/Simulador/Offline
    de cada extremidad, protocolos sincronizados, configuración de puertos COM/IP (ESP32/Arduino),
    límites mecánicos de servos para piezas impresas en 3D y telemetría en vivo (<50 ms).
    """

    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.hw: RealtimeHardwareController = parent.hardware_controller
        self.title("Diagnóstico del traje — Protocolo Mark HUD")
        self.geometry("1020x670")
        self.minsize(820, 560)
        self.resizable(True, True)

        self.lift()
        self.after(80, self.focus_force)

        self.active = True
        self.pulse_phase = 0.0
        self.selected_module = "helmet"
        self._hitboxes = []

        self.grid_columnconfigure(0, weight=5)
        self.grid_columnconfigure(1, weight=6)
        self.grid_rowconfigure(0, weight=1)

        # ==========================================================
        # PANEL IZQUIERDO: SILUETA HOLOGRÁFICA MARK + PROTOCOLOS
        # ==========================================================
        left_f = ctk.CTkFrame(self, fg_color="#050b16", border_width=1, border_color="#00e5ff")
        left_f.grid(row=0, column=0, sticky="nsew", padx=(14, 7), pady=14)
        left_f.grid_columnconfigure(0, weight=1)
        left_f.grid_rowconfigure(0, weight=0)
        left_f.grid_rowconfigure(1, weight=1)
        left_f.grid_rowconfigure(2, weight=0)

        hdr_f = ctk.CTkFrame(left_f, fg_color="transparent")
        hdr_f.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 4))
        ctk.CTkLabel(
            hdr_f,
            text="🛡️ DIAGNÓSTICO HOLOGRÁFICO MARK",
            font=("Segoe UI", 14, "bold"),
            text_color="#00e5ff",
        ).pack(side="left")
        ctk.CTkLabel(
            hdr_f,
            text="Haz clic en una extremidad",
            font=("Segoe UI", 10, "italic"),
            text_color="#7f8fa6",
        ).pack(side="right")

        self.canvas_hud = tk.Canvas(
            left_f,
            bg="#030712",
            highlightthickness=1,
            highlightbackground="#14284b",
            cursor="hand2",
        )
        self.canvas_hud.grid(row=1, column=0, sticky="nsew", padx=12, pady=6)
        self.canvas_hud.bind("<Button-1>", self._on_hud_click)

        # Barra de Protocolos Sincronizados
        proto_f = ctk.CTkFrame(left_f, fg_color="#091326", border_width=1, border_color="#1c2d4a")
        proto_f.grid(row=2, column=0, sticky="ew", padx=12, pady=(4, 12))
        for col_i in range(3):
            proto_f.grid_columnconfigure(col_i, weight=1)

        protocols = [
            ("⚔️ Modo Combate", "combat_mode", "#c23616", "#e84118"),
            ("🛡️ Modo Reposo", "standby_mode", "#0097e6", "#00a8ff"),
            ("🔓 Abrir Traje", "open_suit", "#00b894", "#00cec9"),
            ("🔒 Sellar Traje", "seal_suit", "#3a0ca3", "#4cc9f0"),
            ("⚡ Test Repulsores", "repulsor_test", "#e1b12c", "#fbc531"),
            ("🛑 Emergencia", "emergency_off", "#6F1E51", "#B53471"),
        ]
        for idx, (lbl, pid, fg_c, hv_c) in enumerate(protocols):
            ctk.CTkButton(
                proto_f,
                text=lbl,
                font=("Segoe UI", 11, "bold"),
                fg_color=fg_c,
                hover_color=hv_c,
                height=30,
                command=lambda p=pid: self._trigger_protocol(p),
            ).grid(row=idx // 3, column=idx % 3, sticky="ew", padx=5, pady=5)

        # ==========================================================
        # PANEL DERECHO: ENLACE FÍSICO, CALIBRACIÓN Y TELEMETRÍA
        # ==========================================================
        right_f = ctk.CTkFrame(self, fg_color="#081021", border_width=1, border_color="#1c2d4a")
        right_f.grid(row=0, column=1, sticky="nsew", padx=(7, 14), pady=14)
        right_f.grid_columnconfigure(0, weight=1)
        right_f.grid_rowconfigure(0, weight=0)  # Selector de módulos
        right_f.grid_rowconfigure(1, weight=0)  # Conexión física + Calibración
        right_f.grid_rowconfigure(2, weight=0)  # Controles manuales en tiempo real
        right_f.grid_rowconfigure(3, weight=1)  # Consola de telemetría

        # 1. Selector rápido de subsistema
        mod_bar = ctk.CTkFrame(right_f, fg_color="#0b162c", corner_radius=6)
        mod_bar.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))
        for col_i in range(4):
            mod_bar.grid_columnconfigure(col_i, weight=1)

        self._mod_btns = {}
        short_labels = [
            ("helmet", "🪖 Casco"),
            ("arc_reactor", "💠 Reactor"),
            ("right_arm", "🦾 Brazo Der."),
            ("left_arm", "🦾 Brazo Izq."),
            ("back_flaps", "🪽 Flaps"),
            ("boots", "🚀 Botas"),
            ("dum_e", "🤖 Dum-E"),
        ]
        for idx, (mid, mlabel) in enumerate(short_labels):
            b = ctk.CTkButton(
                mod_bar,
                text=mlabel,
                font=("Segoe UI", 11, "bold"),
                height=28,
                fg_color="#162447",
                hover_color="#00a8ff",
                command=lambda m=mid: self.select_module(m),
            )
            b.grid(row=idx // 4, column=idx % 4, sticky="ew", padx=4, pady=4)
            self._mod_btns[mid] = b

        # 2. Tarjeta de Enlace Físico (ESP32 / Serial / Wi-Fi / Moonraker) + Límites Servo
        cfg_card = ctk.CTkFrame(right_f, fg_color="#0b162c", border_width=1, border_color="#1f3558")
        cfg_card.grid(row=1, column=0, sticky="ew", padx=12, pady=6)
        cfg_card.grid_columnconfigure(1, weight=1)

        self.lbl_mod_title = ctk.CTkLabel(
            cfg_card,
            text="SUBSISTEMA: CASCO MARK",
            font=("Segoe UI", 13, "bold"),
            text_color="#00ffcc",
        )
        self.lbl_mod_title.grid(row=0, column=0, columnspan=3, sticky="w", padx=12, pady=(10, 4))

        ctk.CTkLabel(cfg_card, text="Transporte:", font=("Segoe UI", 11), text_color="#a5b1c2").grid(
            row=1, column=0, sticky="w", padx=12, pady=4
        )
        self.opt_transport = ctk.CTkOptionMenu(
            cfg_card,
            values=["sim", "serial", "wifi_udp", "wifi_http"],
            width=155,
            fg_color="#162447",
            button_color="#00a8ff",
        )
        self.opt_transport.grid(row=1, column=1, sticky="w", padx=6, pady=4)

        ctk.CTkButton(
            cfg_card,
            text="🔍 Detectar COM",
            font=("Segoe UI", 10, "bold"),
            fg_color="#1f3558",
            hover_color="#3a0ca3",
            width=115,
            height=26,
            command=self._detect_com_ports,
        ).grid(row=1, column=2, sticky="e", padx=12, pady=4)

        ctk.CTkLabel(cfg_card, text="Puerto COM / IP:", font=("Segoe UI", 11), text_color="#a5b1c2").grid(
            row=2, column=0, sticky="w", padx=12, pady=4
        )
        self.ent_endpoint = ctk.CTkEntry(
            cfg_card, placeholder_text="Ej: COM3  ó  192.168.1.51:4210  ó  http://192.168.1.80:7125"
        )
        self.ent_endpoint.grid(row=2, column=1, columnspan=2, sticky="ew", padx=(6, 12), pady=4)

        lim_row = ctk.CTkFrame(cfg_card, fg_color="transparent")
        lim_row.grid(row=3, column=0, columnspan=3, sticky="ew", padx=12, pady=(4, 10))

        ctk.CTkLabel(lim_row, text="Límite Mín°:", font=("Segoe UI", 11), text_color="#a5b1c2").pack(side="left")
        self.ent_min_ang = ctk.CTkEntry(lim_row, width=56)
        self.ent_min_ang.pack(side="left", padx=(4, 12))

        ctk.CTkLabel(lim_row, text="Máx°:", font=("Segoe UI", 11), text_color="#a5b1c2").pack(side="left")
        self.ent_max_ang = ctk.CTkEntry(lim_row, width=56)
        self.ent_max_ang.pack(side="left", padx=(4, 12))

        ctk.CTkButton(
            lim_row,
            text="💾 Guardar y Probar Enlace",
            font=("Segoe UI", 11, "bold"),
            fg_color="#00ffcc",
            hover_color="#00b894",
            text_color="#030712",
            height=28,
            command=self._save_and_ping_module,
        ).pack(side="right")

        # 3. Tarjeta de Acciones Manuales Directas + Slider en Vivo
        act_card = ctk.CTkFrame(right_f, fg_color="#0b162c", border_width=1, border_color="#1f3558")
        act_card.grid(row=2, column=0, sticky="ew", padx=12, pady=6)
        act_card.grid_columnconfigure(0, weight=1)

        self.lbl_live_state = ctk.CTkLabel(
            act_card,
            text="Estado actual: --",
            font=("Consolas", 11, "bold"),
            text_color="#00e5ff",
        )
        self.lbl_live_state.grid(row=0, column=0, sticky="w", padx=12, pady=(8, 4))

        self.quick_btns_frame = ctk.CTkFrame(act_card, fg_color="transparent")
        self.quick_btns_frame.grid(row=1, column=0, sticky="ew", padx=8, pady=4)

        slider_row = ctk.CTkFrame(act_card, fg_color="transparent")
        slider_row.grid(row=2, column=0, sticky="ew", padx=12, pady=(2, 10))
        ctk.CTkLabel(slider_row, text="Ángulo / Potencia:", font=("Segoe UI", 11), text_color="#a5b1c2").pack(
            side="left", padx=(0, 8)
        )
        self.lbl_slider_val = ctk.CTkLabel(slider_row, text="0", font=("Consolas", 11, "bold"), text_color="#00ffcc", width=40)
        self.lbl_slider_val.pack(side="right")
        self.slider_ctrl = ctk.CTkSlider(
            slider_row,
            from_=0,
            to=180,
            progress_color="#00e5ff",
            button_color="#00ffcc",
            command=self._on_slider_drag,
        )
        self.slider_ctrl.pack(side="left", fill="x", expand=True, padx=6)
        self.slider_ctrl.bind("<ButtonRelease-1>", self._on_slider_release)

        # 4. Consola de Telemetría en Tiempo Real
        log_card = ctk.CTkFrame(right_f, fg_color="#040914", border_width=1, border_color="#14284b")
        log_card.grid(row=3, column=0, sticky="nsew", padx=12, pady=(6, 12))
        log_card.grid_columnconfigure(0, weight=1)
        log_card.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            log_card,
            text="📡 TELEMETRÍA FÍSICA EN TIEMPO REAL (<50 ms)",
            font=("Segoe UI", 10, "bold"),
            text_color="#7f8fa6",
        ).grid(row=0, column=0, sticky="w", padx=10, pady=(6, 0))

        self.txt_telemetry = ctk.CTkTextbox(
            log_card, font=("Consolas", 10), text_color="#00ffcc", fg_color="transparent"
        )
        self.txt_telemetry.grid(row=1, column=0, sticky="nsew", padx=6, pady=6)
        self.txt_telemetry.configure(state="disabled")

        for line in self.hw.telemetry_log[-30:]:
            self._append_log_ui(line)

        self.hw.add_listener(self._on_hardware_event)
        self.select_module("helmet")
        self._animate_hud()

    # ---------------- Interacción y Sincronización ----------------

    def _on_hardware_event(self, event):
        if not self.active:
            return
        etype = event.get("type")
        if etype == "log":
            self.after(0, lambda ln=event.get("line", ""): self._append_log_ui(ln))
        else:
            self.after(0, self._refresh_selected_live_status)

    def _append_log_ui(self, line: str):
        if not line or not self.winfo_exists():
            return
        self.txt_telemetry.configure(state="normal")
        self.txt_telemetry.insert("end", line + "\n")
        self.txt_telemetry.see("end")
        self.txt_telemetry.configure(state="disabled")

    def select_module(self, module_id: str):
        if module_id not in self.hw.modules:
            return
        self.selected_module = module_id
        for mid, btn in self._mod_btns.items():
            btn.configure(
                fg_color="#00a8ff" if mid == module_id else "#162447",
                text_color="#030712" if mid == module_id else "#ffffff",
            )

        mod = self.hw.modules[module_id]
        self.lbl_mod_title.configure(text=f"SUBSISTEMA: {mod['name'].upper()}")
        tr = mod.get("transport", "sim")
        if tr in self.opt_transport._values:
            self.opt_transport.set(tr)
        else:
            self.opt_transport.set("sim")

        self.ent_endpoint.delete(0, "end")
        self.ent_endpoint.insert(0, mod.get("endpoint", ""))

        self.ent_min_ang.delete(0, "end")
        self.ent_min_ang.insert(0, str(mod.get("min_angle", 0)))

        self.ent_max_ang.delete(0, "end")
        self.ent_max_ang.insert(0, str(mod.get("max_angle", 180)))

        lo = float(mod.get("min_angle", 0))
        hi = float(max(lo + 1, mod.get("max_angle", 180)))
        self.slider_ctrl.configure(from_=lo, to=hi)

        self._rebuild_quick_buttons(module_id)
        self._refresh_selected_live_status()

    def _rebuild_quick_buttons(self, module_id: str):
        for w in self.quick_btns_frame.winfo_children():
            w.destroy()

        presets = {
            "helmet": [
                ("Abrir Máscara", "open", None),
                ("Cerrar Máscara", "close", None),
                ("Ojos Cian", "cyan", None),
                ("Ojos Combate", "combat_red", None),
            ],
            "arc_reactor": [
                ("Encender 75%", "steady", 75),
                ("Modo Pulso", "pulse", 85),
                ("Overdrive 100%", "overdrive", 100),
                ("Apagar", "off", 0),
            ],
            "right_arm": [
                ("Abrir Guante", "open", None),
                ("Cerrar Guante", "close", None),
                ("Cargar Repulsor", "repulsor", 90),
                ("Descargar", "repulsor", 0),
            ],
            "left_arm": [
                ("Abrir Guante", "open", None),
                ("Cerrar Guante", "close", None),
                ("Cargar Repulsor", "repulsor", 90),
                ("Escudo Activo", "shield", None),
            ],
            "back_flaps": [
                ("Desplegar Flaps", "deploy", None),
                ("Modo Auto", "auto", None),
                ("Retraer Flaps", "retract", None),
            ],
            "boots": [
                ("Hover 35%", "hover", 35),
                ("Propulsión 75%", "thrust", 75),
                ("Apagar Botas", "off", 0),
            ],
            "dum_e": [
                ("👋 Saludar", "wave", None),
                ("✊ Cerrar Pinza", "grab", None),
                ("🖐️ Abrir Pinza", "release", None),
                ("🏠 Reposo", "home", None),
            ],
            "printer_3d": [
                ("📊 Consultar Estado", "status", None),
                ("🔥 Precalentar 205°", "preheat", 205),
                ("⏸️ Pausar", "pause", None),
                ("▶️ Reanudar", "resume", None),
            ],
        }
        actions = presets.get(module_id, [])
        for idx, (txt, act, val) in enumerate(actions):
            self.quick_btns_frame.grid_columnconfigure(idx, weight=1)
            ctk.CTkButton(
                self.quick_btns_frame,
                text=txt,
                font=("Segoe UI", 10, "bold"),
                height=28,
                fg_color="#162447",
                hover_color="#00a8ff",
                command=lambda m=module_id, a=act, v=val: self._exec_hw(m, a, v),
            ).grid(row=0, column=idx, sticky="ew", padx=3, pady=2)

    def _refresh_selected_live_status(self):
        if not self.winfo_exists():
            return
        mid = self.selected_module
        self.lbl_live_state.configure(text=self.hw.format_single_status(mid))
        st = self.hw.modules[mid]["state"]
        cur_v = (
            st.get("servo_angle")
            if "servo_angle" in st
            else st.get("output_pct")
            if "output_pct" in st
            else st.get("repulsor_pct")
            if "repulsor_pct" in st
            else st.get("thrust_pct")
            if "thrust_pct" in st
            else st.get("base_angle")
            if "base_angle" in st
            else st.get("nozzle_temp", 0)
        )
        try:
            self.slider_ctrl.set(float(cur_v))
            self.lbl_slider_val.configure(text=f"{int(round(float(cur_v)))}")
        except Exception:
            pass

    def _on_slider_drag(self, val):
        self.lbl_slider_val.configure(text=f"{int(round(float(val)))}")

    def _on_slider_release(self, _event):
        val = int(round(float(self.slider_ctrl.get())))
        mid = self.selected_module
        act_map = {
            "helmet": "angle",
            "arc_reactor": "steady",
            "right_arm": "repulsor",
            "left_arm": "repulsor",
            "back_flaps": "angle",
            "boots": "thrust",
            "dum_e": "assist",
            "printer_3d": "preheat",
        }
        self._exec_hw(mid, act_map.get(mid, "angle"), val)

    def _exec_hw(self, module_id: str, action: str, value=None):
        threading.Thread(
            target=lambda: self.hw.execute_command(module_id, action, value),
            daemon=True,
        ).start()

    def _trigger_protocol(self, proto_id: str):
        threading.Thread(
            target=lambda: self.hw.run_protocol(proto_id),
            daemon=True,
        ).start()

    def _detect_com_ports(self):
        ports = self.hw.list_serial_ports()
        if ports:
            self.ent_endpoint.delete(0, "end")
            self.ent_endpoint.insert(0, ports[0])
            self.opt_transport.set("serial")
            self._append_log_ui(f"Puertos USB Serial detectados: {', '.join(ports)}")
        else:
            self._append_log_ui("No se detectaron placas USB Serial conectadas actualmente (modo Simulador disponible).")

    def _save_and_ping_module(self):
        try:
            lo = int(self.ent_min_ang.get().strip() or "0")
            hi = int(self.ent_max_ang.get().strip() or "180")
        except ValueError:
            messagebox.showerror("Error", "Los ángulos mínimo y máximo deben ser números enteros.")
            return

        tr = self.opt_transport.get()
        ep = self.ent_endpoint.get().strip()

        def _worker():
            ok, msg = self.hw.update_module_config(self.selected_module, tr, ep, lo, hi)
            self.after(0, lambda: self.select_module(self.selected_module))
            if not ok and tr != "sim":
                self.after(0, lambda m=msg: messagebox.showwarning("Prueba de Enlace Físico", m))

        threading.Thread(target=_worker, daemon=True).start()

    # ---------------- Renderizado Holográfico HUD ----------------

    def _on_hud_click(self, event):
        for x1, y1, x2, y2, mid in self._hitboxes:
            if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                self.select_module(mid)
                break

    def _mod_colors(self, mid: str):
        mod = self.hw.modules[mid]
        is_sel = mid == self.selected_module
        if not mod.get("online", True):
            return "#ff4757", "#3b0d16"
        if mid == "helmet" and mod["state"].get("eyes_led") == "combat_red":
            return "#ff4757", ("#4a1020" if is_sel else "#260912")
        if mid == "arc_reactor" and mod["state"].get("led_mode") == "overdrive":
            return "#ff6b81", ("#4a1020" if is_sel else "#260912")
        outline = "#00ffcc" if is_sel else ("#00e5ff" if mod["transport"] == "sim" else "#2ed573")
        fill = "#11324d" if is_sel else "#081a2e"
        return outline, fill

    def _animate_hud(self):
        if not self.active or not self.winfo_exists():
            return
        try:
            c = self.canvas_hud
            c.delete("all")
            w = c.winfo_width()
            h = c.winfo_height()
            if w <= 20 or h <= 20:
                self.after(80, self._animate_hud)
                return

            self.pulse_phase = (self.pulse_phase + 0.12) % (2 * math.pi)
            cx = w * 0.5
            cy = h * 0.50
            sc = min(w / 420.0, h / 470.0)

            # Cuadrícula técnica Stark
            step_g = max(28, int(36 * sc))
            for gx in range(0, w, step_g):
                c.create_line(gx, 0, gx, h, fill="#081326")
            for gy in range(0, h, step_g):
                c.create_line(0, gy, w, gy, fill="#081326")

            self._hitboxes = []

            def reg_box(x1, y1, x2, y2, mid):
                self._hitboxes.append((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2), mid))

            # 1. FLAPS DORSALES (detrás de hombros)
            fl_out, fl_fill = self._mod_colors("back_flaps")
            fl_st = self.hw.modules["back_flaps"]["state"]
            wing_ext = 18 * sc if fl_st.get("flaps") == "deployed" else (8 * sc if fl_st.get("flaps") == "auto" else 0)
            c.create_polygon(
                cx - 72 * sc - wing_ext, cy - 118 * sc - wing_ext * 0.5,
                cx - 32 * sc, cy - 108 * sc,
                cx - 42 * sc, cy - 62 * sc,
                outline=fl_out, fill=fl_fill, width=2
            )
            c.create_polygon(
                cx + 72 * sc + wing_ext, cy - 118 * sc - wing_ext * 0.5,
                cx + 32 * sc, cy - 108 * sc,
                cx + 42 * sc, cy - 62 * sc,
                outline=fl_out, fill=fl_fill, width=2
            )
            reg_box(cx - 95 * sc, cy - 130 * sc, cx + 95 * sc, cy - 95 * sc, "back_flaps")

            # 2. TORSO Y REACTOR ARC
            ar_out, ar_fill = self._mod_colors("arc_reactor")
            c.create_polygon(
                cx - 58 * sc, cy - 96 * sc,
                cx + 58 * sc, cy - 96 * sc,
                cx + 46 * sc, cy + 20 * sc,
                cx, cy + 44 * sc,
                cx - 46 * sc, cy + 20 * sc,
                outline=ar_out, fill=ar_fill, width=2
            )
            ar_pct = self.hw.modules["arc_reactor"]["state"].get("output_pct", 0)
            pulse_r = (17 + math.sin(self.pulse_phase * 2) * 3.0) * sc if ar_pct > 0 else 14 * sc
            core_col = "#ff4757" if self.hw.modules["arc_reactor"]["state"].get("led_mode") == "overdrive" else (
                "#00ffff" if ar_pct > 0 else "#2f3640"
            )
            ry = cy - 48 * sc
            c.create_oval(cx - pulse_r, ry - pulse_r, cx + pulse_r, ry + pulse_r, outline=core_col, width=2)
            c.create_oval(cx - 10 * sc, ry - 10 * sc, cx + 10 * sc, ry + 10 * sc, fill=core_col, outline="#ffffff")
            c.create_text(cx, ry + 28 * sc, text=f"ARC {ar_pct}%", fill=core_col, font=("Consolas", 9, "bold"))
            reg_box(cx - 55 * sc, cy - 92 * sc, cx + 55 * sc, cy + 35 * sc, "arc_reactor")

            # 3. CASCO MARK
            hm_out, hm_fill = self._mod_colors("helmet")
            hm_st = self.hw.modules["helmet"]["state"]
            hy = cy - 148 * sc
            mask_shift = -12 * sc if hm_st.get("mask") == "open" else 0
            c.create_oval(
                cx - 32 * sc, hy - 38 * sc, cx + 32 * sc, hy + 34 * sc,
                outline=hm_out, fill=hm_fill, width=2
            )
            eye_map = {"cyan": "#00ffff", "combat_red": "#ff3838", "gold": "#fbc531", "off": "#2f3640"}
            eye_c = eye_map.get(hm_st.get("eyes_led", "cyan"), "#00ffff")
            c.create_line(cx - 18 * sc, hy - 4 * sc + mask_shift, cx - 5 * sc, hy - 1 * sc + mask_shift, fill=eye_c, width=3)
            c.create_line(cx + 5 * sc, hy - 1 * sc + mask_shift, cx + 18 * sc, hy - 4 * sc + mask_shift, fill=eye_c, width=3)
            c.create_text(
                cx, hy - 50 * sc,
                text=f"CASCO: {'ABIERTO' if hm_st.get('mask') == 'open' else 'SELLADO'} ({hm_st.get('servo_angle', 0)}°)",
                fill=hm_out, font=("Consolas", 9, "bold")
            )
            reg_box(cx - 40 * sc, hy - 46 * sc, cx + 40 * sc, hy + 36 * sc, "helmet")

            # 4. BRAZO DERECHO (izquierda del visor frontal) & BRAZO IZQUIERDO (derecha del visor)
            ra_out, ra_fill = self._mod_colors("right_arm")
            ra_rep = self.hw.modules["right_arm"]["state"].get("repulsor_pct", 0)
            c.create_polygon(
                cx - 66 * sc, cy - 92 * sc, cx - 94 * sc, cy - 82 * sc,
                cx - 112 * sc, cy + 28 * sc, cx - 84 * sc, cy + 32 * sc,
                outline=ra_out, fill=ra_fill, width=2
            )
            rp_col = "#00ffff" if ra_rep > 0 else "#2f3640"
            c.create_oval(cx - 106 * sc, cy + 34 * sc, cx - 86 * sc, cy + 54 * sc, fill=rp_col, outline=ra_out, width=2)
            c.create_text(cx - 102 * sc, cy + 66 * sc, text=f"R-REP {ra_rep}%", fill=ra_out, font=("Consolas", 8, "bold"))
            reg_box(cx - 120 * sc, cy - 92 * sc, cx - 64 * sc, cy + 62 * sc, "right_arm")

            la_out, la_fill = self._mod_colors("left_arm")
            la_rep = self.hw.modules["left_arm"]["state"].get("repulsor_pct", 0)
            c.create_polygon(
                cx + 66 * sc, cy - 92 * sc, cx + 94 * sc, cy - 82 * sc,
                cx + 112 * sc, cy + 28 * sc, cx + 84 * sc, cy + 32 * sc,
                outline=la_out, fill=la_fill, width=2
            )
            lp_col = "#00ffff" if la_rep > 0 else "#2f3640"
            c.create_oval(cx + 86 * sc, cy + 34 * sc, cx + 106 * sc, cy + 54 * sc, fill=lp_col, outline=la_out, width=2)
            c.create_text(cx + 102 * sc, cy + 66 * sc, text=f"L-REP {la_rep}%", fill=la_out, font=("Consolas", 8, "bold"))
            reg_box(cx + 64 * sc, cy - 92 * sc, cx + 120 * sc, cy + 62 * sc, "left_arm")

            # 5. PIERNAS Y BOTAS PROPULSORAS
            bt_out, bt_fill = self._mod_colors("boots")
            thrust = self.hw.modules["boots"]["state"].get("thrust_pct", 0)
            for sign in (-1, 1):
                c.create_rectangle(
                    cx + sign * 14 * sc, cy + 46 * sc,
                    cx + sign * 44 * sc, cy + 162 * sc,
                    outline=bt_out, fill=bt_fill, width=2
                )
                if thrust > 0:
                    flame_h = (12 + (thrust / 100.0) * 28 + math.sin(self.pulse_phase * 4) * 4) * sc
                    bx = cx + sign * 29 * sc
                    c.create_polygon(
                        bx - 12 * sc, cy + 164 * sc,
                        bx + 12 * sc, cy + 164 * sc,
                        bx, cy + 164 * sc + flame_h,
                        fill="#00e5ff", outline="#fbc531"
                    )
            c.create_text(cx, cy + 180 * sc, text=f"PROPULSORES: {thrust}%", fill=bt_out, font=("Consolas", 9, "bold"))
            reg_box(cx - 52 * sc, cy + 46 * sc, cx + 52 * sc, cy + 190 * sc, "boots")

            # 6. NODO ROBÓTICO AUXILIAR: DUM-E
            de_out, de_fill = self._mod_colors("dum_e")
            de_st = self.hw.modules["dum_e"]["state"]
            c.create_rectangle(12, h - 68, 162, h - 12, outline=de_out, fill=de_fill, width=2)
            c.create_text(
                87, h - 40,
                text=f"🤖 DUM-E\n{de_st.get('mode','idle').upper()} | {de_st.get('gripper','open')}",
                fill="#ffffff", font=("Consolas", 9, "bold"), justify="center"
            )
            reg_box(12, h - 68, 162, h - 12, "dum_e")

        except Exception:
            pass

        self.after(65, self._animate_hud)

    def destroy(self):
        self.active = False
        try:
            self.hw.remove_listener(self._on_hardware_event)
        except Exception:
            pass
        super().destroy()


class AppConfigWindow(ctk.CTkToplevel):
    def __init__(self, parent, app_index):
        super().__init__(parent)
        self.parent = parent
        self.app_index = app_index

        self.title("Configuración de Aplicación")
        self.geometry("500x475")
        self.resizable(False, False)

        self.transient(parent)
        self.grab_set()

        self.app = self.parent.config["apps"][self.app_index]
        self.app_name = self.app.get("name", "")
        self.app_path = self.app.get("path", "")
        self.app_type = self.app.get("type", "Programa externo")
        self.app_id = self.app.get("id")
        self.app_instructions = self.app.get("instructions", "")

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        main_f = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541")
        main_f.grid(row=0, column=0, sticky="nsew", padx=15, pady=15)

        lbl_title = ctk.CTkLabel(
            main_f, text=f"CONFIGURACIÓN: {self.app_name.upper()}", font=("Segoe UI", 13, "bold"), text_color="#00e5ff"
        )
        lbl_title.pack(anchor="w", padx=20, pady=(15, 8))

        lbl_name = ctk.CTkLabel(main_f, text="Nombre de la Aplicación:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_name.pack(anchor="w", padx=20, pady=(3, 2))

        self.ent_name = ctk.CTkEntry(main_f, placeholder_text="Nombre...", width=430)
        self.ent_name.pack(anchor="w", padx=20, pady=(0, 6))
        self.ent_name.insert(0, self.app_name)

        lbl_type = ctk.CTkLabel(main_f, text="Tipo de Aplicación:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_type.pack(anchor="w", padx=20, pady=(3, 2))

        type_choices = ["API", "App nativo", "Programa externo", "Script"] if self.app_id else ["Programa externo", "Script", "API"]
        self.opt_type = ctk.CTkOptionMenu(
            main_f,
            values=type_choices,
            width=250,
            fg_color="#1c2541",
            button_color="#00e5ff",
            button_hover_color="#00a8ff",
        )
        self.opt_type.pack(anchor="w", padx=20, pady=(0, 6))
        if self.app_type in type_choices:
            self.opt_type.set(self.app_type)
        else:
            self.opt_type.set("Programa externo")

        lbl_path = ctk.CTkLabel(main_f, text="Ruta o Ejecutable del Sistema / Script:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_path.pack(anchor="w", padx=20, pady=(3, 2))

        path_frame = ctk.CTkFrame(main_f, fg_color="transparent")
        path_frame.pack(fill="x", padx=20, pady=(0, 8))

        self.ent_path = ctk.CTkEntry(path_frame, placeholder_text="Ruta...", width=325)
        self.ent_path.pack(side="left")
        self.ent_path.insert(0, self.app_path)

        def browse_path():
            p = filedialog.askopenfilename(
                title="Seleccionar Ejecutable o Script",
                filetypes=[
                    ("Ejecutables y Scripts", "*.exe;*.py;*.pyw;*.bat;*.cmd;*.ps1"),
                    ("Scripts de Python (*.py, *.pyw)", "*.py;*.pyw"),
                    ("Archivos Batch (*.bat, *.cmd)", "*.bat;*.cmd"),
                    ("Scripts de PowerShell (*.ps1)", "*.ps1"),
                    ("Ejecutables (*.exe)", "*.exe"),
                    ("Todos los archivos", "*.*"),
                ],
            )
            if p:
                self.ent_path.delete(0, "end")
                self.ent_path.insert(0, p)
                if p.lower().endswith((".py", ".pyw", ".bat", ".cmd", ".ps1")):
                    self.opt_type.set("Script")

        btn_browse = ctk.CTkButton(
            path_frame,
            text="Examinar",
            font=("Segoe UI", 10),
            fg_color="#1c2541",
            hover_color="#3a0ca3",
            text_color="#ffffff",
            width=90,
            command=browse_path,
        )
        btn_browse.pack(side="right")

        ctk.CTkLabel(
            main_f,
            text="Instrucciones de uso para J.A.R.V.I.S. (opcional — atajos, flujo o botones):",
            font=("Segoe UI", 11),
            text_color="#a5b1c2",
        ).pack(anchor="w", padx=20, pady=(2, 2))

        self.txt_instructions = ctk.CTkTextbox(
            main_f, height=78, width=430, fg_color="#080c16", border_width=1, border_color="#1c2541", font=("Segoe UI", 11)
        )
        self.txt_instructions.pack(anchor="w", padx=20, pady=(0, 12))
        if self.app_instructions:
            self.txt_instructions.insert("1.0", self.app_instructions)

        if self.app_id:
            self.ent_name.configure(state="disabled")
            self.opt_type.configure(state="disabled")
            self.ent_path.configure(state="disabled")
            btn_browse.configure(state="disabled")

        btn_frame = ctk.CTkFrame(main_f, fg_color="transparent")
        btn_frame.pack(fill="x", padx=20, pady=(4, 10))

        ctk.CTkButton(
            btn_frame,
            text="Guardar",
            font=("Segoe UI", 11, "bold"),
            fg_color="#2ed573",
            hover_color="#26af5f",
            text_color="#0a0f1d",
            width=125,
            command=self.save_changes,
        ).pack(side="left", padx=(0, 5))

        ctk.CTkButton(
            btn_frame,
            text="Cancelar",
            font=("Segoe UI", 11, "bold"),
            fg_color="#718093",
            hover_color="#57606f",
            text_color="#ffffff",
            width=125,
            command=self.destroy,
        ).pack(side="left", padx=5)

        btn_del = ctk.CTkButton(
            btn_frame,
            text="Eliminar",
            font=("Segoe UI", 11, "bold"),
            fg_color="#ff4757",
            hover_color="#ff6b81",
            text_color="#ffffff",
            width=125,
            command=self.delete_app,
        )
        btn_del.pack(side="right")
        if self.app_id:
            btn_del.configure(state="disabled")

    def save_changes(self):
        new_name = self.ent_name.get().strip() if not self.app_id else self.app_name
        new_path = self.ent_path.get().strip() if not self.app_id else self.app_path
        new_type = self.opt_type.get() if not self.app_id else self.app_type
        new_instr = self.txt_instructions.get("1.0", "end").strip()

        if not new_name:
            messagebox.showerror("Error", "El nombre de la aplicación no puede estar vacío.")
            return

        apps = self.parent.config.get("apps", [])
        for i, app in enumerate(apps):
            if i != self.app_index and app.get("name", "").lower() == new_name.lower():
                messagebox.showerror("Error", f"Ya existe otra aplicación registrada con el nombre '{new_name}'.")
                return

        apps[self.app_index]["name"] = new_name
        apps[self.app_index]["path"] = new_path
        apps[self.app_index]["type"] = new_type
        apps[self.app_index]["instructions"] = new_instr

        self.parent.config["apps"] = apps
        save_config(self.parent.config)

        self.parent.refresh_apps_list()
        self.parent.init_ai_client()
        self.parent.console_log(f"Aplicación editada: {new_name} [{new_type}]")
        self.destroy()

    def delete_app(self):
        if self.app_id:
            messagebox.showerror("Error", f"La aplicación nativa '{self.app_name}' no puede ser eliminada.")
            return

        if not messagebox.askyesno("Eliminar Aplicación", f"¿Desea eliminar la aplicación '{self.app_name}' de la consola?"):
            return

        apps = self.parent.config.get("apps", [])
        apps.pop(self.app_index)
        self.parent.config["apps"] = apps
        save_config(self.parent.config)

        self.parent.refresh_apps_list()
        self.parent.init_ai_client()
        self.parent.console_log(f"Aplicación eliminada: {self.app_name}")
        self.destroy()


class AddAppWindow(ctk.CTkToplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.title("Registrar Nueva Aplicación Externa o Script")
        self.geometry("500x475")
        self.resizable(False, False)

        self.transient(parent)
        self.grab_set()

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        main_f = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541")
        main_f.grid(row=0, column=0, sticky="nsew", padx=15, pady=15)

        lbl_title = ctk.CTkLabel(
            main_f, text="REGISTRAR APLICACIÓN EXTERNA / SCRIPT", font=("Segoe UI", 13, "bold"), text_color="#00e5ff"
        )
        lbl_title.pack(anchor="w", padx=20, pady=(15, 8))

        lbl_name = ctk.CTkLabel(main_f, text="Nombre de la Aplicación:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_name.pack(anchor="w", padx=20, pady=(3, 2))

        self.ent_name = ctk.CTkEntry(main_f, placeholder_text="Ej. Spotify, VS Code, Blender...", width=430)
        self.ent_name.pack(anchor="w", padx=20, pady=(0, 6))

        lbl_type = ctk.CTkLabel(main_f, text="Tipo de Aplicación:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_type.pack(anchor="w", padx=20, pady=(3, 2))

        self.opt_type = ctk.CTkOptionMenu(
            main_f,
            values=["Programa externo", "Script", "API"],
            width=250,
            fg_color="#1c2541",
            button_color="#00e5ff",
            button_hover_color="#00a8ff",
        )
        self.opt_type.set("Programa externo")
        self.opt_type.pack(anchor="w", padx=20, pady=(0, 6))

        lbl_path = ctk.CTkLabel(main_f, text="Ruta o Ejecutable del Sistema / Script:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_path.pack(anchor="w", padx=20, pady=(3, 2))

        path_frame = ctk.CTkFrame(main_f, fg_color="transparent")
        path_frame.pack(fill="x", padx=20, pady=(0, 8))

        self.ent_path = ctk.CTkEntry(path_frame, placeholder_text="C:\\Ruta\\al\\programa.exe o script.py", width=325)
        self.ent_path.pack(side="left")

        def browse_path():
            p = filedialog.askopenfilename(
                title="Seleccionar Ejecutable o Script",
                filetypes=[
                    ("Ejecutables y Scripts", "*.exe;*.py;*.pyw;*.bat;*.cmd;*.ps1"),
                    ("Scripts de Python (*.py, *.pyw)", "*.py;*.pyw"),
                    ("Archivos Batch (*.bat, *.cmd)", "*.bat;*.cmd"),
                    ("Scripts de PowerShell (*.ps1)", "*.ps1"),
                    ("Ejecutables (*.exe)", "*.exe"),
                    ("Todos los archivos", "*.*"),
                ],
            )
            if p:
                self.ent_path.delete(0, "end")
                self.ent_path.insert(0, p)
                if p.lower().endswith((".py", ".pyw", ".bat", ".cmd", ".ps1")):
                    self.opt_type.set("Script")

        ctk.CTkButton(
            path_frame,
            text="Examinar",
            font=("Segoe UI", 10),
            fg_color="#1c2541",
            hover_color="#3a0ca3",
            text_color="#ffffff",
            width=90,
            command=browse_path,
        ).pack(side="right")

        ctk.CTkLabel(
            main_f,
            text="Instrucciones de uso para J.A.R.V.I.S. (opcional — cómo manejar este programa):",
            font=("Segoe UI", 11),
            text_color="#a5b1c2",
        ).pack(anchor="w", padx=20, pady=(2, 2))

        self.txt_instructions = ctk.CTkTextbox(
            main_f, height=78, width=430, fg_color="#080c16", border_width=1, border_color="#1c2541", font=("Segoe UI", 11)
        )
        self.txt_instructions.pack(anchor="w", padx=20, pady=(0, 12))

        btn_frame = ctk.CTkFrame(main_f, fg_color="transparent")
        btn_frame.pack(fill="x", padx=20, pady=(4, 10))

        ctk.CTkButton(
            btn_frame,
            text="Registrar",
            font=("Segoe UI", 11, "bold"),
            fg_color="#2ed573",
            hover_color="#26af5f",
            text_color="#0a0f1d",
            width=195,
            command=self.add_app,
        ).pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            btn_frame,
            text="Cancelar",
            font=("Segoe UI", 11, "bold"),
            fg_color="#718093",
            hover_color="#57606f",
            text_color="#ffffff",
            width=195,
            command=self.destroy,
        ).pack(side="right")

    def add_app(self):
        name = self.ent_name.get().strip()
        app_type = self.opt_type.get()
        path = self.ent_path.get().strip()
        instructions = self.txt_instructions.get("1.0", "end").strip()

        if not name:
            messagebox.showerror("Error", "El nombre de la aplicación no puede estar vacío.")
            return

        apps = self.parent.config.get("apps", [])
        for app in apps:
            if app.get("name", "").lower() == name.lower():
                messagebox.showerror("Error", f"Ya existe una aplicación registrada con el nombre '{name}'.")
                return

        entry = {"name": name, "path": path, "type": app_type}
        if instructions:
            entry["instructions"] = instructions
        apps.append(entry)
        self.parent.config["apps"] = apps
        save_config(self.parent.config)
        self.parent.refresh_apps_list()
        self.parent.init_ai_client()
        self.parent.console_log(f"Nueva aplicación registrada: '{name}' [{app_type}]")
        self.destroy()


class AddScheduleWindow(ctk.CTkToplevel):
    """Modal Stark para crear manualmente Temporizadores, Recordatorios, Alarmas o Rutinas IA."""

    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.title("Nueva Programación — J.A.R.V.I.S.")
        self.geometry("520x510")
        self.minsize(460, 470)
        self.configure(fg_color="#0a0f1d")
        self.transient(parent)
        self.grab_set()

        ctk.CTkLabel(
            self,
            text="⏰ NUEVA PROGRAMACIÓN STARK",
            font=("Segoe UI", 16, "bold"),
            text_color="#00e5ff"
        ).pack(anchor="w", padx=22, pady=(18, 10))

        ctk.CTkLabel(self, text="Tipo de programación:", font=("Segoe UI", 12, "bold"), text_color="#a5b1c2").pack(anchor="w", padx=22, pady=(4, 2))
        self.seg_type = ctk.CTkSegmentedButton(
            self,
            values=["⏳ Temporizador", "🔔 Recordatorio", "⏰ Alarma", "🤖 Rutina IA"],
            selected_color="#00a8ff",
            command=self._on_type_change
        )
        self.seg_type.set("⏳ Temporizador")
        self.seg_type.pack(fill="x", padx=22, pady=(0, 10))

        ctk.CTkLabel(self, text="Título / Mensaje de aviso:", font=("Segoe UI", 12, "bold"), text_color="#a5b1c2").pack(anchor="w", padx=22, pady=(2, 2))
        self.ent_title = ctk.CTkEntry(
            self,
            placeholder_text="Ej: Revisar la entrega / Rutina matutina de música",
            fg_color="#080c16",
            border_color="#1b2538",
            height=34
        )
        self.ent_title.pack(fill="x", padx=22, pady=(0, 10))

        # Timing frame (switches between delay minutes vs HH:MM + repeat)
        self.time_box = ctk.CTkFrame(self, fg_color="#0e1726", border_width=1, border_color="#1b2538", corner_radius=8)
        self.time_box.pack(fill="x", padx=22, pady=(0, 10))

        self.row_delay = ctk.CTkFrame(self.time_box, fg_color="transparent")
        ctk.CTkLabel(self.row_delay, text="En cuántos minutos:", font=("Segoe UI", 12), text_color="#ecf0f1").pack(side="left", padx=(12, 8), pady=10)
        self.ent_minutes = ctk.CTkEntry(self.row_delay, width=90, fg_color="#080c16", border_color="#1b2538")
        self.ent_minutes.insert(0, "15")
        self.ent_minutes.pack(side="left", pady=10)
        ctk.CTkLabel(self.row_delay, text="min (admite decimales, ej. 0.5 = 30s)", font=("Segoe UI", 10), text_color="#57606f").pack(side="left", padx=8)

        self.row_clock = ctk.CTkFrame(self.time_box, fg_color="transparent")
        ctk.CTkLabel(self.row_clock, text="Hora (24h HH:MM):", font=("Segoe UI", 12), text_color="#ecf0f1").pack(side="left", padx=(12, 8), pady=10)
        self.ent_hhmm = ctk.CTkEntry(self.row_clock, width=90, placeholder_text="08:00", fg_color="#080c16", border_color="#1b2538")
        self.ent_hhmm.insert(0, "08:00")
        self.ent_hhmm.pack(side="left", pady=10)

        ctk.CTkLabel(self.row_clock, text="Repetir:", font=("Segoe UI", 12), text_color="#ecf0f1").pack(side="left", padx=(14, 6), pady=10)
        self.opt_repeat = ctk.CTkOptionMenu(
            self.row_clock,
            values=["Una vez", "Todos los días", "Lunes a Viernes", "Fines de semana"],
            width=145
        )
        self.opt_repeat.set("Todos los días")
        self.opt_repeat.pack(side="left", padx=(0, 10), pady=10)

        # Optional autonomous AI command box
        ctk.CTkLabel(
            self,
            text="Acción automática de J.A.R.V.I.S. al activarse (opcional, para Rutinas IA):",
            font=("Segoe UI", 11, "bold"),
            text_color="#a5b1c2"
        ).pack(anchor="w", padx=22, pady=(2, 2))
        self.txt_ai_cmd = ctk.CTkTextbox(self, height=78, fg_color="#080c16", border_width=1, border_color="#1b2538", font=("Segoe UI", 12))
        self.txt_ai_cmd.pack(fill="x", padx=22, pady=(0, 14))

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.pack(fill="x", padx=22, pady=(4, 14))
        ctk.CTkButton(
            btn_row,
            text="GUARDAR PROGRAMACIÓN",
            fg_color="#00a8ff",
            hover_color="#00c0ff",
            font=("Segoe UI", 12, "bold"),
            height=38,
            command=self._save
        ).pack(side="right")
        ctk.CTkButton(
            btn_row,
            text="Cancelar",
            fg_color="#1e272e",
            hover_color="#2f3640",
            width=95,
            height=38,
            command=self.destroy
        ).pack(side="right", padx=(0, 8))

        self._on_type_change("⏳ Temporizador")

    def _on_type_change(self, val):
        self.row_delay.pack_forget()
        self.row_clock.pack_forget()
        if "Temporizador" in val:
            self.row_delay.pack(fill="x")
        else:
            self.row_clock.pack(fill="x")
            if "Recordatorio" in val:
                self.opt_repeat.set("Una vez")
            else:
                self.opt_repeat.set("Todos los días")

    def _save(self):
        sel = self.seg_type.get()
        title = self.ent_title.get().strip()
        ai_cmd = self.txt_ai_cmd.get("1.0", "end").strip()
        if not title:
            title = ai_cmd[:60] if ai_cmd else "Aviso de J.A.R.V.I.S."

        rep_map = {
            "Una vez": "once",
            "Todos los días": "daily",
            "Lunes a Viernes": "weekdays",
            "Fines de semana": "weekends",
        }
        if "Temporizador" in sel:
            try:
                mins = float(self.ent_minutes.get().strip().replace(",", "."))
                if mins <= 0:
                    raise ValueError()
            except Exception:
                messagebox.showerror("Valor inválido", "Ingrese un número de minutos mayor a 0.")
                return
            self.parent.schedule_manager.add_schedule(
                title=title,
                schedule_type="routine" if ai_cmd else "timer",
                delay_minutes=mins,
                repeat="once",
                ai_action_prompt=ai_cmd
            )
        else:
            hhmm = ScheduleManager._normalize_hhmm(self.ent_hhmm.get())
            if not hhmm:
                messagebox.showerror("Hora inválida", "Ingrese la hora en formato HH:MM (ej. 08:00 o 18:30).")
                return
            stype = "routine" if ("Rutina" in sel or ai_cmd) else ("alarm" if "Alarma" in sel else "reminder")
            self.parent.schedule_manager.add_schedule(
                title=title,
                schedule_type=stype,
                time_hhmm=hhmm,
                repeat=rep_map.get(self.opt_repeat.get(), "once"),
                ai_action_prompt=ai_cmd
            )

        self.parent.refresh_schedules_list()
        self.parent.show_toast("Programación guardada")
        self.destroy()


class RemindersWindow(ctk.CTkToplevel):
    """
    Aplicación nativa 'Recordatorios' (ubicada en la pestaña 🚀 Apps).
    Gestiona temporizadores en vivo, recordatorios, alarmas y rutinas autónomas de IA.
    """

    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.title("Recordatorios, Alarmas y Rutinas IA — J.A.R.V.I.S.")
        self.geometry("820x560")
        self.minsize(560, 420)
        self.resizable(True, True)
        self.lift()
        self.after(80, self.focus_force)

        self.active = True
        self._countdown_labels = []

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=0)
        self.grid_rowconfigure(1, weight=0)
        self.grid_rowconfigure(2, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 8))
        header.grid_columnconfigure(0, weight=1)

        title_col = ctk.CTkFrame(header, fg_color="transparent")
        title_col.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            title_col,
            text="⏰ RECORDATORIOS, ALARMAS Y RUTINAS IA",
            font=("Segoe UI", 17, "bold"),
            text_color="#00e5ff",
        ).pack(anchor="w")
        ctk.CTkLabel(
            title_col,
            text="Temporizadores en vivo, avisos y órdenes que J.A.R.V.I.S. ejecuta automáticamente.",
            font=("Segoe UI", 11),
            text_color="#7f8fa6",
        ).pack(anchor="w")

        ctk.CTkButton(
            header,
            text="+ Nueva Programación",
            font=("Segoe UI", 12, "bold"),
            fg_color="#00a8ff",
            hover_color="#00c0ff",
            height=34,
            command=lambda: AddScheduleWindow(self.parent),
        ).grid(row=0, column=1, sticky="e", padx=(10, 0))

        tip_box = ctk.CTkFrame(self, fg_color="#091428", border_width=1, border_color="#1b2538", corner_radius=8)
        tip_box.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 8))
        ctk.CTkLabel(
            tip_box,
            text='💡 También por voz o chat: "Jarvis, avísame en 15 minutos que revise la impresión" o "Todos los días a las 8 am activa el Protocolo Buenos Días".',
            font=("Segoe UI", 11),
            text_color="#a5b1c2",
            wraplength=740,
            justify="left",
        ).pack(anchor="w", padx=12, pady=7)

        self.schedules_scroll = ctk.CTkScrollableFrame(self, fg_color="#080c16", border_width=1, border_color="#1b2538")
        self.schedules_scroll.grid(row=2, column=0, sticky="nsew", padx=18, pady=(2, 16))
        self.schedules_scroll.grid_columnconfigure(0, weight=1)

        self.refresh_list()
        self._tick_countdowns()

    def refresh_list(self):
        if not self.active or not self.winfo_exists():
            return
        for w in self.schedules_scroll.winfo_children():
            w.destroy()
        self._countdown_labels = []

        items = self.parent.schedule_manager.list_all()
        if not items:
            ctk.CTkLabel(
                self.schedules_scroll,
                text="No hay recordatorios ni alarmas activas.\nPulsa '+ Nueva Programación' o pídeselo a J.A.R.V.I.S. en el chat.",
                font=("Segoe UI", 13),
                text_color="#57606f",
                justify="center",
            ).pack(pady=45)
            return

        badge_meta = {
            "timer": ("⏳ TEMPORIZADOR", "#00e5ff"),
            "reminder": ("🔔 RECORDATORIO", "#ffb300"),
            "alarm": ("⏰ ALARMA", "#ff6b81"),
            "routine": ("🤖 RUTINA IA", "#a55eea"),
        }

        items_sorted = sorted(items, key=lambda x: (0 if x.get("enabled", True) else 1))
        for item in items_sorted:
            sid = item["id"]
            stype = item.get("type", "reminder")
            badge_txt, badge_col = badge_meta.get(stype, ("🔔 AVISO", "#00e5ff"))
            is_enabled = bool(item.get("enabled", True))

            card = ctk.CTkFrame(
                self.schedules_scroll,
                fg_color="#0e1726" if is_enabled else "#0a0f1a",
                border_width=1,
                border_color=badge_col if is_enabled else "#1b2538",
                corner_radius=8,
            )
            card.pack(fill="x", padx=10, pady=5)
            card.grid_columnconfigure(0, weight=1)

            left = ctk.CTkFrame(card, fg_color="transparent")
            left.grid(row=0, column=0, sticky="ew", padx=14, pady=10)

            top_row = ctk.CTkFrame(left, fg_color="transparent")
            top_row.pack(fill="x")
            ctk.CTkLabel(top_row, text=badge_txt, font=("Segoe UI", 10, "bold"), text_color=badge_col).pack(side="left", padx=(0, 10))

            lbl_rem = ctk.CTkLabel(
                top_row,
                text=ScheduleManager.format_remaining(item),
                font=("Consolas", 11, "bold"),
                text_color="#2ed573" if is_enabled else "#57606f",
            )
            lbl_rem.pack(side="left")
            self._countdown_labels.append((sid, lbl_rem))

            ctk.CTkLabel(
                left,
                text=item.get("title", ""),
                font=("Segoe UI", 14, "bold"),
                text_color="#ffffff" if is_enabled else "#7f8fa6",
                anchor="w",
            ).pack(anchor="w", pady=(3, 1))

            if item.get("ai_action_prompt"):
                ctk.CTkLabel(
                    left,
                    text=f"⚡ Orden automática: {item['ai_action_prompt']}",
                    font=("Segoe UI", 11, "italic"),
                    text_color="#a5b1c2",
                    anchor="w",
                    wraplength=520,
                    justify="left",
                ).pack(anchor="w", pady=(1, 0))

            right = ctk.CTkFrame(card, fg_color="transparent")
            right.grid(row=0, column=1, sticky="e", padx=12, pady=10)

            sw = ctk.CTkSwitch(
                right,
                text="Activa" if is_enabled else "Pausa",
                font=("Segoe UI", 11),
                progress_color="#00e5ff",
                command=lambda i=sid: self._toggle(i),
            )
            if is_enabled:
                sw.select()
            else:
                sw.deselect()
            sw.pack(side="left", padx=(0, 10))

            ctk.CTkButton(
                right,
                text="🗑",
                width=34,
                height=30,
                fg_color="#e84118",
                hover_color="#c23616",
                command=lambda i=sid: self._delete(i),
            ).pack(side="left")

    def _toggle(self, sid):
        self.parent.schedule_manager.toggle_schedule(sid)
        self.refresh_list()

    def _delete(self, sid):
        self.parent.schedule_manager.delete_schedule(sid)
        self.refresh_list()

    def _tick_countdowns(self):
        if not self.active or not self.winfo_exists():
            return
        try:
            by_id = {s["id"]: s for s in self.parent.schedule_manager.list_all()}
            for sid, lbl in list(self._countdown_labels):
                if sid in by_id and lbl.winfo_exists():
                    lbl.configure(text=ScheduleManager.format_remaining(by_id[sid]))
        except Exception:
            pass
        self.after(1000, self._tick_countdowns)

    def destroy(self):
        self.active = False
        super().destroy()


class Printer3DWindow(ctk.CTkToplevel):
    """
    Ventana dedicada 'Impresora 3D — Taller Stark' (se abre al hacer clic en su cuadro en 📡 Dispositivos).
    Permite configurar Moonraker/Klipper, OctoPrint o Simulador y controlar la impresora en tiempo real.
    """

    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.hw: RealtimeHardwareController = parent.hardware_controller
        self.title("Impresora 3D — Taller Stark")
        self.geometry("620x460")
        self.minsize(520, 400)
        self.resizable(True, True)
        self.lift()
        self.after(80, self.focus_force)

        self.active = True
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)

        ctk.CTkLabel(
            self,
            text="🖨️ IMPRESORA 3D — CONEXIÓN Y CONTROL",
            font=("Segoe UI", 16, "bold"),
            text_color="#2ed573",
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 6))

        # Configuración de Enlace
        cfg_f = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541", corner_radius=8)
        cfg_f.grid(row=1, column=0, sticky="ew", padx=18, pady=6)
        cfg_f.grid_columnconfigure(1, weight=1)

        p_mod = self.hw.modules["printer_3d"]
        ctk.CTkLabel(cfg_f, text="Servidor API:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").grid(
            row=0, column=0, sticky="w", padx=14, pady=(12, 4)
        )
        self.opt_transport = ctk.CTkOptionMenu(
            cfg_f, values=["sim", "moonraker", "octoprint"], width=155, fg_color="#162447"
        )
        cur_tr = p_mod.get("transport", "sim")
        self.opt_transport.set(cur_tr if cur_tr in ("sim", "moonraker", "octoprint") else "sim")
        self.opt_transport.grid(row=0, column=1, sticky="w", padx=8, pady=(12, 4))

        ctk.CTkLabel(cfg_f, text="IP / URL:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").grid(
            row=1, column=0, sticky="w", padx=14, pady=4
        )
        self.ent_url = ctk.CTkEntry(cfg_f, placeholder_text="http://192.168.1.80:7125")
        self.ent_url.insert(0, p_mod.get("endpoint", ""))
        self.ent_url.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(8, 14), pady=4)

        ctk.CTkLabel(cfg_f, text="API Key:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").grid(
            row=2, column=0, sticky="w", padx=14, pady=(4, 12)
        )
        self.ent_key = ctk.CTkEntry(cfg_f, show="*", placeholder_text="Opcional (requerido en OctoPrint)")
        self.ent_key.insert(0, p_mod.get("api_key", ""))
        self.ent_key.grid(row=2, column=1, sticky="ew", padx=8, pady=(4, 12))

        ctk.CTkButton(
            cfg_f,
            text="💾 Guardar y Conectar",
            font=("Segoe UI", 11, "bold"),
            fg_color="#2ed573",
            hover_color="#26af5f",
            text_color="#050b16",
            width=155,
            command=self._save_cfg,
        ).grid(row=2, column=2, sticky="e", padx=(4, 14), pady=(4, 12))

        # Estado y Controles
        ctrl_f = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541", corner_radius=8)
        ctrl_f.grid(row=2, column=0, sticky="ew", padx=18, pady=6)

        self.lbl_state = ctk.CTkLabel(
            ctrl_f, text="", font=("Consolas", 11, "bold"), text_color="#00ffcc"
        )
        self.lbl_state.pack(anchor="w", padx=14, pady=(10, 6))

        btns = ctk.CTkFrame(ctrl_f, fg_color="transparent")
        btns.pack(fill="x", padx=14, pady=(0, 12))
        for lbl_txt, act_id, val in [
            ("📊 Actualizar Estado", "status", None),
            ("🔥 Precalentar PLA (205°C)", "preheat", 205),
            ("⏸️ Pausar", "pause", None),
            ("▶️ Reanudar", "resume", None),
            ("🛑 Cancelar", "cancel", None),
        ]:
            ctk.CTkButton(
                btns,
                text=lbl_txt,
                font=("Segoe UI", 11, "bold"),
                fg_color="#162447",
                hover_color="#00a8ff",
                height=30,
                command=lambda a=act_id, v=val: threading.Thread(
                    target=lambda: self.hw.execute_command("printer_3d", a, v), daemon=True
                ).start(),
            ).pack(side="left", padx=(0, 6))

        # Log en vivo
        self.txt_log = ctk.CTkTextbox(self, fg_color="#040914", border_width=1, border_color="#14284b", font=("Consolas", 10), text_color="#00ffcc")
        self.txt_log.grid(row=3, column=0, sticky="nsew", padx=18, pady=(6, 16))
        self.txt_log.configure(state="disabled")

        self.hw.add_listener(self._on_hw_event)
        self._refresh_state()

    def _on_hw_event(self, event):
        if not self.active or not self.winfo_exists():
            return
        if event.get("type") == "log":
            ln = event.get("line", "")
            if "Impresora" in ln or "Moonraker" in ln or "OctoPrint" in ln:
                self.after(0, lambda t=ln: self._append_log(t))
        self.after(0, self._refresh_state)

    def _append_log(self, line: str):
        if not self.winfo_exists():
            return
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", line + "\n")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _refresh_state(self):
        if self.winfo_exists():
            self.lbl_state.configure(text=self.hw.format_single_status("printer_3d"))

    def _save_cfg(self):
        tr = self.opt_transport.get()
        ep = self.ent_url.get().strip()
        key = self.ent_key.get().strip()

        def _worker():
            _ok, msg = self.hw.update_module_config("printer_3d", tr, ep, 0, 300, api_key=key)
            self.after(0, self._refresh_state)
            self.after(0, lambda m=msg: self._append_log(f"Enlace actualizado: {m}"))

        threading.Thread(target=_worker, daemon=True).start()

    def destroy(self):
        self.active = False
        try:
            self.hw.remove_listener(self._on_hw_event)
        except Exception:
            pass
        super().destroy()


class ProtocolEditorWindow(ctk.CTkToplevel):
    """
    Modal minimalista para crear o editar un Protocolo Stark:
    Solo pides el nombre y escribes en un único cuadro de texto qué quieres que haga J.A.R.V.I.S.;
    la IA interpreta y ejecuta todos los pasos automáticamente.
    """

    def __init__(self, parent, existing_protocol=None):
        super().__init__(parent)
        self.parent = parent
        self.existing = existing_protocol

        self.title("Editar Protocolo" if existing_protocol else "Nuevo Protocolo Stark")
        self.geometry("540x390")
        self.minsize(460, 340)
        self.transient(parent)
        self.grab_set()

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        main_f = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541")
        main_f.grid(row=0, column=0, sticky="nsew", padx=15, pady=15)
        main_f.grid_columnconfigure(0, weight=1)
        main_f.grid_rowconfigure(4, weight=1)

        ctk.CTkLabel(
            main_f,
            text="⚡ PROTOCOLO STARK",
            font=("Segoe UI", 15, "bold"),
            text_color="#00e5ff",
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 8))

        ctk.CTkLabel(
            main_f,
            text="Nombre del Protocolo:",
            font=("Segoe UI", 11, "bold"),
            text_color="#a5b1c2",
        ).grid(row=1, column=0, sticky="w", padx=18, pady=(2, 2))

        self.ent_name = ctk.CTkEntry(main_f, placeholder_text="Ej: Protocolo de Navidad")
        self.ent_name.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 10))

        ctk.CTkLabel(
            main_f,
            text="¿Qué debe hacer J.A.R.V.I.S.? (Escríbelo normal, él sabrá qué pasos ejecutar):",
            font=("Segoe UI", 11, "bold"),
            text_color="#a5b1c2",
        ).grid(row=3, column=0, sticky="w", padx=18, pady=(2, 4))

        self.txt_instructions = ctk.CTkTextbox(
            main_f,
            fg_color="#060b16",
            border_width=1,
            border_color="#1f3558",
            font=("Segoe UI", 12),
            wrap="word",
        )
        self.txt_instructions.grid(row=4, column=0, sticky="nsew", padx=18, pady=(0, 12))

        if existing_protocol:
            self.ent_name.insert(0, existing_protocol.get("name", ""))
            self.txt_instructions.insert("1.0", existing_protocol.get("instructions", ""))

        btn_bar = ctk.CTkFrame(main_f, fg_color="transparent")
        btn_bar.grid(row=5, column=0, sticky="ew", padx=18, pady=(0, 16))
        ctk.CTkButton(
            btn_bar,
            text="💾 Guardar Protocolo",
            font=("Segoe UI", 12, "bold"),
            fg_color="#2ed573",
            hover_color="#26af5f",
            text_color="#050b16",
            width=190,
            height=34,
            command=self._save_protocol,
        ).pack(side="left")
        ctk.CTkButton(
            btn_bar,
            text="Cancelar",
            font=("Segoe UI", 12, "bold"),
            fg_color="#57606f",
            hover_color="#747d8c",
            width=125,
            height=34,
            command=self.destroy,
        ).pack(side="right")

    def _save_protocol(self):
        name = self.ent_name.get().strip()
        instr = self.txt_instructions.get("1.0", "end").strip()
        if not name:
            messagebox.showerror("Error", "Ingresa un nombre para el protocolo (ej. Protocolo de Navidad).")
            return
        if not instr:
            messagebox.showerror("Error", "Escribe qué debe hacer J.A.R.V.I.S. al activar el protocolo.")
            return
        pid = self.existing.get("id") if self.existing else None
        self.parent.protocol_manager.upsert_protocol(
            name=name,
            instructions=instr,
            protocol_id=pid,
        )
        self.parent._refresh_ai_prompt_in_place()
        self.parent.refresh_protocols_list()
        self.parent.show_toast(f"Protocolo '{name}' guardado")
        self.destroy()


class JarvisApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        
        # Window properties (opens compact at 900x600 with collapsed sidebar; resizable down to 380x420)
        self.title("J.A.R.V.I.S. - Centro de Operaciones Stark")
        self.geometry("900x600")
        self.minsize(380, 420)
        self._compact_ui_mode = False
        self._chat_bubble_wrap = 550
        self._bubble_text_labels = []
        
        # Load configuration, Permanent User Memory, In-Session Chat History, and Background Schedule Engine
        self.config = load_config()
        self.chat_font_size = int(self.config.get("font_size", 13) or 13)
        self.memory_store = UserMemoryStore()
        self.chat_history_store = ConversationHistoryStore()
        # Cada vez que se abre J.A.R.V.I.S. inicia una conversación nueva y limpia,
        # recordando todos los mensajes enviados durante esta misma sesión activa.
        self.chat_history_store.clear()
        self._active_ai_signature = None
        self.schedule_manager = ScheduleManager(on_trigger_callback=self._on_schedule_triggered)
        self._schedule_countdown_labels = []
        self.schedule_manager.start()

        # Real-time Internal Hardware & Iron Man Armor Controller (<50 ms direct Serial/UDP/HTTP)
        self.hardware_controller = RealtimeHardwareController(app_config_getter=lambda: self.config)
        self.protocol_manager = ProtocolManager()
        self.payment_vault = StarkPaymentVault()
        self._pending_checkout_context = None
        self._current_user_raw_message = ""
        self._current_turn_was_clarifying = False
        self._ui_call_queue = []
        self.hardware_controller.add_listener(self._on_devices_tab_hw_event)
        
        # State tracking for image input/output & 3D models
        self.attached_image_path = None
        self.last_image_path = None
        self.images_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "images")
        self.models_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
        os.makedirs(self.images_dir, exist_ok=True)
        os.makedirs(self.models_dir, exist_ok=True)
        
        # State tracking for Live Talking & Wake Word ("Jarvis" / "Oye Jarvis")
        self.live_talking_active = False
        self.is_speaking_tts = False
        self.live_turn_busy = False
        self.live_is_capturing = False
        self.live_force_send_event = threading.Event()
        self.live_manual_force_send = False
        self.live_wake_active_until = 0.0
        self.live_user_bubble = None
        self._defer_actions_mode = False
        self._deferred_action_queue = []
        self._protocol_running = False
        self._protocol_abort_requested = False
        
        # Autonomous Computer Control Agent (OS Agent)
        self.computer_agent = ComputerAgent(
            config=self.config,
            console_log_callback=self.console_log,
            confirmation_callback=self.ask_risk_confirmation,
            open_app_callback=lambda app_name: self.open_app_by_name(app_name, notify=False, reuse_existing=True, allow_defer=False),
            payment_field_provider=self.payment_vault.get_secret_field_for_checkout,
            payment_summary_provider=self.payment_vault.get_masked_summary,
        )
        self.bind("<Escape>", lambda e: self.abort_computer_control())
        
        # Initialize AI client if API key exists
        self.jarvis_ai = None
        self.init_ai_client()
        
        # Setup Layout grid
        self.grid_columnconfigure(0, weight=0) # Sidebar
        self.grid_columnconfigure(1, weight=1) # Main View
        self.grid_rowconfigure(0, weight=1)
        
        # Tracks active view & collapsible sidebar state (collapsed by default on startup)
        self.active_frame = None
        self.active_button = None
        self.sidebar_collapsed = True
        self.sidebar_expanded_width = 220
        self.sidebar_collapsed_width = 68
        self._sidebar_anim_id = None
        self.bind("<Control-b>", lambda e: self.toggle_sidebar())
        
        # Build UI Components
        self.setup_sidebar()
        self.setup_views()
        
        # Show default tab (Chat) & bind responsive layout handler
        self.show_view("chat", self.btn_tab_chat)
        self.bind("<Configure>", self._on_window_resize)
        self._poll_ui_call_queue()
        self._print_startup_terminal_banner()

    def _schedule_on_ui(self, fn):
        """Despacha callbacks desde hilos secundarios al hilo principal de forma 100% segura en Python 3.15."""
        self._ui_call_queue.append(fn)

    def _poll_ui_call_queue(self):
        try:
            if not self.winfo_exists():
                return
            while self._ui_call_queue:
                fn = self._ui_call_queue.pop(0)
                try:
                    fn()
                except Exception as ex:
                    logger.debug(f"UI queue callback warning: {ex}")
            self.after(30, self._poll_ui_call_queue)
        except Exception:
            pass

    def _on_window_resize(self, event=None):
        """Adapts paddings, button widths, sidebar, and bubble wrap lengths when resized small."""
        if event is not None and event.widget is not self:
            return
        try:
            win_w = self.winfo_width()
            if win_w <= 1:
                return
            is_compact = win_w < 680

            # Dynamically update wraplength for chat bubbles & live transcript
            side_w = self.sidebar_collapsed_width if (self.sidebar_collapsed or is_compact) else self.sidebar_expanded_width
            avail_w = max(240, win_w - side_w - (24 if is_compact else 48))
            new_wrap = max(180, min(550, avail_w - 85))
            if abs(new_wrap - self._chat_bubble_wrap) >= 25:
                self._chat_bubble_wrap = new_wrap
                alive_lbls = []
                for lbl in self._bubble_text_labels:
                    try:
                        if lbl.winfo_exists():
                            if hasattr(lbl, "set_wrap_px"):
                                lbl.set_wrap_px(new_wrap)
                            else:
                                lbl.configure(wraplength=new_wrap)
                            alive_lbls.append(lbl)
                    except Exception:
                        pass
                self._bubble_text_labels = alive_lbls
                if hasattr(self, "lbl_live_transcript"):
                    self.lbl_live_transcript.configure(wraplength=max(180, avail_w - 30))

            if is_compact == self._compact_ui_mode:
                return
            self._compact_ui_mode = is_compact

            if is_compact:
                # Auto-collapse sidebar so compact window has maximum content space
                if not self.sidebar_collapsed:
                    self.sidebar_collapsed = True
                    self._apply_sidebar_content_mode(True)
                    self.sidebar_frame.configure(width=self.sidebar_collapsed_width)

                if self.active_frame:
                    self.active_frame.grid_configure(padx=8, pady=8)
                if hasattr(self, "suggest_frame"):
                    self.suggest_frame.grid_remove()
                if hasattr(self, "btn_clear_chat"):
                    self.btn_clear_chat.configure(text="🗑", width=36)
                if hasattr(self, "btn_attach"):
                    self.btn_attach.configure(text="📷", width=38)
                if hasattr(self, "btn_live_talk"):
                    self.btn_live_talk.configure(
                        text="🔴" if self.live_talking_active else "🎙️",
                        width=42
                    )
                if hasattr(self, "btn_send") and "DETENER" not in self.btn_send.cget("text"):
                    self.btn_send.configure(text="➤", width=48)
                if hasattr(self, "lbl_live_badge"):
                    self.lbl_live_badge.configure(text="🔴")
                if hasattr(self, "btn_live_send_now"):
                    self.btn_live_send_now.configure(text="📨", width=34)
                if hasattr(self, "btn_live_stop"):
                    self.btn_live_stop.configure(text="✕", width=30)
            else:
                if self.active_frame:
                    self.active_frame.grid_configure(padx=20, pady=20)
                if hasattr(self, "suggest_frame"):
                    self.suggest_frame.grid()
                if hasattr(self, "btn_clear_chat"):
                    self.btn_clear_chat.configure(text="🗑 Limpiar chat", width=110)
                if hasattr(self, "btn_attach"):
                    self.btn_attach.configure(text="📷 Adjuntar", width=90)
                if hasattr(self, "btn_live_talk"):
                    self.btn_live_talk.configure(
                        text="🔴 En Vivo" if self.live_talking_active else "🎙️ Live Talking",
                        width=115
                    )
                if hasattr(self, "btn_send") and "DETENER" not in self.btn_send.cget("text"):
                    self.btn_send.configure(text="ENVIAR", width=100)
                if hasattr(self, "lbl_live_badge"):
                    self.lbl_live_badge.configure(text="🔴 LIVE TALKING")
                if hasattr(self, "btn_live_send_now"):
                    self.btn_live_send_now.configure(text="📨 Enviar ya", width=88)
                if hasattr(self, "btn_live_stop"):
                    self.btn_live_stop.configure(text="Detener ✕", width=75)
        except Exception as ex:
            logger.debug(f"Resize layout note: {ex}")

    def _print_startup_terminal_banner(self):
        """Displays a styled terminal banner on startup inspired by windows_ai_controller."""
        if _JARVIS_CONSOLE is None:
            return
        provider = self.config.get("ai_provider", "DeepSeek")
        model = (
            self.config.get("deepseek_model", "deepseek-v4-pro")
            if provider == "DeepSeek"
            else self.config.get("gemini_model", "gemini-3.5-flash")
        )
        apps_count = len(self.config.get("apps", []))
        banner = (
            "\n"
            "╔════════════════════════════════════════════════════════════════════╗\n"
            "║            J.A.R.V.I.S. — CENTRO DE OPERACIONES STARK              ║\n"
            "║     Multimodal (DeepSeek / Gemini) | PyAutoGUI | Live Talking      ║\n"
            "╚════════════════════════════════════════════════════════════════════╝"
        )
        _JARVIS_CONSOLE.print(f"[bold cyan]{banner}[/bold cyan]")
        _JARVIS_CONSOLE.print("[bold yellow]⚡ PROTOCOLOS ACTIVOS EN TERMINAL:[/bold yellow]")
        _JARVIS_CONSOLE.print(
            f"  • [bold white]Núcleo IA:[/bold white] [bold green]{_rich_escape(provider)}[/bold green] "
            f"([cyan]{_rich_escape(model)}[/cyan]) | [bold white]Apps autorizadas:[/bold white] [cyan]{apps_count}[/cyan]"
        )
        _JARVIS_CONSOLE.print("  • Monitoreo en vivo de razonamiento IA, acciones y verificación visual de pasos")
        _JARVIS_CONSOLE.print(
            "  • [bold red]Kill Switch:[/bold red] Presiona la tecla "
            "[bold white on red] Esc [/bold white on red] en cualquier momento para abortar el control autónomo\n"
        )

    def build_effective_system_prompt(self) -> str:
        """Builds the complete system prompt combining personality, user profile, permanent memories, security, and tools."""
        sys_prompt = self.config.get("system_prompt", "")
        user_name = str(self.config.get("user_name", "") or "").strip()
        user_title = str(self.config.get("user_title", "Señor") or "Señor").strip()
        about_me = str(self.config.get("about_me", "") or "").strip()
        personality = str(self.config.get("personality_style", "Clásico Stark (Sofisticado y leal)") or "")
        resp_len = str(self.config.get("response_length", "Equilibrada") or "Equilibrada")

        address_as = user_name if (user_title.lower() in ("mi nombre", "nombre") and user_name) else user_title
        persona_block = (
            "\n\nPERSONALIZACIÓN Y COMPORTAMIENTO CONFIGURADO POR EL USUARIO:\n"
            f"- Dirígete al usuario como: '{address_as}'"
            + (f" (Nombre real del usuario: {user_name})" if user_name else "")
            + f"\n- Estilo de personalidad: {personality}\n"
            f"- Longitud preferida de respuesta: {resp_len}\n"
        )
        if about_me:
            persona_block += f"\nCOSAS SOBRE EL USUARIO (PERFIL PERMANENTE):\n{about_me}\n"

        memories_txt = self.memory_store.format_for_prompt() if hasattr(self, "memory_store") else ""
        if memories_txt:
            persona_block += f"\nMEMORIA A LARGO PLAZO APRENDIDA SOBRE EL USUARIO:\n{memories_txt}\n"
        else:
            persona_block += "\nMEMORIA A LARGO PLAZO APRENDIDA SOBRE EL USUARIO:\n(Aún no hay recuerdos guardados; usa 'save_user_memory' cuando el usuario te cuente gustos o datos importantes.)\n"

        apps = self.config.get("apps", [])
        if apps:
            apps_lines = []
            for a in apps:
                line = f"- {a.get('name', '')} ({a.get('type', 'Programa externo')})"
                instr = str(a.get("instructions") or "").strip()
                if instr:
                    line += f" — Instrucciones de uso: {instr}"
                apps_lines.append(line)
            apps_context = (
                "\n\nAplicaciones y scripts autorizados actualmente en tu Central de Aplicaciones:\n"
                + "\n".join(apps_lines)
                + "\n\nPOLÍTICA ESTRICTA DE SEGURIDAD (PROTOCOLO STARK):\n"
                "ÚNICAMENTE tienes permitido abrir, ejecutar o interactuar con las aplicaciones o scripts que se encuentran en esta lista autorizada anterior. "
                "Si el usuario te solicita abrir o usar un programa externo que NO está en esta lista (por ejemplo, 'bloc de notas', 'notepad', 'calculadora', o cualquier otro no listado), "
                "NO es que no puedas abrirlo o que no lo encuentres: ES QUE NO ESTÁ PERMITIDO por protocolos de seguridad de Stark Industries. "
                "En tales casos, DEBES responder de forma clara y directa indicando que no tienes permitido abrirlo por políticas de seguridad, ya que no se encuentra registrado en la Central de Aplicaciones."
            )
        else:
            apps_context = ""

        protocols_txt = self.protocol_manager.format_for_prompt() if hasattr(self, "protocol_manager") else ""
        protocols_block = (
            "\n\nPROTOCOLOS MULTI-ACCIÓN STARK REGISTRADOS (`activate_protocol` / `manage_protocols`):\n"
            f"{protocols_txt}\n"
            "- Si el usuario dice 'activa el protocolo de navidad', 'ejecuta el protocolo X' o similar, invoca directamente `activate_protocol(protocol_name=...)`.\n"
            "- Si pide crear, listar o borrar un protocolo personalizado, usa `manage_protocols`.\n"
        )

        cad_prog = self.config.get("cad_default_program", "FreeCAD")
        pay_summary = self.payment_vault.get_masked_summary() if hasattr(self, "payment_vault") else {"has_card": False}
        if pay_summary.get("has_card"):
            pay_status_line = (
                f"Método de pago guardado en Stark Pay: {pay_summary['brand']} terminada en •••• {pay_summary['last4']} "
                f"(Titular: {pay_summary['cardholder_name']})"
                + (f" | Dirección de entrega registrada: {pay_summary['delivery_address']}" if pay_summary.get("delivery_address") else "")
            )
        else:
            pay_status_line = "Sin tarjeta guardada aún en Configuración -> Método de Pago."

        computer_and_memory_instruction = (
            "\n\nCONTINUIDAD DE LA CONVERSACIÓN, MEMORIA PERMANENTE Y PROGRAMACIONES:\n"
            "0. CONTINUIDAD ESTRICTA DEL HILO CONVERSACIONAL: Presta máxima atención a TODO el historial de mensajes de esta conversación (y al resumen previo si existe). "
            "Recuerda de qué están hablando, los nombres, cifras, decisiones, archivos o tareas recientes, y resuelve referencias implícitas ('eso', 'lo anterior', 'haz lo mismo con X') sin pedirle al usuario que repita lo que ya dijo.\n"
            "1. MEMORIA A LARGO PLAZO (`save_user_memory` / `delete_user_memory`): Cada vez que el usuario comparta una preferencia, gusto, proyecto importante o dato personal (ej. canción favorita, comida favorita, correo, carrera, horarios, nombres clave), guárdalo proactivamente con `save_user_memory` para recordarlo para siempre.\n"
            "2. RECORDATORIOS Y PROGRAMACIONES (`create_schedule` / `manage_schedules` o abrir la app 'Recordatorios'):\n"
            "   - Si pide un aviso o temporizador relativo (ej. 'avísame en 15 minutos que revise la entrega'), invoca `create_schedule` con `schedule_type='timer'`, `delay_minutes=15`, `title='Revisar la entrega'`.\n"
            "   - Si pide ver o abrir la ventana de recordatorios, invoca `open_external_app('Recordatorios')`.\n"
            "   - Si pide una alarma o rutina automática recurrente (ej. 'quiero que todas las mañanas a las 8 am reproduzcas en YouTube mi canción favorita'):\n"
            "     * Revisa primero tu sección de PERFIL y MEMORIA A LARGO PLAZO para ver si ya conoces su canción favorita.\n"
            "     * Si YA la conoces, invoca directamente `create_schedule` con `schedule_type='routine'`, `time_hhmm='08:00'`, `repeat='daily'` y `ai_action_prompt='En Chrome entra a YouTube y reproduce <nombre de su canción favorita>'`.\n"
            "     * Si NO conoces aún su canción favorita, hazle UNA SOLA pregunta breve ('¿Cuál es su canción favorita para guardarla en mi memoria y programar la rutina de las 8:00 AM?'); cuando te responda, guárdala con `save_user_memory` y crea la programación con `create_schedule` sin preguntar nada más.\n\n"
            "CONTROL DE HARDWARE FÍSICO EN TIEMPO REAL, DOMÓTICA, SISTEMA OPERATIVO Y CAD:\n"
            "- HARDWARE FÍSICO EN TIEMPO REAL (`control_hardware`): Para mover o accionar cualquier parte del traje de Iron Man ('helmet' / casco, 'arc_reactor' / reactor arc, 'right_arm' / brazo derecho, 'left_arm' / brazo izquierdo, 'both_arms' / ambos brazos, 'back_flaps' / flaps, 'boots' / botas), ejecutar protocolos del traje ('combat_mode', 'standby_mode', 'open_suit', 'seal_suit', 'repulsor_test', 'emergency_off'), mover el brazo robótico 'dum_e' o controlar/consultar la impresora 3D 'printer_3d', invoca SIEMPRE `control_hardware` directamente (solo abre el panel 'Diagnóstico del traje' con `open_external_app` si pide explícitamente ver el diagnóstico).\n"
            "- DOMÓTICA EN TIEMPO REAL (`control_smart_home`): Para encender/apagar luces, enchufes, ajustar temperatura o consultar sensores de la casa, usa directamente `control_smart_home` (solo abre 'Domotica' con `open_external_app` si pide ver el panel).\n"
            f"- ABRIR UN MODELO YA CREADO (`open_cad_model`): Si el usuario te pide por chat o voz abrir un modelo CAD/3D que YA fue creado anteriormente (por ejemplo, 'abre el modelo de soporte de celular', 'abre el soporte de celular en FreeCAD', 'muéstrame el último modelo que creaste'), invoca directamente `open_cad_model(model_name=...)` para abrirlo automáticamente en `{cad_prog}` (NO abras 'Image to model (CAD)' si solo quiere abrir un modelo existente).\n"
            f"- CREAR UN NUEVO MODELO CAD ('Image to model (CAD)'): Cuando el usuario te pida diseñar o crear un NUEVO modelo CAD / pieza mecánica o funcional (por ejemplo, 'crea un soporte de celular', con o sin boceto), invoca 'control_computer' con `target_app='Image to model (CAD)'` y describe en `task_description` que debe escribir el Nombre del Modelo, llenar 'Especificaciones / Medidas en mm', cargar el boceto si aplica y pulsar 'Crear Modelo CAD' (al terminar se abrirá solo en `{cad_prog}` y la ventana quedará lista).\n"
            "- Cuando el usuario te pida hacer algo AHORA MISMO en cualquier programa externo autorizado (ej. 'en Chrome busca X', 'en Postman haz X'), invoca 'control_computer' indicando 'target_app'. "
            "Al invocar herramientas, responde con una confirmación breve y natural.\n\n"
            "COMPRAS INTELIGENTES, MÉTODO DE PAGO STARK PAY Y REGLA DE ESPECIFICIDAD:\n"
            f"- Estado actual de pago: {pay_status_line}\n"
            "- REGLA CLAVE (¿QUÉ TAN ESPECÍFICO ES EL USUARIO?):\n"
            "  1. SI LA ORDEN DE COMPRA ES GENÉRICA / AMBIGUA (ej. 'compra una pizza', 'pide una hamburguesa', 'compra unos audífonos', sin indicar de qué especialidad, sabor o tipo): "
            "ANTES DE MOVER UN SOLO DEDO (**PROHIBIDO invocar `control_computer` o abrir apps**), responde directamente por chat preguntándole qué tipo o especialidad quiere (ej. '¿De qué especialidad desea la pizza, Señor?').\n"
            "  2. SI LA ORDEN DE COMPRA YA ES ESPECÍFICA (ej. 'Jarvis pide una pizza de peperoni', 'compra una pizza hawaiana grande', 'compra un cable USB-C de 2 metros'): "
            "**PROHIBIDO hacer preguntas previas**. Asume con criterio autónomo cualquier detalle secundario menor (ej. tamaño mediano/grande estándar y navegador `Chrome`) e invoca **DE INMEDIATO** `control_computer` con `target_app='Chrome'` indicando agregar ese producto exacto al carrito y detenerse en el resumen del carrito para que el usuario confirme el pago con su tarjeta guardada.\n"
            "  3. En cuanto el usuario responda tu pregunta tras una orden genérica (ej. responde 'de peperoni'), ejecuta `control_computer` de inmediato sin volver a preguntar.\n"
        )
        return (sys_prompt or "") + persona_block + apps_context + protocols_block + computer_and_memory_instruction

    def _restore_history_into_ai_client(self):
        """Loads persisted conversation turns and rolling summary into the active AI client."""
        if not self.jarvis_ai or not hasattr(self, "chat_history_store"):
            return
        if hasattr(self.jarvis_ai, "load_conversation_turns"):
            try:
                snap = self.chat_history_store.get_context_snapshot()
                if snap.get("turns") or snap.get("rolling_summary"):
                    self.jarvis_ai.load_conversation_turns(
                        snap.get("turns", []),
                        rolling_summary=snap.get("rolling_summary", "")
                    )
            except Exception as ex:
                logger.error(f"Failed restoring chat history into AI client: {ex}")

    def _record_async_jarvis_message(self, text: str):
        """Records asynchronous J.A.R.V.I.S. outputs (PC task completions, alerts) into AI memory and disk."""
        clean = str(text or "").strip()
        if not clean:
            return
        if hasattr(self, "chat_history_store") and self.chat_history_store:
            self.chat_history_store.append_turn("assistant", clean)
        if self.jarvis_ai and hasattr(self.jarvis_ai, "append_assistant_context"):
            self.jarvis_ai.append_assistant_context(clean)

    def init_ai_client(self):
        """Initializes or updates the active AI client while preserving ongoing conversation history."""
        provider = self.config.get("ai_provider", "DeepSeek")
        effective_sys_prompt = self.build_effective_system_prompt()

        active_key = (
            self.config.get("deepseek_api_key")
            if provider == "DeepSeek"
            else self.config.get("gemini_api_key")
        )
        active_model = (
            self.config.get("deepseek_model", "deepseek-v4-pro")
            if provider == "DeepSeek"
            else self.config.get("gemini_model", "gemini-3.5-flash")
        )
        new_sig = (provider, active_model, active_key or "")

        # If same provider/model/key is already active, update system prompt in-place without wiping memory!
        if self.jarvis_ai is not None and getattr(self, "_active_ai_signature", None) == new_sig:
            if hasattr(self.jarvis_ai, "update_system_instruction"):
                self.jarvis_ai.update_system_instruction(effective_sys_prompt)
            return

        def open_app_callback(app_name):
            return self.open_app_by_name(app_name)

        def generate_image_callback(prompt):
            return self.trigger_image_generation(prompt)

        def control_computer_callback(task_description, target_app=""):
            return self.trigger_computer_control(task_description, target_app)

        def save_memory_callback(key, value, category="preferencia"):
            return self.handle_save_memory_tool(key, value, category)

        def delete_memory_callback(key):
            return self.handle_delete_memory_tool(key)

        def create_schedule_callback(title, schedule_type="reminder", delay_minutes=0.0, time_hhmm="", repeat="once", ai_action_prompt=""):
            return self.handle_create_schedule_tool(
                title=title,
                schedule_type=schedule_type,
                delay_minutes=delay_minutes,
                time_hhmm=time_hhmm,
                repeat=repeat,
                ai_action_prompt=ai_action_prompt
            )

        def manage_schedules_callback(action="list", target=""):
            return self.handle_manage_schedules_tool(action, target)

        def open_cad_model_callback(model_name):
            return self.handle_open_cad_model_tool(model_name)

        def control_hardware_callback(target, action, value=None):
            return self.handle_control_hardware_tool(target, action, value)

        def control_smart_home_callback(action, device_query="", value=None):
            return self.handle_control_smart_home_tool(action, device_query, value)

        def activate_protocol_callback(protocol_name):
            return self.handle_activate_protocol_tool(protocol_name)

        def manage_protocols_callback(action="list", name="", instructions=""):
            return self.handle_manage_protocols_tool(action, name, instructions)

        if provider == "DeepSeek":
            api_key = self.config.get("deepseek_api_key")
            model = self.config.get("deepseek_model", "deepseek-v4-pro")
            if api_key:
                try:
                    self.jarvis_ai = JarvisDeepSeekAI(
                        api_key=api_key,
                        model_name=model,
                        system_instruction=effective_sys_prompt,
                        open_app_callback=open_app_callback,
                        generate_image_callback=generate_image_callback,
                        control_computer_callback=control_computer_callback,
                        save_memory_callback=save_memory_callback,
                        delete_memory_callback=delete_memory_callback,
                        create_schedule_callback=create_schedule_callback,
                        manage_schedules_callback=manage_schedules_callback,
                        open_cad_model_callback=open_cad_model_callback,
                        control_hardware_callback=control_hardware_callback,
                        control_smart_home_callback=control_smart_home_callback,
                        activate_protocol_callback=activate_protocol_callback,
                        manage_protocols_callback=manage_protocols_callback,
                    )
                    logger.info(f"DeepSeek AI Client ({model}) initialized successfully.")
                except Exception as e:
                    logger.error(f"Failed to initialize DeepSeek Client: {e}")
                    self.jarvis_ai = None
            else:
                self.jarvis_ai = None
        else:
            api_key = self.config.get("gemini_api_key")
            model = self.config.get("gemini_model", "gemini-3.5-flash")
            if api_key:
                try:
                    self.jarvis_ai = JarvisAI(
                        api_key=api_key,
                        model_name=model,
                        system_instruction=effective_sys_prompt,
                        open_app_callback=open_app_callback,
                        generate_image_callback=generate_image_callback,
                        control_computer_callback=control_computer_callback,
                        save_memory_callback=save_memory_callback,
                        delete_memory_callback=delete_memory_callback,
                        create_schedule_callback=create_schedule_callback,
                        manage_schedules_callback=manage_schedules_callback,
                        open_cad_model_callback=open_cad_model_callback,
                        control_hardware_callback=control_hardware_callback,
                        control_smart_home_callback=control_smart_home_callback,
                        activate_protocol_callback=activate_protocol_callback,
                        manage_protocols_callback=manage_protocols_callback,
                    )
                    logger.info(f"Gemini AI Client ({model}) initialized successfully.")
                except Exception as e:
                    logger.error(f"Failed to initialize Gemini Client: {e}")
                    self.jarvis_ai = None
            else:
                self.jarvis_ai = None

        if self.jarvis_ai is not None:
            self._active_ai_signature = new_sig
            self._restore_history_into_ai_client()
        else:
            self._active_ai_signature = None

    def init_gemini_client(self):
        """Backward compatibility alias."""
        self.init_ai_client()

    def setup_sidebar(self):
        """Creates the collapsible sidebar frame with toggle button, branding, navigation, and status."""
        initial_side_w = self.sidebar_collapsed_width if self.sidebar_collapsed else self.sidebar_expanded_width
        self.sidebar_frame = ctk.CTkFrame(
            self,
            width=initial_side_w,
            corner_radius=0,
            fg_color="#0a0f1d",
            border_width=1,
            border_color="#141e33"
        )
        self.sidebar_frame.grid(row=0, column=0, sticky="nsew")
        self.sidebar_frame.grid_propagate(False)
        self.sidebar_frame.grid_columnconfigure(0, weight=1)
        self.sidebar_frame.grid_rowconfigure(0, weight=0)  # Top Header + Collapse Toggle
        self.sidebar_frame.grid_rowconfigure(1, weight=1)  # Navigation Buttons
        self.sidebar_frame.grid_rowconfigure(2, weight=0)  # System Status Indicator

        # Header container (Branding + Collapse Toggle Button)
        self.sidebar_header = ctk.CTkFrame(self.sidebar_frame, fg_color="transparent")
        self.sidebar_header.grid(row=0, column=0, sticky="ew", padx=12, pady=(20, 12))

        self.brand_frame = ctk.CTkFrame(self.sidebar_header, fg_color="transparent")
        self.brand_frame.pack(side="left", fill="x", expand=True)

        self.logo_lbl = ctk.CTkLabel(
            self.brand_frame,
            text="J.A.R.V.I.S.",
            font=("Segoe UI", 22, "bold"),
            text_color="#00e5ff",
            anchor="w"
        )
        self.logo_lbl.pack(anchor="w", padx=(6, 0))

        self.subtitle_lbl = ctk.CTkLabel(
            self.brand_frame,
            text="STARK INDUSTRIES",
            font=("Segoe UI", 9, "bold"),
            text_color="#ffb300",
            anchor="w"
        )
        self.subtitle_lbl.pack(anchor="w", padx=(6, 0))

        self.btn_toggle_sidebar = ctk.CTkButton(
            self.sidebar_header,
            text="◀",
            width=34,
            height=34,
            corner_radius=8,
            font=("Segoe UI", 13, "bold"),
            fg_color="#101827",
            hover_color="#1c2541",
            text_color="#00e5ff",
            border_width=1,
            border_color="#1b2538",
            command=self.toggle_sidebar
        )
        self.btn_toggle_sidebar.pack(side="right", padx=(4, 2))

        # Navigation Buttons Frame
        self.nav_frame = ctk.CTkFrame(self.sidebar_frame, fg_color="transparent")
        self.nav_frame.grid(row=1, column=0, sticky="nsew", padx=10, pady=10)

        # Chat Button
        self.btn_tab_chat = ctk.CTkButton(
            self.nav_frame,
            text="💬   Chat",
            anchor="w",
            font=("Segoe UI", 14, "bold"),
            height=42,
            fg_color="transparent",
            text_color="#a5b1c2",
            hover_color="#1e272e",
            command=lambda: self.show_view("chat", self.btn_tab_chat)
        )
        self.btn_tab_chat.pack(fill="x", pady=4)

        # Apps Button
        self.btn_tab_apps = ctk.CTkButton(
            self.nav_frame,
            text="🚀   Apps",
            anchor="w",
            font=("Segoe UI", 14, "bold"),
            height=42,
            fg_color="transparent",
            text_color="#a5b1c2",
            hover_color="#1e272e",
            command=lambda: self.show_view("apps", self.btn_tab_apps)
        )
        self.btn_tab_apps.pack(fill="x", pady=4)

        # Devices Button (Armadura Mark, Dum-E, Domótica, Impresora 3D)
        self.btn_tab_devices = ctk.CTkButton(
            self.nav_frame,
            text="📡   Dispositivos",
            anchor="w",
            font=("Segoe UI", 14, "bold"),
            height=42,
            fg_color="transparent",
            text_color="#a5b1c2",
            hover_color="#1e272e",
            command=lambda: self.show_view("devices", self.btn_tab_devices)
        )
        self.btn_tab_devices.pack(fill="x", pady=4)

        # Protocols Button (Multi-action Stark Protocols)
        self.btn_tab_protocols = ctk.CTkButton(
            self.nav_frame,
            text="⚡   Protocolos",
            anchor="w",
            font=("Segoe UI", 14, "bold"),
            height=42,
            fg_color="transparent",
            text_color="#a5b1c2",
            hover_color="#1e272e",
            command=lambda: self.show_view("protocols", self.btn_tab_protocols)
        )
        self.btn_tab_protocols.pack(fill="x", pady=4)

        # Config Button
        self.btn_tab_config = ctk.CTkButton(
            self.nav_frame,
            text="⚙️   Configuración",
            anchor="w",
            font=("Segoe UI", 14, "bold"),
            height=42,
            fg_color="transparent",
            text_color="#a5b1c2",
            hover_color="#1e272e",
            command=lambda: self.show_view("config", self.btn_tab_config)
        )
        self.btn_tab_config.pack(fill="x", pady=4)

        # Status / Connection indicator at the bottom of sidebar
        self.status_frame = ctk.CTkFrame(self.sidebar_frame, fg_color="#0e1726", height=60, corner_radius=8)
        self.status_frame.grid(row=2, column=0, padx=14, pady=20, sticky="ew")
        self.status_frame.pack_propagate(False)

        self.status_title = ctk.CTkLabel(
            self.status_frame,
            text="ESTADO DEL SISTEMA",
            font=("Segoe UI", 10, "bold"),
            text_color="#57606f"
        )
        self.status_title.pack(anchor="w", padx=10, pady=(5, 2))

        # AI Status Line
        self.gemini_status_frame = ctk.CTkFrame(self.status_frame, fg_color="transparent")
        self.gemini_status_frame.pack(fill="x", padx=10)

        self.gemini_dot = ctk.CTkLabel(self.gemini_status_frame, text="●", text_color="red", font=("Segoe UI", 14))
        self.gemini_dot.pack(side="left")
        self.gemini_status_lbl = ctk.CTkLabel(self.gemini_status_frame, text=" IA: Desconectada", font=("Segoe UI", 11), text_color="#a5b1c2")
        self.gemini_status_lbl.pack(side="left")

        self.update_system_status()
        if self.sidebar_collapsed:
            self._apply_sidebar_content_mode(True)

    def _apply_sidebar_content_mode(self, collapsed):
        """Updates inner sidebar labels, alignments, and paddings for collapsed vs expanded mode."""
        if collapsed:
            self.brand_frame.pack_forget()
            self.sidebar_header.grid_configure(padx=8, pady=(20, 12))
            self.btn_toggle_sidebar.pack_configure(side="top", padx=0)
            self.btn_toggle_sidebar.configure(text="☰", width=44, height=38)

            self.nav_frame.grid_configure(padx=8)
            self.btn_tab_chat.configure(text="💬", anchor="center", font=("Segoe UI", 16))
            self.btn_tab_apps.configure(text="🚀", anchor="center", font=("Segoe UI", 16))
            self.btn_tab_devices.configure(text="📡", anchor="center", font=("Segoe UI", 16))
            self.btn_tab_protocols.configure(text="⚡", anchor="center", font=("Segoe UI", 16))
            self.btn_tab_config.configure(text="⚙️", anchor="center", font=("Segoe UI", 16))

            self.status_title.pack_forget()
            self.gemini_status_lbl.pack_forget()
            self.status_frame.configure(height=44)
            self.status_frame.grid_configure(padx=10, pady=20)
            self.gemini_status_frame.pack_configure(fill="both", expand=True, padx=0)
            self.gemini_dot.pack_configure(side="top", expand=True)
        else:
            self.sidebar_header.grid_configure(padx=12, pady=(20, 12))
            self.btn_toggle_sidebar.pack_forget()
            self.brand_frame.pack(side="left", fill="x", expand=True)
            self.btn_toggle_sidebar.configure(text="◀", width=34, height=34)
            self.btn_toggle_sidebar.pack(side="right", padx=(4, 2))

            self.nav_frame.grid_configure(padx=10)
            self.btn_tab_chat.configure(text="💬   Chat", anchor="w", font=("Segoe UI", 14, "bold"))
            self.btn_tab_apps.configure(text="🚀   Apps", anchor="w", font=("Segoe UI", 14, "bold"))
            self.btn_tab_devices.configure(text="📡   Dispositivos", anchor="w", font=("Segoe UI", 14, "bold"))
            self.btn_tab_protocols.configure(text="⚡   Protocolos", anchor="w", font=("Segoe UI", 14, "bold"))
            self.btn_tab_config.configure(text="⚙️   Configuración", anchor="w", font=("Segoe UI", 14, "bold"))

            self.gemini_status_frame.pack_forget()
            self.status_frame.configure(height=60)
            self.status_frame.grid_configure(padx=14, pady=20)
            self.status_title.pack(anchor="w", padx=10, pady=(5, 2))
            self.gemini_status_frame.pack(fill="x", expand=False, padx=10)
            self.gemini_dot.pack_configure(side="left", expand=False)
            self.gemini_status_lbl.pack(side="left")

    def toggle_sidebar(self):
        """Smoothly collapses or expands the navigation sidebar."""
        if self._sidebar_anim_id is not None:
            try:
                self.after_cancel(self._sidebar_anim_id)
            except Exception:
                pass
            self._sidebar_anim_id = None

        self.sidebar_collapsed = not self.sidebar_collapsed
        target_w = self.sidebar_collapsed_width if self.sidebar_collapsed else self.sidebar_expanded_width
        current_w = int(self.sidebar_frame.cget("width"))

        # Switch to compact icon mode immediately before shrinking so labels never clip
        if self.sidebar_collapsed:
            self._apply_sidebar_content_mode(True)

        steps = 6
        delta = (target_w - current_w) / steps

        def _animate_step(step_idx, cur_val):
            if step_idx >= steps:
                self.sidebar_frame.configure(width=target_w)
                if not self.sidebar_collapsed:
                    self._apply_sidebar_content_mode(False)
                self._sidebar_anim_id = None
                return

            next_val = cur_val + delta
            self.sidebar_frame.configure(width=int(round(next_val)))
            self._sidebar_anim_id = self.after(12, lambda: _animate_step(step_idx + 1, next_val))

        _animate_step(0, float(current_w))

    def update_system_status(self):
        """Updates the visual status dots and labels for the active AI provider."""
        provider = self.config.get("ai_provider", "DeepSeek")
        if self.jarvis_ai:
            self.gemini_dot.configure(text_color="#00e5ff")
            self.gemini_status_lbl.configure(text=f" {provider}: Conectado")
        else:
            self.gemini_dot.configure(text_color="#ff4757")
            self.gemini_status_lbl.configure(text=f" {provider}: Clave requerida")

    def setup_views(self):
        """Pre-initializes the views (frames) in the main display area."""
        self.views_container = ctk.CTkFrame(self, fg_color="#0f1423")
        self.views_container.grid(row=0, column=1, sticky="nsew", padx=0, pady=0)
        self.views_container.grid_columnconfigure(0, weight=1)
        self.views_container.grid_rowconfigure(0, weight=1)
        
        # Initialize different view frames (5 Core Tabs)
        self.view_chat = self.create_chat_view()
        self.view_apps = self.create_apps_view()
        self.view_devices = self.create_devices_view()
        self.view_protocols = self.create_protocols_view()
        self.view_config = self.create_config_view()
        self.apply_font_size(self.chat_font_size)

    def show_view(self, view_name, button_trigger):
        """Handles switching between frames and button highlight styles."""
        if self.active_button:
            self.active_button.configure(fg_color="transparent", text_color="#a5b1c2")

        button_trigger.configure(fg_color="#1b2538", text_color="#00e5ff")
        self.active_button = button_trigger

        if self.active_frame:
            self.active_frame.grid_forget()

        if view_name == "chat":
            self.active_frame = self.view_chat
        elif view_name == "apps":
            self.active_frame = self.view_apps
            self.refresh_apps_list()
        elif view_name == "devices":
            self.active_frame = self.view_devices
            self.refresh_devices_live_labels()
        elif view_name == "protocols":
            self.active_frame = self.view_protocols
            self.refresh_protocols_list()
        elif view_name == "config":
            self.active_frame = self.view_config
            self.load_config_values_into_fields()
            
        pad = 8 if getattr(self, "_compact_ui_mode", False) else 20
        self.active_frame.grid(row=0, column=0, sticky="nsew", padx=pad, pady=pad)
        self.update_system_status()

    # ==========================================
    # VIEW: CHAT INTERFACE
    # ==========================================
    def create_chat_view(self):
        frame = ctk.CTkFrame(self.views_container, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=0) # Header
        frame.grid_rowconfigure(1, weight=1) # Chat History
        frame.grid_rowconfigure(2, weight=0) # Suggestions
        frame.grid_rowconfigure(3, weight=0) # Attachment Preview
        frame.grid_rowconfigure(4, weight=0) # Input Area
        
        # Header
        header = ctk.CTkFrame(frame, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        header.grid_columnconfigure(0, weight=1)

        title_col = ctk.CTkFrame(header, fg_color="transparent")
        title_col.grid(row=0, column=0, sticky="w")
        title = ctk.CTkLabel(title_col, text="CONSOLA DE COMUNICACIÓN", font=("Segoe UI", 18, "bold"), text_color="#00e5ff")
        title.pack(anchor="w")
        subtitle = ctk.CTkLabel(title_col, text="Enlace directo con el asistente de Inteligencia Artificial J.A.R.V.I.S.", font=("Segoe UI", 11), text_color="#57606f")
        subtitle.pack(anchor="w")

        self.btn_clear_chat = ctk.CTkButton(
            header,
            text="🗑 Limpiar chat",
            font=("Segoe UI", 11, "bold"),
            width=110,
            height=30,
            fg_color="#101827",
            hover_color="#e84118",
            text_color="#a5b1c2",
            border_width=1,
            border_color="#1b2538",
            command=self.clear_conversation_history
        )
        self.btn_clear_chat.grid(row=0, column=1, sticky="e", padx=(8, 0))
        
        # Chat History Scrollable Frame
        self.chat_scroll = ctk.CTkScrollableFrame(frame, fg_color="#080c16", border_width=1, border_color="#1b2538")
        self.chat_scroll.grid(row=1, column=0, sticky="nsew", pady=5)
        
        # Restore recent conversation bubbles from disk if available, otherwise show welcome greeting
        saved_turns = self.chat_history_store.list_turns(limit=24) if hasattr(self, "chat_history_store") else []
        if saved_turns:
            for t in saved_turns:
                sender_lbl = "Usuario" if t.get("role") == "user" else "J.A.R.V.I.S."
                self.add_chat_bubble(sender_lbl, t.get("content", ""))
        else:
            self.add_chat_bubble("J.A.R.V.I.S.", "Conexión establecida, Señor. Todos los sistemas en línea. ¿En qué puedo asistirle el día de hoy?")
        
        # Quick suggestions frame
        self.suggest_frame = ctk.CTkFrame(frame, fg_color="transparent")
        self.suggest_frame.grid(row=2, column=0, sticky="ew", pady=5)
        
        suggestions = [
            "Genera una imagen de un reactor arc futurista",
            "Analiza la imagen adjunta",
            "Genera un modelo 3D de esta imagen",
            "Abrir Blender"
        ]
        
        for i, text in enumerate(suggestions):
            btn = ctk.CTkButton(
                self.suggest_frame, 
                text=text, 
                font=("Segoe UI", 10), 
                fg_color="#101827", 
                hover_color="#1e272e",
                text_color="#00e5ff",
                border_width=1, 
                border_color="#1b2538",
                corner_radius=15,
                height=26,
                command=lambda t=text: self.send_suggestion(t)
            )
            btn.pack(side="left", padx=5)

        # Live Talking HUD Frame (shown when Live Talking is active)
        self.live_hud_frame = ctk.CTkFrame(frame, fg_color="#071526", border_width=1, border_color="#00e5ff", corner_radius=8)
        self.live_hud_frame.grid_columnconfigure(1, weight=1)
        
        self.lbl_live_badge = ctk.CTkLabel(
            self.live_hud_frame, 
            text="🔴 LIVE TALKING", 
            font=("Segoe UI", 11, "bold"), 
            text_color="#ff4757"
        )
        self.lbl_live_badge.grid(row=0, column=0, padx=(12, 6), pady=(6, 2), sticky="w")
        
        self.lbl_live_status = ctk.CTkLabel(
            self.live_hud_frame, 
            text="Iniciando sistema de audio...", 
            font=("Segoe UI", 11), 
            text_color="#00e5ff",
            anchor="w"
        )
        self.lbl_live_status.grid(row=0, column=1, sticky="w", padx=6, pady=(6, 2))
        
        self.btn_live_send_now = ctk.CTkButton(
            self.live_hud_frame,
            text="📨 Enviar ya",
            font=("Segoe UI", 10, "bold"),
            width=88,
            height=24,
            fg_color="#00a8ff",
            hover_color="#00c0ff",
            text_color="#ffffff",
            command=self.force_send_live_turn
        )
        self.btn_live_send_now.grid(row=0, column=2, padx=(6, 4), pady=(6, 2), sticky="e")

        self.btn_live_stop = ctk.CTkButton(
            self.live_hud_frame, 
            text="Detener ✕", 
            font=("Segoe UI", 10, "bold"),
            width=75, 
            height=24, 
            fg_color="#e84118", 
            hover_color="#c23616", 
            text_color="#ffffff",
            command=self.stop_live_talking
        )
        self.btn_live_stop.grid(row=0, column=3, padx=(4, 12), pady=(6, 2), sticky="e")
        
        self.lbl_live_transcript = ctk.CTkLabel(
            self.live_hud_frame, 
            text="", 
            font=("Segoe UI", 12, "italic"), 
            text_color="#ecf0f1", 
            anchor="w",
            wraplength=700
        )
        self.lbl_live_transcript.grid(row=1, column=0, columnspan=4, sticky="ew", padx=12, pady=(0, 6))

        # Attachment preview bar (shown only when image is attached)
        self.attach_preview_frame = ctk.CTkFrame(frame, fg_color="#091428", border_width=1, border_color="#00e5ff", height=38)
        self.attach_preview_frame.grid_columnconfigure(1, weight=1)
        
        self.lbl_attach_icon = ctk.CTkLabel(self.attach_preview_frame, text="📎 Imagen adjunta:", font=("Segoe UI", 11, "bold"), text_color="#00e5ff")
        self.lbl_attach_icon.grid(row=0, column=0, padx=(10, 5), pady=4)
        
        self.lbl_attach_name = ctk.CTkLabel(self.attach_preview_frame, text="", font=("Segoe UI", 11), text_color="#ecf0f1", anchor="w")
        self.lbl_attach_name.grid(row=0, column=1, sticky="w", padx=5, pady=4)
        
        self.btn_attach_remove = ctk.CTkButton(
            self.attach_preview_frame, 
            text="✕ Quitar", 
            font=("Segoe UI", 10, "bold"),
            width=65, 
            height=24, 
            fg_color="#e84118", 
            hover_color="#c23616", 
            text_color="#ffffff",
            command=self.remove_attached_image
        )
        self.btn_attach_remove.grid(row=0, column=2, padx=(5, 10), pady=4)

        # Input Area Frame
        input_frame = ctk.CTkFrame(frame, fg_color="transparent")
        input_frame.grid(row=5, column=0, sticky="ew", pady=(5, 0))
        input_frame.grid_columnconfigure(0, weight=0) # Attach button
        input_frame.grid_columnconfigure(1, weight=0) # Live Talk button
        input_frame.grid_columnconfigure(2, weight=1) # Chat Entry
        input_frame.grid_columnconfigure(3, weight=0) # Send button
        
        self.btn_attach = ctk.CTkButton(
            input_frame, 
            text="📷 Adjuntar", 
            font=("Segoe UI", 11, "bold"),
            fg_color="#101827", 
            hover_color="#1c2541",
            text_color="#00e5ff",
            border_width=1,
            border_color="#1b2538",
            width=90,
            height=40,
            command=self.open_image_picker
        )
        self.btn_attach.grid(row=0, column=0, sticky="w", padx=(0, 6))

        self.btn_live_talk = ctk.CTkButton(
            input_frame,
            text="🎙️ Live Talking",
            font=("Segoe UI", 11, "bold"),
            fg_color="#101827",
            hover_color="#1c2541",
            text_color="#00e5ff",
            border_width=1,
            border_color="#1b2538",
            width=115,
            height=40,
            command=self.toggle_live_talking
        )
        self.btn_live_talk.grid(row=0, column=1, sticky="w", padx=(0, 8))

        self.chat_input = ctk.CTkEntry(
            input_frame, 
            placeholder_text="Ingrese comando o active Live Talking para hablar en vivo...", 
            font=("Segoe UI", 13),
            fg_color="#0b0f19",
            border_color="#1b2538",
            height=40
        )
        self.chat_input.grid(row=0, column=2, sticky="ew", padx=(0, 10))
        self.chat_input.bind("<Return>", lambda event: self.send_user_message())
        
        self.btn_send = ctk.CTkButton(
            input_frame, 
            text="ENVIAR", 
            font=("Segoe UI", 12, "bold"),
            fg_color="#00a8ff",
            hover_color="#00c0ff",
            width=100,
            height=40,
            command=self.send_user_message
        )
        self.btn_send.grid(row=0, column=3, sticky="e")
        
        return frame

    def toggle_live_talking(self):
        """Toggles the continuous live talking session with J.A.R.V.I.S."""
        if not self.live_talking_active:
            self.start_live_talking()
        else:
            self.stop_live_talking()

    def start_live_talking(self):
        """Starts real-time voice capture, streaming transcription, AI reasoning and TTS output."""
        try:
            import sounddevice as sd
            import speech_recognition as sr
            import pyttsx3
        except ImportError as e:
            self.show_toast(f"Módulo faltante para Live Talking: {e}")
            return

        self.live_talking_active = True
        self.live_turn_busy = False
        self.live_is_capturing = False
        self.live_manual_force_send = False
        self.live_wake_active_until = 0.0
        self.live_force_send_event.clear()
        self.btn_live_talk.configure(
            text="🔴" if self._compact_ui_mode else "🔴 En Vivo",
            fg_color="#e84118",
            hover_color="#c23616",
            text_color="#ffffff",
            border_color="#ff4757"
        )
        self.live_hud_frame.grid(row=3, column=0, sticky="ew", pady=(2, 6))
        self.lbl_live_status.configure(text='🎙️ Calibrando ruido... Di "Jarvis" u "Oye Jarvis" para hablarle.')
        self.lbl_live_transcript.configure(text="")
        self.show_toast('Live Talking activo — Di "Jarvis" para hablarle.')

        threading.Thread(target=self._live_talking_loop, daemon=True).start()

    def stop_live_talking(self):
        """Stops the live voice conversation loop and immediately silences voice playback."""
        self.live_talking_active = False
        self.live_turn_busy = False
        self.live_is_capturing = False
        self.live_manual_force_send = False
        self.live_wake_active_until = 0.0
        self.live_force_send_event.clear()
        self.stop_current_speech()
        self.btn_live_talk.configure(
            text="🎙️" if self._compact_ui_mode else "🎙️ Live Talking",
            fg_color="#101827",
            hover_color="#1c2541",
            text_color="#00e5ff",
            border_color="#1b2538"
        )
        self.live_hud_frame.grid_forget()
        self.show_toast("Live Talking detenido.")

    def force_send_live_turn(self):
        """Immediately finalizes and sends the current spoken phrase without waiting for silence."""
        if self.live_talking_active and self.live_is_capturing:
            self.lbl_live_status.configure(text="📨 Procesando y enviando voz ahora...")
            self.live_manual_force_send = True
            self.live_force_send_event.set()
        elif self.chat_input.get().strip():
            self.send_user_message()
        else:
            self.show_toast("Aún no se ha detectado voz para enviar.")

    def _extract_wake_word_command(self, text):
        """
        Checks whether spoken text contains the wake word ('Jarvis' / 'Oye Jarvis' + phonetic variants).
        Returns (has_wake_word, cleaned_utterance_from_wake, command_after_wake).
        """
        if not text:
            return False, "", ""
        import re, unicodedata

        raw = str(text).strip()
        # Normalize accents while keeping original indices 1-to-1 for NFD base chars
        def _strip_accents(s):
            return "".join(ch for ch in unicodedata.normalize("NFD", s) if unicodedata.category(ch) != "Mn")

        norm = _strip_accents(raw).lower()
        # Match optional greeting right before wake word + wake word variants
        wake_regex = re.compile(
            r"(?:(?P<greet>\b(?:oye|hola|hey|ey|ei|ok|okey|a\s+ver|disculpa)\b[\s,.:;¡!]*))?"
            r"(?P<wake>\b(?:j\.?a\.?r\.?v\.?i\.?s\.?|jarvis|jarbis|yarvis|yarbis|harvis|llarvis|charvis|jarvi)\b)"
            r"[\s,.:;¡!¿?-]*",
            re.IGNORECASE
        )
        m = wake_regex.search(norm)
        if not m:
            return False, "", ""

        start_idx = m.start("greet") if m.group("greet") else m.start("wake")
        end_wake_idx = m.end()

        from_wake = raw[start_idx:].strip()
        after_wake = raw[end_wake_idx:].strip(" ,.:;¡!¿?-")

        if from_wake:
            from_wake = from_wake[0].upper() + from_wake[1:] if len(from_wake) > 1 else from_wake.upper()
        return True, from_wake, after_wake

    def _is_wake_bypass_active(self):
        """
        Returns True when Jarvis is actively awaiting an immediate spoken follow-up,
        or when the user disabled the Wake Word requirement in Settings.
        """
        if not self.config.get("wake_word_required", True):
            return True
        if time.time() < getattr(self, "live_wake_active_until", 0.0):
            return True
        if self.jarvis_ai and getattr(self.jarvis_ai, "awaiting_clarification", False):
            return True
        return False

    def _activate_wake_attention_window(self):
        """Responds briefly when user only says 'Jarvis' / 'Oye Jarvis' and opens a 15s command window."""
        self.live_turn_busy = True
        self._cancel_live_user_bubble()
        self.chat_input.delete(0, "end")

        def _ack_worker():
            try:
                ack_text = "¿Sí, señor? Le escucho."
                if self.live_talking_active:
                    self.after(0, lambda: self.lbl_live_status.configure(text="🔊 J.A.R.V.I.S.: ¿Sí, señor?"))
                    self.speak_text_sync(ack_text)
                    time.sleep(0.2)
                self.live_wake_active_until = time.time() + 15.0
                if self.live_talking_active:
                    self.after(0, lambda: self.lbl_live_status.configure(
                        text="🟢 J.A.R.V.I.S. atento (15s) — Diga su orden ahora..."
                    ))
                    self.after(0, lambda: self.lbl_live_transcript.configure(text=""))
            finally:
                self.live_turn_busy = False

        threading.Thread(target=_ack_worker, daemon=True).start()

    def stop_current_speech(self):
        """Immediately interrupts and silences active TTS audio playback."""
        try:
            import ctypes
            winmm = ctypes.windll.winmm
            alias = "jarvis_tts"
            winmm.mciSendStringW(f"stop {alias}", None, 0, None)
            winmm.mciSendStringW(f"close {alias}", None, 0, None)
        except Exception as e:
            logger.error(f"Error stopping TTS audio: {e}")

    def _update_live_hud(self, status, transcript):
        """Helper to update the Live HUD UI safely from background threads."""
        if status is not None:
            self.lbl_live_status.configure(text=status)
        if transcript is not None:
            self.lbl_live_transcript.configure(text=f'"{transcript}"' if transcript else "")

    def _ensure_live_user_bubble(self):
        """Creates an in-progress user chat bubble in real time as speech begins."""
        if self.live_user_bubble is not None:
            return

        bubble_outer = ctk.CTkFrame(self.chat_scroll, fg_color="transparent", height=10)
        bubble_outer.pack(fill="x", padx=10, pady=4)

        bubble = ctk.CTkFrame(
            bubble_outer,
            width=10,
            height=10,
            corner_radius=10,
            fg_color="#1e272e",
            border_width=1,
            border_color="#ffb300",
        )
        bubble.pack(side="right", padx=(50, 5))

        lbl_sender = ctk.CTkLabel(
            bubble, 
            text="Usuario  🎙️ (hablando...)", 
            font=("Segoe UI", 10, "bold"), 
            height=16,
            text_color="#ffb300"
        )
        lbl_sender.pack(anchor="w", padx=10, pady=(5, 1))

        lbl_text = ctk.CTkLabel(
            bubble,
            text="...",
            font=("Segoe UI", self.chat_font_size),
            text_color="#ecf0f1",
            justify="left",
            wraplength=self._chat_bubble_wrap
        )
        lbl_text.pack(anchor="w", padx=10, pady=(1, 6))
        self._bubble_text_labels.append(lbl_text)

        self.live_user_bubble = {
            "outer": bubble_outer,
            "bubble": bubble,
            "lbl_sender": lbl_sender,
            "lbl_text": lbl_text,
            "text": ""
        }
        self.after(50, lambda: self.chat_scroll._parent_canvas.yview_moveto(1.0))

    def _update_live_user_bubble(self, text):
        """Streams recognized words directly into the user chat bubble in real time."""
        if not text:
            return
        if self.live_user_bubble is None:
            self._ensure_live_user_bubble()

        self.live_user_bubble["text"] = text
        self.live_user_bubble["lbl_text"].configure(text=text)
        self.lbl_live_status.configure(text=f'🎙️ Hablando: "{text}"')
        self.lbl_live_transcript.configure(text=f'"{text}"')
        self.chat_input.delete(0, "end")
        self.chat_input.insert(0, text)
        self.chat_scroll._parent_canvas.yview_moveto(1.0)

    def _cancel_live_user_bubble(self):
        """Destroys temporary live user bubble if no intelligible words were spoken."""
        if self.live_user_bubble is not None:
            try:
                self.live_user_bubble["outer"].destroy()
            except Exception:
                pass
            self.live_user_bubble = None

    def _finalize_live_turn(self, final_text):
        """
        Finalizes user bubble after conversational pause, queries the AI while deferring actions,
        shows text + speaks response almost simultaneously, and THEN executes queued actions.
        """
        self.live_turn_busy = True
        self.live_is_capturing = False
        if self.live_user_bubble is not None:
            self.live_user_bubble["lbl_sender"].configure(text="Usuario")
            self.live_user_bubble["lbl_text"].configure(text=final_text)
            self.live_user_bubble = None
        else:
            self.add_chat_bubble("Usuario", final_text)

        self.chat_input.delete(0, "end")
        if self._pending_checkout_context is not None and self._try_handle_checkout_reply(final_text):
            self.live_turn_busy = False
            return

        self.lbl_live_status.configure(text="🤖 J.A.R.V.I.S. procesando respuesta...")
        self.lbl_live_transcript.configure(text=f'"{final_text}"')

        def ai_turn_worker():
            provider = self.config.get("ai_provider", "DeepSeek")
            pending_actions = []
            try:
                self._deferred_action_queue = []
                self._defer_actions_mode = True
                try:
                    if self.jarvis_ai:
                        self._current_user_raw_message = final_text
                        self._current_turn_was_clarifying = bool(getattr(self.jarvis_ai, "awaiting_clarification", False))
                        outbound_msg = self._augment_purchase_message_for_ai(final_text, self._current_turn_was_clarifying)
                        response = self.jarvis_ai.send_message(outbound_msg)
                        if hasattr(self, "chat_history_store") and self.chat_history_store:
                            self.chat_history_store.append_turn("user", final_text)
                            self.chat_history_store.append_turn("assistant", response)
                    else:
                        response = "Señor, no hay un modelo de IA configurado."
                except Exception as e:
                    logger.error(f"Error calling {provider}: {e}")
                    response = f"Lo siento, señor. He experimentado una anomalía en mi núcleo de comunicación ({provider}). Error: {str(e)}"
                finally:
                    self._current_user_raw_message = ""
                    self._current_turn_was_clarifying = False
                    self._defer_actions_mode = False
                    pending_actions = list(self._deferred_action_queue)
                    self._deferred_action_queue.clear()

                # Pre-prepare first TTS segment (~0.25s) so text bubble & voice start almost simultaneously!
                if self.live_talking_active:
                    prepared_tts = self._prepare_pipelined_tts(response)
                    self.after(0, lambda r=response: self.add_chat_bubble("J.A.R.V.I.S.", r))
                    self.after(0, lambda: self.lbl_live_status.configure(text="🔊 J.A.R.V.I.S. hablando..."))
                    self._play_pipelined_tts(prepared_tts)
                else:
                    self.after(0, lambda r=response: self.add_chat_bubble("J.A.R.V.I.S.", r))

                # ONLY AFTER responding in text & voice, start executing any queued actions!
                if pending_actions:
                    if self.live_talking_active:
                        self.after(0, lambda: self.lbl_live_status.configure(
                            text="⚡ J.A.R.V.I.S. ejecutando acciones solicitadas..."
                        ))
                    for act_fn in pending_actions:
                        try:
                            act_fn()
                        except Exception as ex_act:
                            logger.error(f"Error executing deferred action: {ex_act}")

                if self.live_talking_active:
                    time.sleep(0.3)
                    if self.live_talking_active and not (hasattr(self, "computer_agent") and self.computer_agent and self.computer_agent.is_running):
                        idle_msg = (
                            "🟢 Esperando su respuesta, señor..."
                            if (self.jarvis_ai and getattr(self.jarvis_ai, "awaiting_clarification", False))
                            else '🎙️ En escucha — Di "Jarvis" u "Oye Jarvis" para hablarme.'
                        )
                        self.after(0, lambda m=idle_msg: self.lbl_live_status.configure(text=m))
                        self.after(0, lambda: self.lbl_live_transcript.configure(text=""))
            finally:
                self.live_turn_busy = False

        threading.Thread(target=ai_turn_worker, daemon=True).start()

    def clean_text_for_speech(self, text):
        """Strips markdown formatting, code blocks and links so TTS sounds natural."""
        import re
        if not text:
            return ""
        # Remove code blocks
        clean = re.sub(r'```[\s\S]*?```', '', text)
        # Remove markdown links [title](url) -> title
        clean = re.sub(r'\[(.*?)\]\(.*?\)', r'\1', clean)
        # Remove formatting markdown symbols (*, _, #, ~, `)
        clean = re.sub(r'[`*_#~>]+', '', clean)
        # Remove redundant whitespace
        return ' '.join(clean.split())

    def _split_speech_chunks(self, clean_txt):
        """Splits speech into natural sentence chunks so the first sentence synthesizes in ~250ms."""
        import re
        if not clean_txt:
            return []
        raw_parts = [p.strip() for p in re.split(r'(?<=[.!?…:;])\s+', clean_txt) if p.strip()]
        if not raw_parts:
            return [clean_txt]
        merged = []
        buf = ""
        for part in raw_parts:
            if not buf:
                buf = part
            elif len(buf) < 22:
                buf = f"{buf} {part}"
            else:
                merged.append(buf)
                buf = part
        if buf:
            merged.append(buf)
        return merged

    def _synthesize_single_mp3(self, text_chunk, out_path):
        """Synthesizes a single text chunk to MP3 with Edge-TTS male neural voice (Jorge) and configured rate."""
        import asyncio, edge_tts
        tts_rate = str(self.config.get("tts_speed", "+0%") or "+0%")
        async def _gen():
            comm = edge_tts.Communicate(text_chunk, "es-MX-JorgeNeural", rate=tts_rate)
            await comm.save(out_path)
        asyncio.run(_gen())

    def _prepare_pipelined_tts(self, text, force_speak=False):
        """
        Synthesizes the first sentence immediately and launches background prefetch for remaining sentences,
        eliminating the gap between text bubble appearance and voice playback.
        """
        import tempfile, queue
        clean_txt = self.clean_text_for_speech(text)
        if not clean_txt or (not self.live_talking_active and not force_speak):
            return {"mode": "none", "clean_txt": clean_txt, "files_q": None, "count": 0}

        chunks = self._split_speech_chunks(clean_txt)
        files_q = queue.Queue()
        ts_tag = f"{os.getpid()}_{int(time.time() * 1000)}"

        first_mp3 = os.path.join(tempfile.gettempdir(), f"jarvis_tts_{ts_tag}_0.mp3")
        try:
            self._synthesize_single_mp3(chunks[0], first_mp3)
            files_q.put(first_mp3)
        except Exception as ex_edge:
            logger.warning(f"Edge-TTS first chunk failed ({ex_edge}), falling back to pyttsx3.")
            return {"mode": "pyttsx3", "clean_txt": clean_txt, "files_q": None, "count": 1}

        if len(chunks) > 1:
            def _prefetch_rest():
                for idx, ch in enumerate(chunks[1:], 1):
                    if not self.live_talking_active and not force_speak:
                        files_q.put(None)
                        return
                    mp3_i = os.path.join(tempfile.gettempdir(), f"jarvis_tts_{ts_tag}_{idx}.mp3")
                    try:
                        self._synthesize_single_mp3(ch, mp3_i)
                        files_q.put(mp3_i)
                    except Exception as ex_i:
                        logger.debug(f"Edge-TTS prefetch chunk {idx} error: {ex_i}")
                        files_q.put(None)
            threading.Thread(target=_prefetch_rest, daemon=True).start()

        return {"mode": "mci_pipeline", "clean_txt": clean_txt, "files_q": files_q, "count": len(chunks)}

    def _play_pipelined_tts(self, prepared, force_speak=False):
        """Plays pre-synthesized & prefetched TTS MP3 chunks sequentially via MCI with instant interruption."""
        if not prepared or prepared.get("mode") == "none":
            return

        if prepared.get("mode") == "pyttsx3":
            if not self.live_talking_active and not force_speak:
                return
            self.is_speaking_tts = True
            try:
                import pyttsx3
                engine = pyttsx3.init()
                engine.setProperty('rate', 165)
                engine.say(prepared.get("clean_txt", ""))
                engine.runAndWait()
            except Exception as ex_p:
                logger.error(f"TTS fallback failed: {ex_p}")
            finally:
                self.is_speaking_tts = False
            return

        import ctypes
        files_q = prepared["files_q"]
        total = prepared["count"]
        winmm = ctypes.windll.winmm
        alias = "jarvis_tts"
        buf = ctypes.create_unicode_buffer(128)
        played_files = []

        self.is_speaking_tts = True
        try:
            for _ in range(total):
                if not self.live_talking_active and not force_speak:
                    break
                try:
                    mp3_path = files_q.get(timeout=12.0)
                except Exception:
                    break
                if not mp3_path:
                    continue
                played_files.append(mp3_path)
                if (not self.live_talking_active and not force_speak) or not os.path.exists(mp3_path):
                    break

                abs_mp3 = os.path.abspath(mp3_path)
                winmm.mciSendStringW(f"close {alias}", None, 0, None)
                winmm.mciSendStringW(f'open "{abs_mp3}" type mpegvideo alias {alias}', None, 0, None)
                winmm.mciSendStringW(f"play {alias}", None, 0, None)

                while self.live_talking_active or force_speak:
                    winmm.mciSendStringW(f"status {alias} mode", buf, 128, None)
                    if buf.value != "playing":
                        break
                    time.sleep(0.03)

                winmm.mciSendStringW(f"stop {alias}", None, 0, None)
                winmm.mciSendStringW(f"close {alias}", None, 0, None)
        except Exception as ex_play:
            logger.error(f"Error playing pipelined TTS via MCI: {ex_play}")
        finally:
            self.is_speaking_tts = False
            # Clean up any generated temp MP3s (including queued ones)
            while not files_q.empty():
                try:
                    rem = files_q.get_nowait()
                    if rem:
                        played_files.append(rem)
                except Exception:
                    break
            for fp in played_files:
                try:
                    if fp and os.path.exists(fp):
                        os.remove(fp)
                except Exception:
                    pass

    def speak_text_sync(self, text):
        """Speaks text aloud using pipelined male Spanish voice (Jorge) with instant interruption."""
        prepared = self._prepare_pipelined_tts(text)
        self._play_pipelined_tts(prepared)

    def _live_talking_loop(self):
        """
        Upgraded Live Talking loop:
        - Spectral Formant & Tonality VAD (200-3800 Hz) + Adaptive Minimum-Statistics Noise Floor
        - Immune to 50/60Hz electrical hum, AC/fan rumble, and laptop microphone broadband hiss
        - 350ms pre-roll ring buffer so initial syllables are never clipped
        - STFT Wiener spectral denoising + 16 kHz wideband resampling + multi-locale Spanish STT (es-MX)
        - Conversational 1.8s silence auto-send + instant manual send support
        """
        import sounddevice as sd
        import numpy as np
        import io, wave, time, queue
        from collections import deque
        import speech_recognition as sr

        # Detect native microphone hardware sample rate
        try:
            dev = sd.query_devices(kind='input')
            fs = int(dev.get('default_samplerate', 44100))
        except Exception:
            fs = 44100

        # Use fixed 50ms blocks (~20 Hz FFT bin resolution) for accurate spectral voice/noise separation
        block_samples = max(512, int(fs * 0.05))
        audio_q = queue.Queue()

        def audio_cb(indata, frames, time_info, status):
            if self.live_talking_active:
                audio_q.put(indata.copy())

        def analyze_voice_chunk(chunk_int16, noise_floor):
            """
            Evaluates whether a 50ms audio chunk contains human speech vs ambient noise.
            Combines Parseval-normalized 200-3800 Hz RMS, non-hum spectral ratio (>=160 Hz),
            Wiener spectral flatness, and spectral crest factor.
            """
            flat_f = chunk_int16.flatten().astype(np.float32)
            n_s = len(flat_f)
            if n_s < 128:
                return False, 0.0
            flat_f -= np.mean(flat_f)
            spec = np.abs(np.fft.rfft(flat_f)) + 1e-6
            freqs = np.fft.rfftfreq(n_s, 1.0 / fs)

            voice_mask = (freqs >= 200) & (freqs <= 3800)
            non_hum_mask = (freqs >= 160)
            if not np.any(voice_mask):
                return False, 0.0

            v_spec = spec[voice_mask]
            nh_spec = spec[non_hum_mask]

            # Parseval-normalized time-domain equivalent RMS in int16 scale [0..32767]
            v_rms = float(np.sqrt(2.0 * np.sum((v_spec / n_s) ** 2)))
            v_energy = float(np.sum(v_spec ** 2))
            nh_energy = float(np.sum(nh_spec ** 2)) + 1e-9
            v_ratio = v_energy / nh_energy

            # Spectral flatness (geom_mean / arith_mean): speech formants are peaky (<0.50), fan hiss is flat (>0.58)
            flatness = float(np.exp(np.mean(np.log(v_spec))) / (np.mean(v_spec) + 1e-9))
            crest = float(np.percentile(v_spec, 95) / (np.mean(v_spec) + 1e-9))

            snr = v_rms / max(noise_floor, 4.5)
            has_tonality = (flatness < 0.52) or (crest > 2.75)
            min_voice_rms = max(7.5, noise_floor * 1.65)
            is_voice = (v_rms > min_voice_rms) and (v_ratio > 0.22) and (
                (snr > 1.75 and has_tonality) or (snr > 3.50 and flatness < 0.64)
            )
            return is_voice, v_rms

        # Measure baseline ambient noise for 0.4s to seed adaptive noise floor
        ambient_frames = []
        try:
            with sd.InputStream(samplerate=fs, blocksize=block_samples, channels=1, dtype='int16', callback=audio_cb):
                sd.sleep(400)
                while not audio_q.empty():
                    ambient_frames.append(audio_q.get())
        except Exception as e:
            logger.error(f"Error initializing microphone stream: {e}")
            self.after(0, lambda: self.show_toast(f"Error de micrófono: {e}"))
            self.after(0, self.stop_live_talking)
            return

        amb_v_rms_list = []
        for af in ambient_frames:
            _, vr = analyze_voice_chunk(af, 15.0)
            if vr > 0:
                amb_v_rms_list.append(vr)

        adaptive_noise_floor = max(4.5, float(np.median(amb_v_rms_list)) if amb_v_rms_list else 8.0)
        logger.info(
            f"Live Talking started -> SR: {fs} Hz, Block: {block_samples}, "
            f"Initial Voice-Band Noise Floor: {adaptive_noise_floor:.2f}"
        )

        recognizer = sr.Recognizer()
        recognizer.energy_threshold = 150
        recognizer.dynamic_energy_threshold = False

        def enhance_speech_audio(raw_int16, sample_rate):
            """
            1. Removes DC offset, <120Hz electrical hum/fan rumble, and >7500Hz hiss
            2. Bandlimited FFT resample to 16000 Hz (optimal wideband rate for Google STT, 3x faster upload)
            3. Vectorized STFT Wiener spectral denoising to attenuate stationary background noise inside speech band
            4. Dynamic peak normalization to 24000 int16
            """
            x = raw_int16.astype(np.float32)
            if len(x) < 512:
                return raw_int16, sample_rate
            try:
                x -= np.mean(x)
                target_fs = 16000
                n_in = len(x)
                spec = np.fft.rfft(x)
                freqs = np.fft.rfftfreq(n_in, 1.0 / sample_rate)

                hp = np.clip((freqs - 70.0) / 70.0, 0.0, 1.0) ** 2
                lp = np.clip((7600.0 - freqs) / 600.0, 0.0, 1.0)
                spec *= (hp * lp)

                if sample_rate != target_fs:
                    n_out = max(512, int(round(n_in * target_fs / sample_rate)))
                    n_bins_out = n_out // 2 + 1
                    spec_out = np.zeros(n_bins_out, dtype=np.complex64)
                    copy_bins = min(len(spec), n_bins_out)
                    spec_out[:copy_bins] = spec[:copy_bins] * (n_out / n_in)
                    y = np.fft.irfft(spec_out, n=n_out)
                else:
                    y = np.fft.irfft(spec, n=n_in)
                    target_fs = sample_rate

                # STFT Wiener spectral subtraction for stationary room/fan noise
                win_len = 512  # 32ms @ 16kHz
                hop = 256      # 16ms hop
                if len(y) >= win_len * 4:
                    pad = win_len
                    y_pad = np.pad(y, (pad, pad), mode='reflect')
                    n_frames = 1 + (len(y_pad) - win_len) // hop
                    idx = np.arange(win_len)[None, :] + hop * np.arange(n_frames)[:, None]
                    frames = y_pad[idx]
                    win = np.hanning(win_len).astype(np.float32)
                    stft = np.fft.rfft(frames * win[None, :], axis=1)
                    mag = np.abs(stft)
                    noise_est = np.percentile(mag, 15, axis=0, keepdims=True)
                    snr_post = (mag ** 2) / (noise_est ** 2 * 2.0 + 1e-6)
                    gain = np.clip(snr_post / (1.0 + snr_post), 0.18, 1.0)
                    frames_out = np.fft.irfft(stft * gain, n=win_len, axis=1) * win[None, :]
                    y_out = np.zeros(len(y_pad), dtype=np.float32)
                    win_sum = np.zeros(len(y_pad), dtype=np.float32)
                    win_sq = win ** 2
                    for i in range(n_frames):
                        s = i * hop
                        y_out[s:s + win_len] += frames_out[i]
                        win_sum[s:s + win_len] += win_sq
                    y = (y_out / np.maximum(win_sum, 1e-6))[pad:pad + len(y)]

                peak = float(np.max(np.abs(y)))
                if peak > 15.0:
                    norm_gain = min(24000.0 / peak, 10.0)
                    y = np.clip(y * norm_gain, -32767.0, 32767.0)
                return y.astype(np.int16), target_fs
            except Exception as ef:
                logger.debug(f"Audio enhancement fallback: {ef}")
                return raw_int16, sample_rate

        def frames_to_audio_record(frames_list):
            raw = np.concatenate(frames_list, axis=0).flatten()
            clean_audio, out_sr = enhance_speech_audio(raw, fs)
            bio = io.BytesIO()
            with wave.open(bio, 'wb') as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(out_sr)
                wf.writeframes(clean_audio.tobytes())
            bio.seek(0)
            with sr.AudioFile(bio) as src:
                return recognizer.record(src)

        from speech_recognition.recognizers.google import recognize_legacy
        https_stt_endpoint = "https://www.google.com/speech-api/v2/recognize"

        def recognize_stt(rec_audio, primary_only=False):
            """
            Multi-locale Spanish Speech-to-Text over HTTPS with confidence ranking and transient retry.
            Uses explicit HTTPS endpoint because SpeechRecognition's default HTTP URL triggers WinError 10054 resets.
            """
            locales = ["es-MX"] if primary_only else ["es-MX", "es-US", "es-ES"]
            for lang in locales:
                for attempt in range(2):
                    try:
                        res = recognize_legacy(
                            recognizer,
                            rec_audio,
                            language=lang,
                            show_all=True,
                            endpoint=https_stt_endpoint,
                        )
                        if isinstance(res, dict) and res.get("alternative"):
                            alts = res["alternative"]
                            best = max(alts, key=lambda a: float(a.get("confidence", 0.0)))
                            txt = str(best.get("transcript", "")).strip()
                            if not txt and alts:
                                txt = str(alts[0].get("transcript", "")).strip()
                            if txt:
                                return txt[0].upper() + txt[1:] if len(txt) > 1 else txt.upper()
                        elif isinstance(res, str) and res.strip():
                            txt = res.strip()
                            return txt[0].upper() + txt[1:] if len(txt) > 1 else txt.upper()
                        break
                    except sr.UnknownValueError:
                        break
                    except (ConnectionResetError, TimeoutError, OSError, sr.RequestError) as net_err:
                        if attempt == 0:
                            time.sleep(0.12)
                            continue
                        logger.warning(f"Google HTTPS STT warning ({lang}): {net_err}")
                        break
                    except Exception as ex:
                        logger.debug(f"STT attempt error ({lang}): {ex}")
                        break
            return ""

        pre_roll = deque(maxlen=7)         # ~350ms pre-speech ring buffer so first syllable is never cut
        rms_window = deque(maxlen=80)      # ~4.0s rolling window for minimum-statistics noise tracking
        speech_frames = []
        speech_sample_count = 0
        is_speaking = False
        speech_start_time = None
        last_speech_time = None
        last_interim_time = 0.0
        current_live_text = ""
        interim_in_progress = False
        voice_streak = 0
        silence_timeout = 1.8              # Natural 1.8s conversational pause
        max_utterance_seconds = 28.0       # Safety guard against endless open turns

        try:
            with sd.InputStream(samplerate=fs, blocksize=block_samples, channels=1, dtype='int16', callback=audio_cb):
                self.after(0, lambda: self.lbl_live_status.configure(
                    text='🎙️ En escucha — Di "Jarvis" u "Oye Jarvis" para hablarme.'
                ))

                while self.live_talking_active:
                    # Pause mic capture while Jarvis is speaking/responding to prevent speaker echo loopback
                    if self.live_turn_busy or self.is_speaking_tts:
                        while not audio_q.empty():
                            try:
                                audio_q.get_nowait()
                            except queue.Empty:
                                break
                        is_speaking = False
                        self.live_is_capturing = False
                        voice_streak = 0
                        speech_frames.clear()
                        speech_sample_count = 0
                        pre_roll.clear()
                        self.live_force_send_event.clear()
                        time.sleep(0.04)
                        continue

                    try:
                        block = audio_q.get(timeout=0.08)
                    except queue.Empty:
                        if is_speaking and self.live_force_send_event.is_set():
                            block = np.zeros((block_samples, 1), dtype=np.int16)
                        else:
                            continue

                    now = time.time()
                    is_voice_chunk, v_rms = analyze_voice_chunk(block, adaptive_noise_floor)
                    if v_rms > 0:
                        rms_window.append(v_rms)

                    force_send_now = self.live_force_send_event.is_set()

                    if is_voice_chunk and not force_send_now:
                        voice_streak += 1
                        if not is_speaking:
                            if voice_streak >= 2:
                                is_speaking = True
                                self.live_is_capturing = True
                                speech_start_time = now
                                last_speech_time = now
                                # Prepend 350ms pre-roll so beginning of first word is intact
                                speech_frames = list(pre_roll) + [block]
                                speech_sample_count = sum(len(b) for b in speech_frames)
                                pre_roll.clear()
                                if self._is_wake_bypass_active():
                                    self.after(0, self._ensure_live_user_bubble)
                                    self.after(0, lambda: self.lbl_live_status.configure(text="🟢 Escuchando su orden..."))
                                else:
                                    self.after(0, lambda: self.lbl_live_status.configure(
                                        text='🎙️ Voz detectada — verificando palabra clave "Jarvis"...'
                                    ))
                            else:
                                pre_roll.append(block)
                        else:
                            last_speech_time = now
                            speech_frames.append(block)
                            speech_sample_count += len(block)

                        # Real-time interim streaming every ~0.9s once >= 0.55s of speech is buffered
                        if (
                            is_speaking
                            and speech_sample_count >= int(fs * 0.55)
                            and (now - last_interim_time > 0.9)
                            and not interim_in_progress
                        ):
                            last_interim_time = now
                            interim_in_progress = True
                            snapshot_frames = list(speech_frames)

                            def do_interim(snap):
                                nonlocal current_live_text, interim_in_progress
                                try:
                                    rec = frames_to_audio_record(snap)
                                    txt = recognize_stt(rec, primary_only=True)
                                    if txt and self.live_talking_active and not self.live_turn_busy:
                                        current_live_text = txt
                                        has_wake, clean_w, _ = self._extract_wake_word_command(txt)
                                        if has_wake:
                                            self.after(0, lambda t=clean_w: self._update_live_user_bubble(t))
                                        elif self._is_wake_bypass_active():
                                            self.after(0, lambda t=txt: self._update_live_user_bubble(t))
                                        else:
                                            short_ig = (txt[:42] + "...") if len(txt) > 42 else txt
                                            self.after(0, lambda s=short_ig: self.lbl_live_status.configure(
                                                text=f'🔇 Sin "Jarvis" (ignorado): "{s}"'
                                            ))
                                except Exception:
                                    pass
                                finally:
                                    interim_in_progress = False

                            threading.Thread(target=do_interim, args=(snapshot_frames,), daemon=True).start()

                    else:
                        voice_streak = 0
                        # Continuously adapt noise floor on non-voice chunks
                        if v_rms > 0 and not force_send_now:
                            adaptive_noise_floor = 0.92 * adaptive_noise_floor + 0.08 * v_rms
                            if len(rms_window) >= 30:
                                min_stat = float(np.percentile(rms_window, 20))
                                adaptive_noise_floor = max(adaptive_noise_floor, min_stat * 0.95)
                            adaptive_noise_floor = min(max(adaptive_noise_floor, 4.5), 600.0)

                        if is_speaking:
                            speech_frames.append(block)
                            speech_sample_count += len(block)
                            silence_duration = now - last_speech_time
                            utterance_age = now - (speech_start_time or now)

                            # Responsive decimal countdown on the HUD (only highlight send if wake word or bypass active)
                            secs_left = max(0.0, silence_timeout - silence_duration)
                            if secs_left > 0 and not force_send_now:
                                has_w_interim, _, _ = self._extract_wake_word_command(current_live_text)
                                if has_w_interim or self._is_wake_bypass_active():
                                    self.after(0, lambda s=secs_left: self.lbl_live_status.configure(
                                        text=f"⏳ Pausa detectada... enviando a J.A.R.V.I.S. en {s:.1f}s"
                                    ))

                            # Auto-evaluate after 1.8s pause, manual 'Enviar ya', or max utterance cap
                            if force_send_now or silence_duration >= silence_timeout or utterance_age >= max_utterance_seconds:
                                manual_override = bool(self.live_manual_force_send)
                                self.live_manual_force_send = False
                                self.live_force_send_event.clear()
                                is_speaking = False
                                self.live_is_capturing = False
                                last_speech_time = None
                                speech_start_time = None
                                final_turn_frames = list(speech_frames)
                                speech_frames.clear()
                                speech_sample_count = 0

                                # Trim trailing silent blocks (keep ~0.35s tail) for faster, cleaner STT
                                if not force_send_now and silence_duration >= silence_timeout:
                                    trim_blocks = max(0, int((silence_timeout - 0.35) / 0.05))
                                    if len(final_turn_frames) > trim_blocks + 6:
                                        final_turn_frames = final_turn_frames[:-trim_blocks]

                                final_text = current_live_text
                                try:
                                    rec_final = frames_to_audio_record(final_turn_frames)
                                    parsed = recognize_stt(rec_final, primary_only=False)
                                    if parsed:
                                        final_text = parsed
                                except Exception as ex:
                                    logger.info(f"Final pass fallback to interim: {ex}")

                                current_live_text = ""
                                if final_text:
                                    has_wake, cleaned_cmd, after_wake = self._extract_wake_word_command(final_text)
                                    if has_wake:
                                        if after_wake:
                                            # Wake word + command in same phrase -> respond!
                                            self.live_wake_active_until = 0.0
                                            self.after(0, lambda t=cleaned_cmd: self._finalize_live_turn(t))
                                        else:
                                            # User said ONLY "Jarvis" / "Oye Jarvis" -> acknowledge & open 15s window!
                                            self.after(0, self._activate_wake_attention_window)
                                    elif self._is_wake_bypass_active() or manual_override:
                                        # Active follow-up window, answering Jarvis's question, or manual 'Enviar ya'
                                        self.live_wake_active_until = 0.0
                                        self.after(0, lambda t=final_text: self._finalize_live_turn(t))
                                    else:
                                        # Spoken phrase did NOT mention Jarvis -> silently ignore!
                                        self.after(0, self._cancel_live_user_bubble)
                                        self.after(0, lambda: self.lbl_live_status.configure(
                                            text='🎙️ En escucha — Di "Jarvis" u "Oye Jarvis" para hablarme.'
                                        ))
                                        self.after(0, lambda: self.lbl_live_transcript.configure(text=""))
                                else:
                                    self.after(0, self._cancel_live_user_bubble)
                                    self.after(0, lambda: self.lbl_live_status.configure(
                                        text='🎙️ En escucha — Di "Jarvis" u "Oye Jarvis" para hablarme.'
                                    ))
                        else:
                            self.live_force_send_event.clear()
                            pre_roll.append(block)

                    # Also check max utterance cap even during sustained audio
                    if is_speaking and speech_start_time and (now - speech_start_time >= max_utterance_seconds):
                        self.live_force_send_event.set()

        except Exception as e:
            logger.error(f"Live Talking loop exception: {e}")
            if self.live_talking_active:
                self.after(0, lambda: self.show_toast(f"Error en Live Talking: {e}"))
                self.after(0, self.stop_live_talking)

    def open_image_picker(self):
        """Allows user to select an image from disk to attach to the chat message."""
        from tkinter import filedialog
        file_path = filedialog.askopenfilename(
            title="Seleccionar imagen para J.A.R.V.I.S.",
            filetypes=[
                ("Archivos de imagen", "*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.gif"),
                ("Todos los archivos", "*.*")
            ]
        )
        if file_path:
            self.attached_image_path = file_path
            size_kb = os.path.getsize(file_path) // 1024
            self.lbl_attach_name.configure(text=f"{os.path.basename(file_path)} ({size_kb} KB)")
            self.attach_preview_frame.grid(row=4, column=0, sticky="ew", pady=(2, 4))
            self.show_toast("Imagen adjuntada")

    def remove_attached_image(self):
        """Removes the currently attached image from the draft."""
        self.attached_image_path = None
        self.attach_preview_frame.grid_forget()

    def open_image_viewer(self, filepath):
        """Opens an image in the system's default viewer."""
        try:
            if filepath and os.path.exists(filepath):
                os.startfile(filepath)
        except Exception as e:
            logger.error(f"Error opening image in viewer: {e}")

    def add_chat_bubble(self, sender, text, image_path=None):
        """Adds a beautiful chat bubble aligned based on the sender, with optional image thumbnail."""
        align = "w" if sender == "J.A.R.V.I.S." else "e"
        bg_col = "#0d1b2a" if sender == "J.A.R.V.I.S." else "#1e272e"
        border_col = "#00e5ff" if sender == "J.A.R.V.I.S." else "#ffb300"
        text_col = "#00e5ff" if sender == "J.A.R.V.I.S." else "#ffb300"
        
        bubble_outer = ctk.CTkFrame(self.chat_scroll, fg_color="transparent", height=10)
        bubble_outer.pack(fill="x", padx=10, pady=4)
        
        bubble = ctk.CTkFrame(
            bubble_outer,
            width=10,
            height=10,
            corner_radius=10,
            fg_color=bg_col,
            border_width=1,
            border_color=border_col,
        )
        bubble.pack(side="left" if sender == "J.A.R.V.I.S." else "right", padx=(5, 50) if sender == "J.A.R.V.I.S." else (50, 5))
        
        # Name tag
        lbl_sender = ctk.CTkLabel(bubble, text=sender, font=("Segoe UI", 10, "bold"), height=16, text_color=text_col)
        lbl_sender.pack(anchor="w", padx=10, pady=(5, 1))
        
        # Display image thumbnail if present
        if image_path and os.path.exists(image_path):
            try:
                from PIL import Image
                pil_img = Image.open(image_path)
                orig_w, orig_h = pil_img.size
                max_w, max_h = 300, 240
                scale = min(max_w / orig_w, max_h / orig_h, 1.0)
                thumb_w = max(1, int(orig_w * scale))
                thumb_h = max(1, int(orig_h * scale))
                
                ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(thumb_w, thumb_h))
                img_container = ctk.CTkFrame(bubble, fg_color="#050a14", corner_radius=6, border_width=1, border_color="#1c2541")
                img_container.pack(anchor="w", padx=12, pady=(2, 4))
                
                lbl_img = ctk.CTkLabel(img_container, image=ctk_img, text="", cursor="hand2")
                lbl_img.image = ctk_img  # Keep reference
                lbl_img.pack(padx=3, pady=3)
                lbl_img.bind("<Button-1>", lambda e, p=image_path: self.open_image_viewer(p))
                
                lbl_hint = ctk.CTkLabel(
                    bubble, 
                    text=f"🔍 {os.path.basename(image_path)} (clic para abrir)", 
                    font=("Consolas", 9), 
                    text_color="#00e5ff" if sender == "J.A.R.V.I.S." else "#ffb300",
                    cursor="hand2"
                )
                lbl_hint.pack(anchor="w", padx=12, pady=(0, 4))
                lbl_hint.bind("<Button-1>", lambda e, p=image_path: self.open_image_viewer(p))
            except Exception as ex:
                logger.error(f"Error rendering image in bubble: {ex}")

        # Rich Markdown text widget (renders **bold**, *italic*, `code`, headings, lists, links cleanly)
        if text:
            fg_txt = "#e8f1f8" if sender == "J.A.R.V.I.S." else "#ecf0f1"
            lbl_text = MarkdownBubbleText(
                bubble,
                markdown_text=text,
                pt_size=self.chat_font_size,
                wrap_px=self._chat_bubble_wrap,
                bg_color=bg_col,
                fg_color=fg_txt,
                accent_color=text_col,
                scroll_canvas=getattr(self.chat_scroll, "_parent_canvas", None),
                on_double_click=lambda e, t=text: self.copy_to_clipboard(t),
            )
            lbl_text.pack(anchor="w", padx=10, pady=(1, 6))
            self._bubble_text_labels.append(lbl_text)

            # Double click on bubble frame also copies text
            bubble.bind("<Double-1>", lambda e, t=text: self.copy_to_clipboard(t))
        else:
            bubble.pack_configure(pady=(0, 4))
        
        # Scroll to bottom
        self.after(50, lambda: self.chat_scroll._parent_canvas.yview_moveto(1.0))

    def clear_conversation_history(self):
        """Clears active conversation bubbles and chat_history.json while preserving permanent user memory."""
        if hasattr(self, "chat_history_store") and self.chat_history_store:
            self.chat_history_store.clear()
        if self.jarvis_ai and hasattr(self.jarvis_ai, "reset_chat"):
            self.jarvis_ai.reset_chat()
        if hasattr(self, "chat_scroll"):
            for w in self.chat_scroll.winfo_children():
                w.destroy()
        self._bubble_text_labels = []
        self.live_user_bubble = None
        self.add_chat_bubble("J.A.R.V.I.S.", "Historial de conversación limpiado, **Señor**. Tu memoria permanente sigue intacta. ¿En qué puedo asistirle?")
        self.show_toast("Conversación reiniciada")

    def copy_to_clipboard(self, text):
        self.clipboard_clear()
        self.clipboard_append(text)
        # Visual hint
        self.show_toast("Texto copiado al portapapeles")

    def show_toast(self, text):
        toast = ctk.CTkToplevel(self)
        toast.geometry("250x40")
        toast.overrideredirect(True)
        toast.configure(fg_color="#0a0f1d")
        
        # Center toast
        x = self.winfo_x() + (self.winfo_width() - 250) // 2
        y = self.winfo_y() + self.winfo_height() - 100
        toast.geometry(f"+{x}+{y}")
        
        lbl = ctk.CTkLabel(toast, text=text, font=("Segoe UI", 12, "bold"), text_color="#00e5ff")
        lbl.pack(expand=True)
        
        # Fade out
        self.after(1500, toast.destroy)

    def _send_windows_native_toast(self, title, message):
        """Dispatches a native Windows 10/11 OS Toast Notification via WinRT in a hidden background process."""
        if os.name != "nt":
            return
        import subprocess
        ps_script = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null; "
            "$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
            "$textNodes = $template.GetElementsByTagName('text'); "
            "$textNodes.Item(0).AppendChild($template.CreateTextNode($env:JARVIS_TOAST_TITLE)) | Out-Null; "
            "$textNodes.Item(1).AppendChild($template.CreateTextNode($env:JARVIS_TOAST_BODY)) | Out-Null; "
            "$toast = [Windows.UI.Notifications.ToastNotification]::new($template); "
            "$appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe'; "
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)"
        )
        env = os.environ.copy()
        env["JARVIS_TOAST_TITLE"] = str(title)[:100]
        env["JARVIS_TOAST_BODY"] = str(message)[:220]
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_script],
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=8,
                check=False
            )
        except Exception as ex:
            logger.debug(f"Native Windows toast skipped: {ex}")

    def _show_completion_banner(self, title, message, level="success"):
        """Displays a sleek topmost Stark notification card in the top-right corner of the screen."""
        try:
            accent_map = {
                "success": "#2ed573",
                "warning": "#ffa502",
                "error": "#ff4757",
                "info": "#00e5ff",
            }
            border_col = accent_map.get(level, "#00e5ff")
            short_msg = str(message).strip()
            if len(short_msg) > 150:
                short_msg = short_msg[:147] + "..."

            banner = ctk.CTkToplevel(self)
            banner.overrideredirect(True)
            banner.attributes("-topmost", True)
            banner.configure(fg_color="#071526")

            w, h = 370, 92
            sw = self.winfo_screenwidth()
            x = max(20, sw - w - 24)
            y = 28
            banner.geometry(f"{w}x{h}+{x}+{y}")

            card = ctk.CTkFrame(
                banner,
                fg_color="#071526",
                border_width=2,
                border_color=border_col,
                corner_radius=10
            )
            card.pack(fill="both", expand=True)

            hdr = ctk.CTkFrame(card, fg_color="transparent")
            hdr.pack(fill="x", padx=12, pady=(8, 2))

            lbl_title = ctk.CTkLabel(
                hdr,
                text=title,
                font=("Segoe UI", 12, "bold"),
                text_color=border_col,
                anchor="w"
            )
            lbl_title.pack(side="left", fill="x", expand=True)

            def _dismiss():
                try:
                    if banner.winfo_exists():
                        banner.destroy()
                except Exception:
                    pass

            btn_close = ctk.CTkButton(
                hdr,
                text="✕",
                width=22,
                height=20,
                corner_radius=6,
                fg_color="transparent",
                hover_color="#1b2538",
                text_color="#a5b1c2",
                font=("Segoe UI", 11, "bold"),
                command=_dismiss
            )
            btn_close.pack(side="right")

            lbl_body = ctk.CTkLabel(
                card,
                text=short_msg,
                font=("Segoe UI", 11),
                text_color="#ecf0f1",
                justify="left",
                anchor="w",
                wraplength=340
            )
            lbl_body.pack(fill="x", padx=12, pady=(0, 8))

            self.after(5500, _dismiss)
        except Exception as ex:
            logger.debug(f"Error showing Stark completion banner: {ex}")

    def notify_task_completion(self, title, message, level="success"):
        """Sends both a native Windows desktop notification and an on-screen Stark HUD banner."""
        if not self.config.get("desktop_notifications", True):
            return
        threading.Thread(
            target=self._send_windows_native_toast,
            args=(title, message),
            daemon=True
        ).start()
        self.after(0, lambda: self._show_completion_banner(title, message, level=level))

    def _watch_script_process(self, proc, app_display_name):
        """Monitors an authorized background script and notifies the user as soon as it finishes."""
        def _watcher():
            try:
                rc = proc.wait()
                if rc == 0:
                    self.console_log(f"Nueva aplicación/script finalizado con éxito: '{app_display_name}'")
                    self.notify_task_completion(
                        "✅ J.A.R.V.I.S. — Script Finalizado",
                        f"El script '{app_display_name}' terminó de ejecutarse correctamente.",
                        level="success"
                    )
                else:
                    self.console_log(f"Advertencia: El script '{app_display_name}' finalizó con código {rc}.")
                    self.notify_task_completion(
                        "⚠️ J.A.R.V.I.S. — Script Finalizado",
                        f"El script '{app_display_name}' terminó con código de salida {rc}.",
                        level="warning"
                    )
            except Exception as ex:
                logger.debug(f"Script watcher error for {app_display_name}: {ex}")

        threading.Thread(target=_watcher, daemon=True).start()

    def send_suggestion(self, text):
        self.chat_input.delete(0, "end")
        self.chat_input.insert(0, text)
        self.send_user_message()

    def send_user_message(self):
        # If user presses Enter or clicks ENVIAR while speaking in Live Talking, flush the full spoken audio turn
        if self.live_talking_active and self.live_is_capturing and not self.attached_image_path:
            self.force_send_live_turn()
            return

        message = self.chat_input.get().strip()
        image_to_send = self.attached_image_path
        
        if not message and not image_to_send:
            return
            
        self.chat_input.delete(0, "end")
        self.remove_attached_image()
        
        if image_to_send:
            self.last_image_path = image_to_send

        if self.live_user_bubble is not None:
            self._cancel_live_user_bubble()
            
        self.add_chat_bubble("Usuario", message, image_path=image_to_send)

        # Si hay un carrito esperando confirmación de pago y el usuario escribe "confirmar" o "cancelar", procesarlo directo
        if not image_to_send and self._pending_checkout_context is not None:
            if self._try_handle_checkout_reply(message):
                return
        
        if not self.jarvis_ai:
            provider = self.config.get("ai_provider", "DeepSeek")
            self.add_chat_bubble(
                "J.A.R.V.I.S.", 
                f"Señor, no puedo procesar su solicitud. La clave de API de {provider} no está configurada. "
                "Por favor, diríjase a la pestaña de Configuración para ingresarla."
            )
            return
            
        # UI Feedback during processing
        self.btn_send.configure(state="disabled", text="PENSANDO...")
        
        # Run API request in background thread
        threading.Thread(
            target=self.process_ai_response, 
            args=(message, image_to_send), 
            daemon=True
        ).start()

    def _augment_purchase_message_for_ai(self, message: str, was_clarifying: bool) -> str:
        """
        Refuerza con precisión determinista si J.A.R.V.I.S. debe preguntar primero (orden genérica)
        o actuar de inmediato sin preguntar nada (orden específica).
        """
        if not message or was_clarifying:
            return message
        mem_txt = (self.config.get("about_me", "") or "") + "\n" + (
            self.memory_store.format_for_prompt() if hasattr(self, "memory_store") else ""
        )
        is_ambig, cat, suggested_q = PurchaseSpecificityAnalyzer.check_ambiguous_purchase(message, memory_text=mem_txt)
        if is_ambig:
            return (
                f"{message}\n\n"
                f"[DIRECTIVA DE ESPECIFICIDAD STARK: El usuario pidió '{cat}' de manera general y existen muchas opciones. "
                f"ESTÁ PROHIBIDO invocar `control_computer` o abrir aplicaciones todavía. "
                f"Respóndele únicamente por chat de forma breve preguntándole: {suggested_q}]"
            )
        if PurchaseSpecificityAnalyzer.is_purchase_intent(message):
            return (
                f"{message}\n\n"
                "[DIRECTIVA DE ESPECIFICIDAD STARK: El usuario YA fue específico sobre lo que desea pedir/comprar. "
                "PROHIBIDO hacerle preguntas previas. Invoca DE INMEDIATO `control_computer` (usando 'Chrome' si es compra web) "
                "indicando que busque y agregue ese producto exacto al carrito y se detenga en el resumen del carrito para pedir confirmación de pago.]"
            )
        return message

    def process_ai_response(self, message, image_path=None):
        provider = self.config.get("ai_provider", "DeepSeek")
        pending_actions = []
        try:
            if self.live_talking_active:
                self._deferred_action_queue = []
                self._defer_actions_mode = True
            try:
                self._turn_image_path = image_path
                self._current_user_raw_message = message
                self._current_turn_was_clarifying = bool(getattr(self.jarvis_ai, "awaiting_clarification", False))
                outbound_msg = self._augment_purchase_message_for_ai(message, self._current_turn_was_clarifying)
                response = self.jarvis_ai.send_message(outbound_msg, image_path=image_path)
                if hasattr(self, "chat_history_store") and self.chat_history_store:
                    self.chat_history_store.append_turn("user", message, image_path=image_path)
                    self.chat_history_store.append_turn("assistant", response)
            finally:
                self._turn_image_path = None
                self._current_user_raw_message = ""
                self._current_turn_was_clarifying = False
                if self._defer_actions_mode:
                    self._defer_actions_mode = False
                    pending_actions = list(self._deferred_action_queue)
                    self._deferred_action_queue.clear()

            if self.live_talking_active:
                prepared_tts = self._prepare_pipelined_tts(response)
                self.after(0, lambda r=response: self.add_chat_bubble("J.A.R.V.I.S.", r))
                self._play_pipelined_tts(prepared_tts)
            else:
                self.after(0, lambda: self.add_chat_bubble("J.A.R.V.I.S.", response))

            for act_fn in pending_actions:
                try:
                    act_fn()
                except Exception as ex_act:
                    logger.error(f"Error running deferred action: {ex_act}")
        except Exception as e:
            logger.error(f"Error calling {provider}: {e}")
            self.after(0, lambda: self.add_chat_bubble(
                "J.A.R.V.I.S.", 
                f"Lo siento, señor. He experimentado una anomalía en mi núcleo de comunicación ({provider}). Error: {str(e)}"
            ))
        finally:
            if not (hasattr(self, 'computer_agent') and self.computer_agent and self.computer_agent.is_running):
                self.after(0, lambda: self.btn_send.configure(state="normal", text="ENVIAR"))

    def abort_computer_control(self):
        """Emergency stop abort method triggered by button or Esc."""
        if getattr(self, "_protocol_running", False):
            self._protocol_abort_requested = True
            self.console_log("🛑 Solicitud de detención manual del protocolo activo (Kill Switch).")
        if hasattr(self, 'computer_agent') and self.computer_agent and self.computer_agent.is_running:
            self.console_log("🛑 Solicitud de detención manual del control del sistema (Kill Switch).")
            self.computer_agent.abort()

    def ask_risk_confirmation(self, risk_description):
        """Prompts the user on the UI thread to approve high-risk actions."""
        res = [False]
        evt = threading.Event()
        
        def show_dialog():
            ans = messagebox.askyesno(
                "Confirmación de Seguridad Stark",
                f"⚠️ J.A.R.V.I.S. ha detectado una acción potencialmente de riesgo:\n\n"
                f"{risk_description}\n\n"
                f"¿Autoriza al sistema a ejecutar esta acción?",
                icon="warning"
            )
            res[0] = ans
            evt.set()
            
        self.after(0, show_dialog)
        evt.wait(timeout=30)
        return res[0]

    def add_checkout_confirmation_bubble(self, checkout_payload: dict):
        """
        Renderiza en el chat una tarjeta interactiva Stark Pay con el resumen del carrito,
        la tarjeta enmascarada registrada y botones directos '✅ Confirmar' y '✕ Cancelar'
        (además de aceptar 'confirmar' por texto o voz).
        """
        store = checkout_payload.get("store_name") or "Tienda en línea"
        items = checkout_payload.get("items_summary") or "Artículos seleccionados"
        total = checkout_payload.get("total_amount") or "Ver total en pantalla"
        pay_info = self.payment_vault.get_masked_summary()

        bubble_outer = ctk.CTkFrame(self.chat_scroll, fg_color="transparent", height=10)
        bubble_outer.pack(fill="x", padx=10, pady=6)

        card = ctk.CTkFrame(
            bubble_outer,
            fg_color="#0b192c",
            border_width=2,
            border_color="#ffb300",
            corner_radius=12,
        )
        card.pack(side="left", padx=(5, 45))

        ctk.CTkLabel(
            card,
            text="J.A.R.V.I.S.  •  🛒 RESUMEN DEL CARRITO (STARK PAY)",
            font=("Segoe UI", 11, "bold"),
            text_color="#ffb300",
        ).pack(anchor="w", padx=14, pady=(8, 4))

        details_box = ctk.CTkFrame(card, fg_color="#071120", border_width=1, border_color="#1c2f4a", corner_radius=8)
        details_box.pack(fill="x", padx=14, pady=(2, 8))

        ctk.CTkLabel(
            details_box,
            text=f"🏪 Comercio:  {store}",
            font=("Segoe UI", 12, "bold"),
            text_color="#00e5ff",
            anchor="w",
            justify="left",
            wraplength=max(240, self._chat_bubble_wrap - 40),
        ).pack(anchor="w", padx=12, pady=(8, 2))

        ctk.CTkLabel(
            details_box,
            text=f"🍕 Pedido / Carrito:  {items}",
            font=("Segoe UI", 12),
            text_color="#ecf0f1",
            anchor="w",
            justify="left",
            wraplength=max(240, self._chat_bubble_wrap - 40),
        ).pack(anchor="w", padx=12, pady=2)

        ctk.CTkLabel(
            details_box,
            text=f"💰 Total estimado:  {total}",
            font=("Segoe UI", 12, "bold"),
            text_color="#2ed573",
            anchor="w",
            justify="left",
        ).pack(anchor="w", padx=12, pady=2)

        if pay_info.get("has_card"):
            card_line = (
                f"💳 Tarjeta a utilizar:  {pay_info['brand']} {pay_info['masked_number']} "
                f"(Titular: {pay_info['cardholder_name']})"
            )
            card_col = "#ffb300"
        else:
            card_line = "⚠️ Sin tarjeta registrada: Guarda tu tarjeta en ⚙️ Configuración -> Método de Pago antes de confirmar."
            card_col = "#ff6b81"

        lbl_card_used = ctk.CTkLabel(
            details_box,
            text=card_line,
            font=("Segoe UI", 11, "bold"),
            text_color=card_col,
            anchor="w",
            justify="left",
            wraplength=max(240, self._chat_bubble_wrap - 40),
        )
        lbl_card_used.pack(anchor="w", padx=12, pady=(2, 8))

        lbl_question = ctk.CTkLabel(
            card,
            text="¿Confirma la compra con los datos de su tarjeta guardada, Señor?\n(Puede pulsar 'Confirmar' o escribir/decir \"confirmar\" en el chat).",
            font=("Segoe UI", 12),
            text_color="#e8f1f8",
            justify="left",
            anchor="w",
            wraplength=max(240, self._chat_bubble_wrap - 25),
        )
        lbl_question.pack(anchor="w", padx=14, pady=(0, 8))

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=14, pady=(0, 10))

        btn_confirm = ctk.CTkButton(
            btn_row,
            text="✅ Confirmar",
            font=("Segoe UI", 12, "bold"),
            fg_color="#2ed573",
            hover_color="#26af5f",
            text_color="#050b16",
            width=135,
            height=34,
            command=lambda: self.confirm_pending_checkout(from_chat_text=False),
        )
        btn_confirm.pack(side="left", padx=(0, 8))

        btn_cancel = ctk.CTkButton(
            btn_row,
            text="✕ Cancelar",
            font=("Segoe UI", 12, "bold"),
            fg_color="#e84118",
            hover_color="#c23616",
            text_color="#ffffff",
            width=110,
            height=34,
            command=lambda: self.cancel_pending_checkout(from_chat_text=False),
        )
        btn_cancel.pack(side="left", padx=(0, 8))

        if not pay_info.get("has_card"):
            ctk.CTkButton(
                btn_row,
                text="⚙️ Configurar Tarjeta",
                font=("Segoe UI", 11, "bold"),
                fg_color="#1c2541",
                hover_color="#00a8ff",
                width=150,
                height=34,
                command=lambda: self.show_view("config", self.btn_tab_config),
            ).pack(side="left")

        checkout_payload["_ui_widgets"] = {
            "btn_confirm": btn_confirm,
            "btn_cancel": btn_cancel,
            "lbl_question": lbl_question,
            "card": card,
        }
        self.after(50, lambda: self.chat_scroll._parent_canvas.yview_moveto(1.0))

    def _try_handle_checkout_reply(self, user_text: str) -> bool:
        """
        Reconoce respuestas por texto o voz ('confirmar', 'sí, confirma', 'cancelar', etc.)
        cuando existe un carrito pendiente de confirmación de pago.
        """
        if self._pending_checkout_context is None:
            return False
        low = str(user_text or "").strip().lower()
        low_clean = re.sub(r"[¡!¿?.,;]+", "", low).strip()

        confirm_patterns = (
            r"^(?:s[ií]\s*)?(?:confirmo|confirmar|confirmado|procede|proceder|adelante|hazlo|paga|pagar|compra|comprar|autorizo|ok\s+confirma|dale)$",
            r"\b(?:confirmo\s+la\s+compra|confirmar\s+compra|procede\s+con\s+el\s+pago|s[ií]\s+confirmo)\b",
        )
        cancel_patterns = (
            r"^(?:no|cancela|cancelar|det[eé]n|olv[ií]dalo|abortar|no\s+gracias|no\s+confirmar)$",
            r"\b(?:cancela\s+la\s+compra|no\s+la\s+compres|cancelar\s+pedido)\b",
        )

        if any(re.search(pat, low_clean) for pat in confirm_patterns):
            self.confirm_pending_checkout(from_chat_text=True)
            return True
        if any(re.search(pat, low_clean) for pat in cancel_patterns):
            self.cancel_pending_checkout(from_chat_text=True)
            return True
        return False

    def confirm_pending_checkout(self, from_chat_text: bool = False):
        """Autoriza y lanza la Fase 2 del pago usando los datos encriptados de la tarjeta guardada."""
        ctx = self._pending_checkout_context
        if not ctx:
            return

        pay_info = self.payment_vault.get_masked_summary()
        if not pay_info.get("has_card"):
            warn_msg = (
                "Señor, aún no hay una tarjeta registrada en **⚙️ Configuración -> Método de Pago**. "
                "Guarde ahí los datos de su tarjeta y vuelva a pulsar **Confirmar** (o escriba `confirmar`) para completar el pedido."
            )
            self.add_chat_bubble("J.A.R.V.I.S.", warn_msg)
            self.show_view("config", self.btn_tab_config)
            return

        self._pending_checkout_context = None
        if not from_chat_text:
            self.add_chat_bubble("Usuario", "✅ Confirmar compra")

        ui_w = ctx.get("_ui_widgets") or {}
        try:
            if ui_w.get("btn_confirm") and ui_w["btn_confirm"].winfo_exists():
                ui_w["btn_confirm"].configure(state="disabled", text="✅ Confirmado")
            if ui_w.get("btn_cancel") and ui_w["btn_cancel"].winfo_exists():
                ui_w["btn_cancel"].configure(state="disabled")
            if ui_w.get("card") and ui_w["card"].winfo_exists():
                ui_w["card"].configure(border_color="#2ed573")
        except Exception:
            pass

        store = ctx.get("store_name") or "la tienda"
        items = ctx.get("items_summary") or "el pedido"
        ack_msg = (
            f"Confirmación recibida, **Señor**. Procediendo a completar el pago de **{items}** en **{store}** "
            f"con su tarjeta **{pay_info['brand']} •••• {pay_info['last4']}**."
        )
        self._record_async_jarvis_message(ack_msg)
        self.add_chat_bubble("J.A.R.V.I.S.", ack_msg)
        if self.live_talking_active:
            threading.Thread(target=lambda: self.speak_text_sync(ack_msg), daemon=True).start()

        phase2_task = (
            f"FASE 2 DE COMPRA CONFIRMADA POR EL USUARIO: En la pantalla actual de checkout/pago de '{store}', "
            f"ingresa los datos de la tarjeta guardada usando 'fill_saved_payment_field' "
            f"(campos: 'cardholder_name', 'card_number', 'expiry' o 'expiry_month'/'expiry_year', 'cvv', "
            f"y 'address'/'phone' si faltan) y pulsa el botón final para pagar y completar el pedido de '{items}'."
        )
        self.trigger_computer_control(
            task_description=phase2_task,
            target_app=ctx.get("target_app") or "Chrome",
            checkout_authorized=True,
        )

    def cancel_pending_checkout(self, from_chat_text: bool = False):
        """Cancela el proceso de pago pendiente sin realizar ningún cargo."""
        ctx = self._pending_checkout_context
        if not ctx:
            return
        self._pending_checkout_context = None
        if not from_chat_text:
            self.add_chat_bubble("Usuario", "✕ Cancelar compra")

        ui_w = ctx.get("_ui_widgets") or {}
        try:
            if ui_w.get("btn_confirm") and ui_w["btn_confirm"].winfo_exists():
                ui_w["btn_confirm"].configure(state="disabled")
            if ui_w.get("btn_cancel") and ui_w["btn_cancel"].winfo_exists():
                ui_w["btn_cancel"].configure(state="disabled", text="✕ Cancelado")
            if ui_w.get("card") and ui_w["card"].winfo_exists():
                ui_w["card"].configure(border_color="#57606f")
        except Exception:
            pass

        msg = "Entendido, **Señor**. He cancelado la operación de pago; no se realizó ningún cargo a su tarjeta."
        self._record_async_jarvis_message(msg)
        self.add_chat_bubble("J.A.R.V.I.S.", msg)
        if self.live_talking_active:
            threading.Thread(target=lambda: self.speak_text_sync(msg), daemon=True).start()

    def trigger_computer_control(self, task_description, target_app="", checkout_authorized: bool = False):
        """Initiates autonomous computer use by the ComputerAgent, enforcing app authorization & specificity."""
        if hasattr(self, 'computer_agent') and self.computer_agent and self.computer_agent.is_running:
            self.console_log("Advertencia: Ya existe una tarea de control en ejecución.")
            return "Ya hay una tarea de control en progreso, señor."

        # Compuerta determinista de especificidad: si el usuario dijo "compra una pizza" sin especificar tipo,
        # bloquear el movimiento del ratón para que J.A.R.V.I.S. pregunte primero en el chat.
        if not checkout_authorized and not getattr(self, "_current_turn_was_clarifying", False):
            raw_u = getattr(self, "_current_user_raw_message", "") or ""
            mem_txt = (self.config.get("about_me", "") or "") + "\n" + (
                self.memory_store.format_for_prompt() if hasattr(self, "memory_store") else ""
            )
            is_ambig, cat, suggested_q = PurchaseSpecificityAnalyzer.check_ambiguous_purchase(raw_u, memory_text=mem_txt)
            if is_ambig:
                self.console_log(f"🛑 [ESPECIFICIDAD]: Petición genérica detectada ('{raw_u}') -> solicitando detalle por chat antes de mover el ratón.")
                if self.jarvis_ai:
                    self.jarvis_ai.awaiting_clarification = True
                return (
                    f"ALTO PREVENTIVO (FALTA DE ESPECIFICIDAD): El usuario pidió '{cat}' de forma general sin elegir opción. "
                    f"NO se inició el control del ratón todavía. Pregúntale ahora mismo por chat de manera breve y natural: {suggested_q}"
                )

        # Auto-infer authorized target_app from task_description if omitted by the LLM
        if not target_app:
            target_app = self._infer_target_app_from_task(task_description)

        # Security Check: If a target app is specified, it MUST be authorized in apps
        if target_app:
            allowed, app_obj = self.is_app_allowed(target_app)
            if not allowed:
                denial_msg = (
                    f"Acceso denegado: Por protocolos de seguridad de Stark Industries, no tengo permitido abrir ni controlar '{target_app}'. "
                    "El programa no se encuentra registrado en la Central de Aplicaciones autorizadas. "
                    "Para poder utilizarlo, debe registrarlo primero en la pestaña de Apps."
                )
                self.console_log(f"🛑 [SEGURIDAD]: {denial_msg}")
                if not self._defer_actions_mode:
                    self.after(0, lambda: self.add_chat_bubble("J.A.R.V.I.S.", denial_msg))
                    if self.live_talking_active:
                        threading.Thread(target=lambda: self.speak_text_sync(denial_msg), daemon=True).start()
                return denial_msg

        def _launch_control_sequence():
            self.console_log(f"Iniciando control autónomo de computadora: '{task_description}'")

            # 1. UI Status updates to working with Kill Switch
            def set_working_ui():
                self.btn_send.configure(
                    text="🛑 DETENER (ESC)",
                    fg_color="#ff4757",
                    hover_color="#ff6b81",
                    text_color="#ffffff",
                    state="normal",
                    command=self.abort_computer_control
                )
                self.chat_input.configure(
                    placeholder_text="🤖 J.A.R.V.I.S. está controlando la pantalla... Presione 'Esc' o el botón rojo para cancelar."
                )
            self._schedule_on_ui(set_working_ui)

            # 2. If target app is specified and authorized, check if already open & bring window to front (or launch once)
            if target_app:
                self.console_log(f"Verificando si '{target_app}' ya se encuentra abierto...")
                try:
                    open_res = self.open_app_by_name(target_app, notify=False, reuse_existing=True, allow_defer=False)
                    if "ya estaba abierto" in open_res or "aplicación nativa" in open_res:
                        time.sleep(0.55)
                    else:
                        # Wait briefly for newly launched app window to appear, then bring it to front
                        allowed_chk, app_meta = self.is_app_allowed(target_app)
                        for _ in range(8):
                            time.sleep(0.35)
                            if allowed_chk and app_meta:
                                focused, _ = self.focus_existing_app_window(app_meta, target_app)
                                if focused:
                                    break
                except Exception as e:
                    self.console_log(f"Nota al abrir/enfocar app objetivo: {e}")

            # 3. Finish callback
            def on_finish(final_summary, was_cancelled):
                def restore_ui():
                    self.btn_send.configure(
                        text="ENVIAR",
                        fg_color="#00a8ff",
                        hover_color="#00c0ff",
                        text_color="#ffffff",
                        state="normal",
                        command=self.send_user_message
                    )
                    self.chat_input.configure(
                        placeholder_text="Ingrese comando o active Live Talking para hablar en vivo..."
                    )
                    if was_cancelled:
                        abort_msg = "Operación cancelada por parada de emergencia (tecla Esc), señor."
                        self._record_async_jarvis_message(abort_msg)
                        self.add_chat_bubble("J.A.R.V.I.S.", abort_msg)
                        self.notify_task_completion(
                            "🛑 J.A.R.V.I.S. — Tarea Detenida",
                            "La operación autónoma fue cancelada por parada de emergencia (Esc).",
                            level="warning"
                        )
                        if self.live_talking_active:
                            self.lbl_live_status.configure(text="🔊 J.A.R.V.I.S. hablando...")
                            def _spk_abort():
                                self.speak_text_sync(abort_msg)
                                if self.live_talking_active:
                                    self.after(0, lambda: self.lbl_live_status.configure(
                                        text="🎙️ Escuchando (Filtro de Ruido Activo)... Hable con naturalidad."
                                    ))
                            threading.Thread(target=_spk_abort, daemon=True).start()
                    else:
                        completion_msg = f"He terminado la tarea, señor. {final_summary}"
                        self._record_async_jarvis_message(completion_msg)
                        self.add_chat_bubble("J.A.R.V.I.S.", completion_msg)
                        self.notify_task_completion(
                            "✅ J.A.R.V.I.S. — Tarea Finalizada",
                            final_summary or "La operación solicitada ha concluido con éxito.",
                            level="success"
                        )
                        if self.live_talking_active:
                            self.lbl_live_status.configure(text="🔊 J.A.R.V.I.S. hablando...")
                            def _spk_done():
                                self.speak_text_sync(completion_msg)
                                if self.live_talking_active:
                                    self.after(0, lambda: self.lbl_live_status.configure(
                                        text="🎙️ Escuchando (Filtro de Ruido Activo)... Hable con naturalidad."
                                    ))
                            threading.Thread(target=_spk_done, daemon=True).start()

                self._schedule_on_ui(restore_ui)

            def on_checkout_pause(checkout_payload):
                self._pending_checkout_context = checkout_payload

                def show_checkout_ui():
                    self.btn_send.configure(
                        text="ENVIAR",
                        fg_color="#00a8ff",
                        hover_color="#00c0ff",
                        text_color="#ffffff",
                        state="normal",
                        command=self.send_user_message,
                    )
                    self.chat_input.configure(
                        placeholder_text='Escriba "confirmar" o pulse el botón ✅ Confirmar del resumen para pagar...'
                    )
                    summary_txt = (
                        f"Resumen del carrito listo en {checkout_payload.get('store_name', 'la tienda')}: "
                        f"{checkout_payload.get('items_summary', '')} por {checkout_payload.get('total_amount', '')}. "
                        "¿Confirma la compra con los datos de su tarjeta guardada?"
                    )
                    self._record_async_jarvis_message(summary_txt)
                    self.add_checkout_confirmation_bubble(checkout_payload)
                    self.notify_task_completion(
                        "🛒 J.A.R.V.I.S. — Confirmar Compra",
                        f"{checkout_payload.get('items_summary', 'Carrito listo')} ({checkout_payload.get('total_amount', '')}). Confirma en el chat.",
                        level="info",
                    )
                    if self.live_talking_active:
                        self.live_wake_active_until = time.time() + 25.0
                        self.lbl_live_status.configure(text="🔊 J.A.R.V.I.S. esperando confirmación de compra...")
                        threading.Thread(target=lambda: self.speak_text_sync(summary_txt), daemon=True).start()

                self._schedule_on_ui(show_checkout_ui)

            # 4. Launch agent in background thread (marcando is_running=True antes de iniciar el hilo para sincronía exacta con protocolos)
            if not hasattr(self, 'computer_agent') or not self.computer_agent:
                self.computer_agent = ComputerAgent(
                    config=self.config,
                    console_log_callback=self.console_log,
                    confirmation_callback=self.ask_risk_confirmation,
                    open_app_callback=lambda app_name: self.open_app_by_name(app_name, notify=False, reuse_existing=True, allow_defer=False),
                    payment_field_provider=self.payment_vault.get_secret_field_for_checkout,
                    payment_summary_provider=self.payment_vault.get_masked_summary,
                )
            self.computer_agent.is_running = True

            def run_agent():
                try:
                    self.computer_agent.run_task(
                        task_description=task_description,
                        target_app=target_app,
                        max_steps=20,
                        on_finish_callback=on_finish,
                        checkout_authorized=checkout_authorized,
                        on_checkout_pause_callback=on_checkout_pause,
                    )
                finally:
                    self.computer_agent.is_running = False

            threading.Thread(target=run_agent, daemon=True).start()

        # In Live Talking mode, queue execution so Jarvis responds in text & voice FIRST, then starts acting!
        if self._defer_actions_mode:
            self._deferred_action_queue.append(_launch_control_sequence)
            return (
                "Tarea autorizada y en cola lista para iniciar en cuanto termines de responderle al usuario. "
                "Responde con una confirmación breve (1 oración corta, ej. 'Enseguida, jefe. Trabajando en ello.')."
            )

        _launch_control_sequence()
        return "Control de computadora iniciado con éxito. Informa al usuario inmediatamente que estás trabajando en ello."

    def trigger_image_generation(self, prompt):
        """Generates an AI image using Pollinations API and saves it locally in images/."""
        import urllib.parse
        import time
        logger.info(f"Generating image with prompt: {prompt}")
        
        encoded_prompt = urllib.parse.quote(prompt.strip())
        gen_url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?width=768&height=768&nologo=true"
        
        try:
            resp = requests.get(gen_url, timeout=45)
            if resp.status_code != 200:
                raise Exception(f"Error HTTP {resp.status_code} al generar imagen con Pollinations API.")
                
            os.makedirs(self.images_dir, exist_ok=True)
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            filename = f"jarvis_gen_{timestamp}.png"
            filepath = os.path.join(self.images_dir, filename)
            
            with open(filepath, "wb") as f_out:
                f_out.write(resp.content)
                
            self.last_image_path = filepath
            
            # Display generated image directly in the chat bubble
            self.after(0, lambda: self.add_chat_bubble(
                "J.A.R.V.I.S.", 
                f"He generado la imagen correspondiente a su descripción: '{prompt}'", 
                image_path=filepath
            ))
            
            return f"Éxito: Imagen generada correctamente y guardada en '{filepath}'. Ya ha sido mostrada en el chat."
        except Exception as e:
            err = f"Fallo en la generación de imagen: {str(e)}"
            logger.error(err)
            return f"Error: {err}"

    def handle_control_hardware_tool(self, target, action, value=None):
        """Executes real-time physical hardware or Iron Man armor commands (<50 ms, no mouse movement)."""
        res = self.hardware_controller.execute_command(target=target, action=action, value=value)
        self.console_log(f"⚡ [HARDWARE TIEMPO REAL]: {res}")
        return res

    def handle_control_smart_home_tool(self, action, device_query="", value=None):
        """Executes real-time Home Assistant smart home commands via direct REST API."""
        res = self.hardware_controller.control_smart_home(action=action, device_query=device_query, value=value)
        self.console_log(f"🏠 [DOMÓTICA TIEMPO REAL]: {res}")
        return res

    # ==========================================
    # VIEW: APPS
    # ==========================================
    def create_apps_view(self):
        """Creates the Apps view showing registered programs with open button and an add app button."""
        frame = ctk.CTkFrame(self.views_container, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=0) # Header
        frame.grid_rowconfigure(1, weight=1) # Apps Scroll list
        frame.grid_rowconfigure(2, weight=0) # Bottom Actions (Add app)
        
        # Header
        header = ctk.CTkFrame(frame, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 15))
        
        title = ctk.CTkLabel(header, text="CENTRAL DE APLICACIONES", font=("Segoe UI", 18, "bold"), text_color="#00e5ff")
        title.pack(anchor="w")
        subtitle = ctk.CTkLabel(header, text="Gestione APIs, Apps nativas y Programas externos. Reordene con ▲ / ▼ o arrastrando ☰.", font=("Segoe UI", 11), text_color="#747d8c")
        subtitle.pack(anchor="w")
        
        # Apps Scroll list container
        self.apps_list_container = ctk.CTkFrame(frame, fg_color="#080c16", border_width=1, border_color="#1b2538")
        self.apps_list_container.grid(row=1, column=0, sticky="nsew", pady=(0, 15))
        self.apps_list_container.grid_columnconfigure(0, weight=1)
        self.apps_list_container.grid_rowconfigure(0, weight=1)
        
        self.apps_scroll = ctk.CTkScrollableFrame(self.apps_list_container, fg_color="transparent")
        self.apps_scroll.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)
        
        # Bottom controls
        actions_f = ctk.CTkFrame(frame, fg_color="transparent")
        actions_f.grid(row=2, column=0, sticky="ew")
        
        self.btn_add_app = ctk.CTkButton(
            actions_f, 
            text="+ Registrar Nueva Aplicación", 
            font=("Segoe UI", 13, "bold"),
            fg_color="#00e5ff", 
            hover_color="#00a8ff",
            text_color="#0a0f1d",
            command=self.open_add_app_popup
        )
        self.btn_add_app.pack(side="left", padx=5, pady=5)
        
        # Load list initially
        self.refresh_apps_list()
        
        return frame
        
    def refresh_apps_list(self):
        """Re-draws the list of apps inside self.apps_scroll with reordering controls and type badges."""
        for widget in self.apps_scroll.winfo_children():
            widget.destroy()
            
        apps = self.config.get("apps", [])
        
        if not apps:
            lbl_empty = ctk.CTkLabel(
                self.apps_scroll, 
                text="No hay aplicaciones registradas en este momento.", 
                font=("Segoe UI", 12, "italic"),
                text_color="#57606f"
            )
            lbl_empty.pack(pady=40)
            return
            
        for i, app in enumerate(apps):
            app_name = app.get("name", "Desconocido")
            app_path = app.get("path", "")
            app_type = app.get("type", "Programa externo")
            
            row_frame = ctk.CTkFrame(self.apps_scroll, fg_color="#0d1423", border_width=1, border_color="#1b2538", height=66)
            row_frame.pack(fill="x", pady=4)
            row_frame.pack_propagate(False)
            
            # --- LEFT: Reorder Controls (▲ / ☰ / ▼) ---
            reorder_f = ctk.CTkFrame(row_frame, fg_color="transparent", width=38)
            reorder_f.pack(side="left", fill="y", padx=(8, 4), pady=4)
            reorder_f.pack_propagate(False)
            
            # Up Button
            btn_up = ctk.CTkButton(
                reorder_f,
                text="▲",
                font=("Segoe UI", 8, "bold"),
                width=24,
                height=18,
                fg_color="#1c2541" if i > 0 else "#101625",
                hover_color="#00e5ff" if i > 0 else "#101625",
                text_color="#ffffff" if i > 0 else "#334155",
                state="normal" if i > 0 else "disabled",
                command=lambda idx=i: self.move_app(idx, -1)
            )
            btn_up.pack(side="top", pady=1)
            
            # Drag Handle ☰
            lbl_handle = ctk.CTkLabel(
                reorder_f,
                text="☰",
                font=("Segoe UI", 11, "bold"),
                text_color="#747d8c",
                cursor="fleur"
            )
            lbl_handle.pack(side="top", pady=1)
            lbl_handle.bind("<Button-1>", lambda e, idx=i: self.start_app_drag(e, idx))
            lbl_handle.bind("<ButtonRelease-1>", self.stop_app_drag)
            
            # Down Button
            btn_down = ctk.CTkButton(
                reorder_f,
                text="▼",
                font=("Segoe UI", 8, "bold"),
                width=24,
                height=18,
                fg_color="#1c2541" if i < len(apps) - 1 else "#101625",
                hover_color="#00e5ff" if i < len(apps) - 1 else "#101625",
                text_color="#ffffff" if i < len(apps) - 1 else "#334155",
                state="normal" if i < len(apps) - 1 else "disabled",
                command=lambda idx=i: self.move_app(idx, 1)
            )
            btn_down.pack(side="top", pady=1)
            
            # --- CENTER: App Info & Type Badge ---
            info_frame = ctk.CTkFrame(row_frame, fg_color="transparent")
            info_frame.pack(side="left", fill="both", expand=True, padx=8, pady=8)
            
            name_badge_f = ctk.CTkFrame(info_frame, fg_color="transparent")
            name_badge_f.pack(anchor="w", fill="x")
            
            lbl_name = ctk.CTkLabel(
                name_badge_f, 
                text=app_name, 
                font=("Segoe UI", 13, "bold"), 
                text_color="#ffffff"
            )
            lbl_name.pack(side="left")
            
            # Badge styles by type
            if app_type == "API":
                badge_bg = "#082032"
                badge_border = "#00a8ff"
                badge_color = "#00e5ff"
                badge_text = "⚡ API"
            elif app_type == "App nativo":
                badge_bg = "#2d111e"
                badge_border = "#ff4757"
                badge_color = "#ff6b81"
                badge_text = "🛡️ App nativo"
            elif app_type == "Script":
                badge_bg = "#231834"
                badge_border = "#9c88ff"
                badge_color = "#b8a9fc"
                badge_text = "📜 Script"
            else: # Programa externo
                badge_bg = "#11261d"
                badge_border = "#2ed573"
                badge_color = "#2ed573"
                badge_text = "💻 Programa externo"
                
            badge_f = ctk.CTkFrame(
                name_badge_f,
                fg_color=badge_bg,
                border_width=1,
                border_color=badge_border,
                corner_radius=10,
                height=20
            )
            badge_f.pack(side="left", padx=(10, 0))
            
            lbl_badge = ctk.CTkLabel(
                badge_f,
                text=badge_text,
                font=("Segoe UI", 9, "bold"),
                text_color=badge_color
            )
            lbl_badge.pack(padx=8, pady=1)
            
            lbl_path = ctk.CTkLabel(
                info_frame, 
                text=app_path or "[Ruta no especificada]", 
                font=("Consolas", 10), 
                text_color="#718093",
                anchor="w"
            )
            lbl_path.pack(anchor="w", pady=(2, 0))
            
            # --- RIGHT: Actions (Config & Open) ---
            btn_text = "Ejecutar" if app_type == "Script" else "Abrir"
            btn_fg = "#9c88ff" if app_type == "Script" else "#38ef7d"
            btn_hover = "#7d5fff" if app_type == "Script" else "#11998e"
            btn_txt_col = "#ffffff" if app_type == "Script" else "#0a0f1d"

            btn_open = ctk.CTkButton(
                row_frame, 
                text=btn_text, 
                font=("Segoe UI", 11, "bold"),
                fg_color=btn_fg, 
                hover_color=btn_hover,
                text_color=btn_txt_col,
                width=80,
                height=32,
                command=lambda name=app_name: self.open_app_by_name(name)
            )
            btn_open.pack(side="right", padx=15, pady=16)
            
            btn_cfg = ctk.CTkButton(
                row_frame, 
                text="⚙️", 
                font=("Segoe UI", 12, "bold"),
                fg_color="#1c2541", 
                hover_color="#3a0ca3",
                text_color="#ffffff",
                width=36,
                height=32,
                command=lambda idx=i: self.open_app_config_popup(idx)
            )
            btn_cfg.pack(side="right", padx=5, pady=16)

    def move_app(self, index, direction):
        """Moves app at index up (direction=-1) or down (direction=1)."""
        apps = self.config.get("apps", [])
        target_idx = index + direction
        if 0 <= target_idx < len(apps):
            apps[index], apps[target_idx] = apps[target_idx], apps[index]
            self.config["apps"] = apps
            save_config(self.config)
            self.refresh_apps_list()
            self.console_log(f"Aplicación '{apps[target_idx].get('name')}' movida a la posición {target_idx + 1}")

    def start_app_drag(self, event, idx):
        self._drag_app_idx = idx
        self._drag_y_origin = event.y_root

    def stop_app_drag(self, event):
        if hasattr(self, '_drag_app_idx') and self._drag_app_idx is not None:
            delta = event.y_root - self._drag_y_origin
            shift = int(round(delta / 68.0))
            if shift != 0:
                apps = self.config.get("apps", [])
                old_idx = self._drag_app_idx
                new_idx = max(0, min(len(apps) - 1, old_idx + shift))
                if old_idx != new_idx:
                    item = apps.pop(old_idx)
                    apps.insert(new_idx, item)
                    self.config["apps"] = apps
                    save_config(self.config)
                    self.refresh_apps_list()
                    self.console_log(f"Aplicación '{item.get('name')}' reordenada a posición {new_idx + 1}")
            self._drag_app_idx = None

    def remove_app_by_name(self, app_name):
        protected = (
            "image-to-model-cad",
            "image to model (cad)",
            "recordatorios",
            "programaciones",
            "diagnostico-traje",
            "diagnostico del traje",
            "diagnóstico del traje",
            "domotica",
            "domótica",
        )
        if app_name.lower().strip() in protected:
            messagebox.showerror("Error", f"La aplicación del sistema '{app_name}' no puede ser eliminada.")
            return
        if not messagebox.askyesno("Eliminar Aplicación", f"¿Desea eliminar la aplicación '{app_name}' de la consola?"):
            return
        apps = self.config.get("apps", [])
        new_apps = [app for app in apps if app.get("name") != app_name]
        self.config["apps"] = new_apps
        save_config(self.config)
        self.refresh_apps_list()
        self.console_log(f"Aplicación eliminada de la consola: {app_name}")

    def open_app_config_popup(self, app_index):
        """Opens the configuration modal window for a specific app."""
        self.console_log(f"Abriendo panel de configuración para la aplicación en el índice {app_index}...")
        self.after(0, lambda: AppConfigWindow(self, app_index))

    def open_add_app_popup(self):
        """Displays dialog to register a new application."""
        self.after(0, lambda: AddAppWindow(self))

    def is_app_allowed(self, app_name):
        """Checks if an application is authorized in the Central de Aplicaciones or Devices Hub."""
        if not app_name:
            return False, None

        name_clean = app_name.lower().strip()
        if name_clean in ("image-to-model-cad", "image to model (cad)", "image to cad", "cad"):
            return True, {"name": "Image to model (CAD)", "id": "image-to-model-cad", "type": "App nativo"}
        if name_clean in ("recordatorios", "recordatorio", "programaciones", "alarmas", "temporizadores"):
            return True, {"name": "Recordatorios", "id": "recordatorios", "type": "App nativo"}
        if name_clean in (
            "diagnostico-traje",
            "diagnostico del traje",
            "diagnóstico del traje",
            "diagnostico de traje",
            "diagnóstico de traje",
            "protocolo armadura",
        ):
            return True, {"name": "Diagnóstico del traje", "id": "diagnostico-traje", "type": "App nativo"}
        if name_clean in ("domotica", "domótica"):
            return True, {"name": "Domotica", "id": "domotica", "type": "API"}
        if name_clean in ("impresora 3d", "impresora", "printer 3d", "printer-3d"):
            return True, {"name": "Impresora 3D", "id": "printer-3d", "type": "App nativo"}

        apps = self.config.get("apps", [])
        # 1. Exact match by name or id
        for app in apps:
            aname = app.get("name", "").lower().strip()
            aid = app.get("id", "").lower().strip() if app.get("id") else ""
            if name_clean == aname or (aid and name_clean == aid):
                return True, app

        # 2. Match without extension (e.g. "chrome.exe" -> "chrome")
        req_no_ext = os.path.splitext(name_clean)[0]
        for app in apps:
            aname = app.get("name", "").lower().strip()
            aname_no_ext = os.path.splitext(aname)[0]
            if req_no_ext and (req_no_ext == aname_no_ext or req_no_ext in aname or aname in req_no_ext):
                return True, app

        return False, None

    def _infer_target_app_from_task(self, task_description):
        """Infers an authorized external application mentioned in task_description when target_app was omitted."""
        if not task_description:
            return ""
        import re
        task_low = task_description.lower()
        if "image to model (cad)" in task_low or "modelo cad" in task_low or "pieza cad" in task_low:
            return "Image to model (CAD)"
        if "diagnostico del traje" in task_low or "diagnóstico del traje" in task_low:
            return "Diagnóstico del traje"
        for app in self.config.get("apps", []):
            if app.get("type", "Programa externo") != "Programa externo":
                continue
            aname = str(app.get("name", "")).strip()
            if not aname:
                continue
            pattern = r"\b" + re.escape(aname.lower()) + r"\b"
            if re.search(pattern, task_low):
                return aname
        return ""

    def _get_candidate_exe_names(self, target_app, fallback_name=""):
        """Returns candidate Windows executable basenames and title keywords for an authorized app."""
        exe_Aliases = {
            "chrome": ["chrome.exe"],
            "google chrome": ["chrome.exe"],
            "blender": ["blender.exe"],
            "edge": ["msedge.exe"],
            "microsoft edge": ["msedge.exe"],
            "brave": ["brave.exe"],
            "firefox": ["firefox.exe"],
            "opera": ["opera.exe"],
            "code": ["code.exe"],
            "vscode": ["code.exe"],
            "visual studio code": ["code.exe"],
            "postman": ["postman.exe"],
            "spotify": ["spotify.exe"],
            "discord": ["discord.exe"],
            "vlc": ["vlc.exe"],
            "word": ["winword.exe"],
            "excel": ["excel.exe"],
            "powerpoint": ["powerpnt.exe"],
            "obs": ["obs64.exe", "obs32.exe"],
            "steam": ["steam.exe"],
        }
        candidate_exes = set()
        title_keywords = []

        app_name = str(target_app.get("name", fallback_name) or fallback_name).strip()
        app_low = app_name.lower()
        path = str(target_app.get("path", "") or "").strip()

        if path and not path.startswith("["):
            base = os.path.basename(path).lower()
            if base.endswith(".exe"):
                candidate_exes.add(base)
            elif base.endswith(".lnk"):
                stem = os.path.splitext(base)[0]
                for key, exes in exe_Aliases.items():
                    if key in stem:
                        candidate_exes.update(exes)

        if app_low in exe_Aliases:
            candidate_exes.update(exe_Aliases[app_low])
        else:
            for key, exes in exe_Aliases.items():
                if key in app_low:
                    candidate_exes.update(exes)

        clean_stem = os.path.splitext(app_low)[0].strip()
        if clean_stem and " " not in clean_stem:
            candidate_exes.add(f"{clean_stem}.exe")

        if len(app_low) >= 3:
            title_keywords.append(app_low)

        return candidate_exes, title_keywords

    def _init_win32_signatures(self):
        """Configures 64-bit safe ctypes signatures for Win32 window management APIs."""
        if getattr(self, "_win32_sigs_ready", False) or os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes

        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        u32.IsWindowVisible.argtypes = [wintypes.HWND]
        u32.IsWindowVisible.restype = wintypes.BOOL
        u32.IsIconic.argtypes = [wintypes.HWND]
        u32.IsIconic.restype = wintypes.BOOL
        u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int
        u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowLongW.restype = wintypes.LONG
        u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u32.GetWindowRect.restype = wintypes.BOOL
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u32.GetWindowThreadProcessId.restype = wintypes.DWORD
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindow.restype = wintypes.BOOL
        u32.BringWindowToTop.argtypes = [wintypes.HWND]
        u32.BringWindowToTop.restype = wintypes.BOOL
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.restype = wintypes.BOOL
        u32.SetFocus.argtypes = [wintypes.HWND]
        u32.SetFocus.restype = wintypes.HWND
        u32.GetForegroundWindow.argtypes = []
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.AllowSetForegroundWindow.argtypes = [ctypes.c_int]
        u32.AllowSetForegroundWindow.restype = wintypes.BOOL
        u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        u32.AttachThreadInput.restype = wintypes.BOOL

        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        dwmapi = getattr(ctypes.windll, "dwmapi", None)
        if dwmapi is not None:
            dwmapi.DwmGetWindowAttribute.argtypes = [
                wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD
            ]
            dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

        self._win32_sigs_ready = True

    def _bring_hwnd_to_front(self, hwnd):
        """Restores a minimized Win32 window (preserving maximized state if open) and brings it to the foreground."""
        if os.name != "nt" or not hwnd:
            return False
        import ctypes
        self._init_win32_signatures()
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        SW_RESTORE = 9
        SW_SHOW = 5
        try:
            user32.AllowSetForegroundWindow(-1)
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            else:
                user32.ShowWindow(hwnd, SW_SHOW)

            fg_hwnd = user32.GetForegroundWindow()
            fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
            target_tid = user32.GetWindowThreadProcessId(hwnd, None)
            cur_tid = kernel32.GetCurrentThreadId()

            attached_fg = False
            attached_target = False
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            if target_tid and target_tid != cur_tid and target_tid != fg_tid:
                attached_target = bool(user32.AttachThreadInput(cur_tid, target_tid, True))

            try:
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
                user32.SetFocus(hwnd)
            finally:
                if attached_target:
                    user32.AttachThreadInput(cur_tid, target_tid, False)
                if attached_fg:
                    user32.AttachThreadInput(cur_tid, fg_tid, False)

            if user32.GetForegroundWindow() != hwnd:
                # Fallback gentle Alt tap to unlock Windows foreground restriction
                VK_MENU = 0x12
                KEYEVENTF_KEYUP = 0x0002
                user32.keybd_event(VK_MENU, 0, 0, 0)
                user32.SetForegroundWindow(hwnd)
                user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)

            return True
        except Exception as ex:
            logger.debug(f"Could not bring hwnd {hwnd} to front: {ex}")
            return False

    def focus_existing_app_window(self, target_app, fallback_name=""):
        """
        Checks if an authorized external application already has an open window on Windows.
        If found (even if minimized), restores and brings that window to the foreground.
        Returns (True, window_title) if found and activated, otherwise (False, '').
        """
        if os.name != "nt":
            return False, ""

        import ctypes, re
        from ctypes import wintypes

        self._init_win32_signatures()
        candidate_exes, title_keywords = self._get_candidate_exe_names(target_app, fallback_name)
        if not candidate_exes and not title_keywords:
            return False, ""

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        dwmapi = getattr(ctypes.windll, "dwmapi", None)
        own_pid = os.getpid()

        GWL_EXSTYLE = -20
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_APPWINDOW = 0x00040000
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

        exe_matches = []
        title_matches = []

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _enum_cb(hwnd, lparam):
            try:
                if not hwnd or not user32.IsWindowVisible(hwnd):
                    return True
                tlen = user32.GetWindowTextLengthW(hwnd)
                if tlen <= 0:
                    return True

                ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                if (ex_style & WS_EX_TOOLWINDOW) and not (ex_style & WS_EX_APPWINDOW):
                    return True

                if dwmapi is not None:
                    cloaked = ctypes.c_int(0)
                    if dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0:
                        if cloaked.value != 0:
                            return True

                is_min = bool(user32.IsIconic(hwnd))
                if not is_min:
                    rect = wintypes.RECT()
                    if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                        if (rect.right - rect.left) < 120 or (rect.bottom - rect.top) < 80:
                            return True

                tbuf = ctypes.create_unicode_buffer(tlen + 1)
                user32.GetWindowTextW(hwnd, tbuf, tlen + 1)
                win_title = tbuf.value.strip()
                if not win_title or win_title in ("Program Manager", "Default IME", "MSCTFIME UI"):
                    return True

                pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == own_pid:
                    return True

                exe_base = ""
                hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
                if hproc:
                    try:
                        pbuf = ctypes.create_unicode_buffer(1024)
                        psize = wintypes.DWORD(1024)
                        if kernel32.QueryFullProcessImageNameW(hproc, 0, pbuf, ctypes.byref(psize)):
                            exe_base = os.path.basename(pbuf.value).lower()
                    finally:
                        kernel32.CloseHandle(hproc)

                if exe_base and exe_base in candidate_exes:
                    exe_matches.append((hwnd, win_title))
                    return True

                low_title = win_title.lower()
                for kw in title_keywords:
                    if re.search(r"\b" + re.escape(kw) + r"\b", low_title):
                        title_matches.append((hwnd, win_title))
                        break
            except Exception:
                pass
            return True

        try:
            user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
        except Exception as ex:
            logger.debug(f"Window enumeration error: {ex}")
            return False, ""

        chosen = exe_matches[0] if exe_matches else (title_matches[0] if title_matches else None)
        if not chosen:
            return False, ""

        best_hwnd, best_title = chosen
        if self._bring_hwnd_to_front(best_hwnd):
            return True, best_title
        return False, ""

    def _open_or_focus_native_window(self, key, window_cls, label_text):
        """Opens a native Stark window or brings its existing instance to the front if already open."""
        if not hasattr(self, "_open_native_windows"):
            self._open_native_windows = {}

        def _show_on_ui():
            existing = self._open_native_windows.get(key)
            if existing is not None:
                try:
                    if existing.winfo_exists():
                        existing.deiconify()
                        existing.lift()
                        existing.focus_force()
                        return
                except Exception:
                    pass
            self._open_native_windows[key] = window_cls(self)

        self.console_log(f"Abriendo o activando ventana nativa {label_text}...")
        self.after(0, _show_on_ui)
        return f"Éxito: Se ha abierto o traído al frente la aplicación nativa {label_text}."

    def open_app_by_name(self, app_name, notify=True, reuse_existing=True, allow_defer=True):
        """Launches the external application, script, or system program ONLY if authorized in apps.
        If reuse_existing is True and an external program already has an open window, restores & focuses it."""
        name_lower = app_name.lower().strip()
        
        allowed, target_app = self.is_app_allowed(app_name)
        if not allowed or not target_app:
            denial_msg = (
                f"Acceso denegado: Por protocolos de seguridad de Stark Industries, no tengo permitido abrir o ejecutar '{app_name}'. "
                "El programa no se encuentra registrado en la Central de Aplicaciones autorizadas. "
                "Para poder utilizarlo, debe registrarlo primero en la pestaña de Apps."
            )
            self.console_log(f"🛑 [SEGURIDAD]: {denial_msg}")
            return denial_msg

        if allow_defer and self._defer_actions_mode:
            disp_name = target_app.get("name", app_name)
            self._deferred_action_queue.append(
                lambda: self.open_app_by_name(app_name, notify=notify, reuse_existing=reuse_existing, allow_defer=False)
            )
            return f"Éxito: '{disp_name}' autorizado y programado para abrirse/activarse tras tu respuesta en voz."

        if target_app.get("id"):
            app_id = target_app["id"].lower().strip()
            if app_id == "image-to-model-cad":
                return self._open_or_focus_native_window("image-to-model-cad", ImageToCADWindow, "Image to model (CAD)")
            elif app_id == "recordatorios":
                return self._open_or_focus_native_window("recordatorios", RemindersWindow, "Recordatorios")
            elif app_id == "diagnostico-traje":
                return self._open_or_focus_native_window("diagnostico-traje", SuitDiagnosticsWindow, "Diagnóstico del traje")
            elif app_id == "domotica":
                return self._open_or_focus_native_window("domotica", DomoticaWindow, "Domótica")
            elif app_id == "printer-3d":
                return self._open_or_focus_native_window("printer-3d", Printer3DWindow, "Impresora 3D")

        # Fallback native matches
        if name_lower in ("image-to-model-cad", "image to model (cad)", "image to cad"):
            return self._open_or_focus_native_window("image-to-model-cad", ImageToCADWindow, "Image to model (CAD)")
        elif name_lower in ("recordatorios", "recordatorio", "programaciones"):
            return self._open_or_focus_native_window("recordatorios", RemindersWindow, "Recordatorios")
        elif name_lower in ("diagnostico-traje", "diagnostico del traje", "diagnóstico del traje", "protocolo armadura"):
            return self._open_or_focus_native_window("diagnostico-traje", SuitDiagnosticsWindow, "Diagnóstico del traje")
        elif name_lower in ("domotica", "domótica"):
            return self._open_or_focus_native_window("domotica", DomoticaWindow, "Domótica")
        elif name_lower in ("impresora 3d", "impresora", "printer 3d", "printer-3d"):
            return self._open_or_focus_native_window("printer-3d", Printer3DWindow, "Impresora 3D")
            
        path = target_app.get("path", "").strip()
        app_type = target_app.get("type", "Programa externo")
        app_display_name = target_app.get("name", app_name)
        
        import shutil, subprocess
        try:
            # --- SCRIPT EXECUTION ---
            if app_type == "Script" or (path and path.lower().endswith(('.py', '.pyw', '.bat', '.cmd', '.ps1', '.sh'))):
                if not path:
                    error_msg = f"La aplicación '{app_display_name}' está autorizada pero no tiene una ruta configurada."
                    self.console_log(error_msg)
                    return f"Error: {error_msg}"
                
                self.console_log(f"Ejecutando script autorizado: {app_display_name} ({path})...")
                if os.path.exists(path):
                    abs_path = os.path.abspath(path)
                    script_dir = os.path.dirname(abs_path)
                    ext = os.path.splitext(abs_path)[1].lower()
                    
                    if ext in ('.py',):
                        proc = subprocess.Popen(
                            [sys.executable, abs_path], 
                            cwd=script_dir, 
                            creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == 'nt' else 0
                        )
                        if notify:
                            self._watch_script_process(proc, app_display_name)
                        return f"Éxito: Se ha ejecutado el script de Python autorizado '{app_display_name}' ({abs_path})."
                    elif ext in ('.pyw',):
                        pyw = sys.executable.replace("python.exe", "pythonw.exe")
                        py_exec = pyw if os.path.exists(pyw) else sys.executable
                        proc = subprocess.Popen([py_exec, abs_path], cwd=script_dir)
                        if notify:
                            self._watch_script_process(proc, app_display_name)
                        return f"Éxito: Se ha ejecutado el script de Python autorizado '{app_display_name}' ({abs_path})."
                    elif ext in ('.bat', '.cmd'):
                        proc = subprocess.Popen(
                            [abs_path], 
                            cwd=script_dir, 
                            shell=True, 
                            creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == 'nt' else 0
                        )
                        if notify:
                            self._watch_script_process(proc, app_display_name)
                        return f"Éxito: Se ha ejecutado el archivo por lotes autorizado '{app_display_name}' ({abs_path})."
                    elif ext == '.ps1':
                        proc = subprocess.Popen(
                            ["powershell", "-ExecutionPolicy", "Bypass", "-File", abs_path], 
                            cwd=script_dir, 
                            creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == 'nt' else 0
                        )
                        if notify:
                            self._watch_script_process(proc, app_display_name)
                        return f"Éxito: Se ha ejecutado el script de PowerShell autorizado '{app_display_name}' ({abs_path})."
                    else:
                        if os.name == 'nt':
                            os.startfile(abs_path)
                            if notify:
                                self.notify_task_completion(
                                    "🚀 J.A.R.V.I.S. — Script Iniciado",
                                    f"Se ha ejecutado '{app_display_name}'.",
                                    level="info"
                                )
                        else:
                            proc = subprocess.Popen([abs_path], cwd=script_dir)
                            if notify:
                                self._watch_script_process(proc, app_display_name)
                        return f"Éxito: Se ha ejecutado el script autorizado '{app_display_name}' ({abs_path})."
                else:
                    return f"Error: No se encontró el archivo del script autorizado '{app_display_name}' en la ruta '{path}'."

            # --- EXTERNAL PROGRAM EXECUTION (Check existing open window FIRST!) ---
            if reuse_existing:
                already_open, win_title = self.focus_existing_app_window(target_app, app_name)
                if already_open:
                    self.console_log(
                        f"Nueva aplicación no requerida — '{app_display_name}' ya está abierto ('{win_title}'). Ventana restaurada y traída al frente."
                    )
                    if notify:
                        self.notify_task_completion(
                            "🪟 J.A.R.V.I.S. — Ventana Activada",
                            f"'{app_display_name}' ya estaba abierto; se trajo su ventana al frente.",
                            level="info"
                        )
                    return f"Éxito: '{app_display_name}' ya estaba abierto; se restauró y trajo su ventana existente al frente."

            if path and os.path.exists(path):
                self.console_log(f"Abriendo aplicación externa autorizada: {app_display_name} ({path})...")
                subprocess.Popen([path], creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == 'nt' else 0)
                if notify:
                    self.notify_task_completion(
                        "🚀 J.A.R.V.I.S. — Aplicación Lista",
                        f"'{app_display_name}' se ha abierto correctamente.",
                        level="info"
                    )
                return f"Éxito: Se ha lanzado '{app_display_name}' desde su ruta física autorizada."
            else:
                # If path is empty or an alias for this explicitly whitelisted app
                resolved_cmd = shutil.which(path) if path else (shutil.which(app_display_name.lower()) or shutil.which(name_lower))
                if resolved_cmd:
                    self.console_log(f"Abriendo aplicación externa autorizada vía alias: {app_display_name} ({resolved_cmd})...")
                    subprocess.Popen([resolved_cmd], creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == 'nt' else 0)
                    if notify:
                        self.notify_task_completion(
                            "🚀 J.A.R.V.I.S. — Aplicación Lista",
                            f"'{app_display_name}' se ha abierto correctamente.",
                            level="info"
                        )
                    return f"Éxito: Se lanzó la aplicación autorizada '{app_display_name}' a través de alias del sistema."
                else:
                    error_msg = f"La aplicación '{app_display_name}' está autorizada en la lista pero no se encontró un ejecutable configurado válido."
                    self.console_log(error_msg)
                    return f"Error: {error_msg}"
        except Exception as e:
            error_msg = f"Excepción al ejecutar la aplicación autorizada '{app_display_name}': {str(e)}"
            self.console_log(error_msg)
            return f"Error: {error_msg}"

    def console_log(self, text):
        """Prints styled operational messages in the terminal inspired by windows_ai_controller."""
        if _JARVIS_CONSOLE is None:
            logger.info(text)
            return

        msg = str(text).strip()
        low = msg.lower()
        if "[seguridad]" in low or "acceso denegado" in low:
            clean_sec = msg.replace("🛑 [SEGURIDAD]:", "").strip()
            _JARVIS_CONSOLE.print(_RichPanel(
                f"[bold red]🛡️ PROTOCOLO DE SEGURIDAD STARK — ACCESO DENEGADO[/bold red]\n\n"
                f"[white]{_rich_escape(clean_sec)}[/white]",
                border_style="red",
                box=_rich_box.ROUNDED,
                padding=(0, 1)
            ))
        elif "🛑" in msg or "error" in low or "excepción" in low:
            _JARVIS_CONSOLE.print(f"[bold red]✖ {_rich_escape(msg)}[/bold red]")
        elif "advertencia" in low or "nota al abrir" in low or "⚠" in msg:
            _JARVIS_CONSOLE.print(f"[bold yellow]⚠ {_rich_escape(msg)}[/bold yellow]")
        elif any(k in low for k in ("ejecutando", "abriendo", "iniciando control", "iniciando o enfocando")):
            _JARVIS_CONSOLE.print(f"[bold magenta]▶ {_rich_escape(msg)}[/bold magenta]")
        elif any(k in low for k in ("nueva aplicación", "editada", "reordenada", "movida")):
            _JARVIS_CONSOLE.print(f"[bold green]✔ {_rich_escape(msg)}[/bold green]")
        else:
            _JARVIS_CONSOLE.print(f"[dim cyan]ℹ {_rich_escape(msg)}[/dim cyan]")

    console_log._is_rich_terminal = True

    # ==========================================
    # MEMORY, SCHEDULES & FONT PERSONALIZATION
    # ==========================================
    def apply_font_size(self, pt_size):
        """Applies user-selected font size live across chat input and all existing/new chat bubbles."""
        try:
            pt = max(10, min(22, int(pt_size)))
        except Exception:
            pt = 13
        self.chat_font_size = pt
        if hasattr(self, "chat_input"):
            self.chat_input.configure(font=("Segoe UI", pt))
        alive = []
        for lbl in self._bubble_text_labels:
            try:
                if lbl.winfo_exists():
                    if hasattr(lbl, "set_font_size"):
                        lbl.set_font_size(pt)
                    else:
                        lbl.configure(font=("Segoe UI", pt))
                    alive.append(lbl)
            except Exception:
                pass
        self._bubble_text_labels = alive

    def _refresh_ai_prompt_in_place(self):
        """Updates the active AI client's system prompt immediately when memory or profile changes."""
        if self.jarvis_ai and hasattr(self.jarvis_ai, "update_system_instruction"):
            try:
                self.jarvis_ai.update_system_instruction(self.build_effective_system_prompt())
            except Exception as ex:
                logger.debug(f"Could not hot-reload system prompt: {ex}")

    def _resolve_cad_program_executable(self, program_name: str, custom_path: str = ""):
        """Auto-detects the executable path for FreeCAD, Creality Print, Cura, Bambu Studio, PrusaSlicer, OrcaSlicer, Blender, or custom .exe."""
        import glob, shutil
        cp = str(custom_path or "").strip().strip('"')
        if cp and os.path.exists(cp):
            return cp

        prog_low = str(program_name or "FreeCAD").lower().strip()
        if "predeterminado" in prog_low:
            return ""

        # Check if user already registered a matching external program path in Central de Aplicaciones
        for app in self.config.get("apps", []):
            aname = str(app.get("name", "")).lower()
            apath = str(app.get("path", "")).strip()
            if apath and os.path.exists(apath):
                if ("freecad" in prog_low and "freecad" in aname) or \
                   ("creality" in prog_low and "creality" in aname) or \
                   ("cura" in prog_low and "cura" in aname) or \
                   ("bambu" in prog_low and "bambu" in aname) or \
                   ("prusa" in prog_low and "prusa" in aname) or \
                   ("orca" in prog_low and "orca" in aname) or \
                   ("blender" in prog_low and "blender" in aname):
                    return apath

        local_app = os.environ.get("LOCALAPPDATA", "")
        prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        prog_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")

        patterns = []
        which_names = []
        if "freecad" in prog_low:
            which_names = ["freecad"]
            patterns = [
                os.path.join(local_app, "Programs", "FreeCAD*", "bin", "freecad.exe"),
                os.path.join(prog_files, "FreeCAD*", "bin", "freecad.exe"),
                os.path.join(prog_x86, "FreeCAD*", "bin", "freecad.exe"),
            ]
        elif "creality" in prog_low:
            which_names = ["crealityprint", "CrealityPrint"]
            patterns = [
                os.path.join(local_app, "Programs", "Creality*", "**", "*Creality*.exe"),
                os.path.join(prog_files, "Creality*", "**", "*Creality*.exe"),
                os.path.join(prog_x86, "Creality*", "**", "*Creality*.exe"),
            ]
        elif "cura" in prog_low:
            which_names = ["UltiMaker-Cura", "cura"]
            patterns = [
                os.path.join(prog_files, "UltiMaker Cura*", "UltiMaker-Cura.exe"),
                os.path.join(local_app, "Programs", "UltiMaker Cura*", "UltiMaker-Cura.exe"),
            ]
        elif "bambu" in prog_low:
            which_names = ["bambu-studio"]
            patterns = [
                os.path.join(prog_files, "Bambu Studio*", "bambu-studio.exe"),
                os.path.join(local_app, "Programs", "Bambu Studio*", "bambu-studio.exe"),
            ]
        elif "prusa" in prog_low:
            which_names = ["prusa-slicer"]
            patterns = [
                os.path.join(prog_files, "Prusa3D", "PrusaSlicer", "prusa-slicer.exe"),
            ]
        elif "orca" in prog_low:
            which_names = ["orca-slicer"]
            patterns = [
                os.path.join(prog_files, "OrcaSlicer*", "orca-slicer.exe"),
                os.path.join(local_app, "Programs", "OrcaSlicer*", "orca-slicer.exe"),
            ]
        elif "blender" in prog_low:
            which_names = ["blender"]
            patterns = [
                os.path.join(prog_files, "Blender Foundation", "Blender*", "blender.exe"),
            ]

        for wn in which_names:
            found_w = shutil.which(wn)
            if found_w and os.path.exists(found_w):
                return found_w

        matches = []
        for pat in patterns:
            matches.extend(glob.glob(pat, recursive=("**" in pat)))
        valid_exes = [
            m for m in matches
            if os.path.isfile(m) and not any(skip in os.path.basename(m).lower() for skip in ("unins", "crash", "freecadcmd", "updater"))
        ]
        if valid_exes:
            valid_exes.sort(key=os.path.getmtime, reverse=True)
            return valid_exes[0]
        return ""

    def open_cad_in_configured_app(self, step_path=None, stl_path=None, glb_path=None, model_name="Modelo CAD", notify=True):
        """Opens a generated or existing CAD/3D model in the configured CAD/Slicer program (FreeCAD by default)."""
        import subprocess
        prog_name = str(self.config.get("cad_default_program", "FreeCAD") or "FreeCAD").strip()
        custom_exe = str(self.config.get("cad_program_path", "") or "").strip()
        prog_low = prog_name.lower()

        # Select optimal CAD/mesh file format for the target software
        is_slicer = any(k in prog_low for k in ("creality", "cura", "prusa", "orca"))
        is_blender = "blender" in prog_low

        if is_blender:
            candidates = [glb_path, stl_path, step_path]
        elif is_slicer:
            candidates = [stl_path, step_path, glb_path]
        else:
            # FreeCAD, Fusion 360, Bambu Studio, Windows Default -> prefer parametric .STEP first!
            candidates = [step_path, stl_path, glb_path]

        target_file = next((os.path.abspath(p) for p in candidates if p and os.path.exists(p)), None)
        if not target_file:
            return False, f"No se encontró archivo válido (.step/.stl/.glb) para '{model_name}'."

        exe_path = self._resolve_cad_program_executable(prog_name, custom_exe)
        try:
            if exe_path and os.path.exists(exe_path):
                self.console_log(f"Abriendo modelo '{model_name}' en {prog_name} ({exe_path})...")
                subprocess.Popen([exe_path, target_file])
                msg = f"Abierto en {prog_name}"
            else:
                self.console_log(f"Abriendo modelo '{model_name}' con visor del sistema ({os.path.basename(target_file)})...")
                os.startfile(target_file)
                msg = f"Abierto con visor del sistema ({prog_name} no detectado en ruta personalizada)"

            if notify:
                self.notify_task_completion(
                    f"📐 J.A.R.V.I.S. — Modelo Abierto en {prog_name}",
                    f"'{model_name}' ({os.path.basename(target_file)}) se está abriendo en {prog_name}.",
                    level="success"
                )
            return True, msg
        except Exception as ex:
            err = f"Error al abrir '{model_name}' en {prog_name}: {ex}"
            logger.error(err)
            return False, err

    def handle_open_cad_model_tool(self, model_name: str):
        """Finds an already-created model inside models/ (e.g. 'soporte de celular') and opens it in FreeCAD / configured CAD app."""
        import glob, unicodedata

        def _norm(s: str) -> str:
            s_nfd = unicodedata.normalize("NFD", str(s or "").lower())
            no_acc = "".join(ch for ch in s_nfd if unicodedata.category(ch) != "Mn")
            return re.sub(r"[^a-z0-9]+", " ", no_acc).strip()

        query_norm = _norm(model_name)
        legacy_cad = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cad_models")

        # Gather all model entries from models/<subcarpeta>/, flat models/, and legacy cad_models/
        entries = []
        search_roots = [self.models_dir] + ([legacy_cad] if os.path.exists(legacy_cad) else [])
        seen_keys = set()

        for root_d in search_roots:
            if not os.path.exists(root_d):
                continue
            # 1. Per-model subfolders
            for item_name in os.listdir(root_d):
                sub_p = os.path.join(root_d, item_name)
                if os.path.isdir(sub_p):
                    steps = glob.glob(os.path.join(sub_p, "*.step")) + glob.glob(os.path.join(sub_p, "*.stp"))
                    stls = glob.glob(os.path.join(sub_p, "*.stl"))
                    glbs = glob.glob(os.path.join(sub_p, "*.glb"))
                    if steps or stls or glbs:
                        key = os.path.normcase(os.path.abspath(sub_p))
                        if key not in seen_keys:
                            seen_keys.add(key)
                            ref_f = (steps or stls or glbs)[0]
                            entries.append({
                                "title": item_name,
                                "norm": _norm(item_name),
                                "step": steps[0] if steps else None,
                                "stl": stls[0] if stls else None,
                                "glb": glbs[0] if glbs else None,
                                "mtime": os.path.getmtime(ref_f),
                            })
            # 2. Legacy flat files directly in root_d
            for ext_pat in ("*.step", "*.stl", "*.glb"):
                for fp in glob.glob(os.path.join(root_d, ext_pat)):
                    base_no_ext = os.path.splitext(fp)[0]
                    key = os.path.normcase(os.path.abspath(base_no_ext))
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    bname = os.path.basename(base_no_ext)
                    entries.append({
                        "title": bname,
                        "norm": _norm(bname),
                        "step": f"{base_no_ext}.step" if os.path.exists(f"{base_no_ext}.step") else None,
                        "stl": f"{base_no_ext}.stl" if os.path.exists(f"{base_no_ext}.stl") else None,
                        "glb": f"{base_no_ext}.glb" if os.path.exists(f"{base_no_ext}.glb") else None,
                        "mtime": os.path.getmtime(fp),
                    })

        if not entries:
            return "No hay modelos creados todavía en la carpeta 'models/'."

        entries.sort(key=lambda e: e["mtime"], reverse=True)

        chosen = None
        if not query_norm or query_norm in ("ultimo", "reciente", "el ultimo", "mas reciente"):
            chosen = entries[0]
        else:
            # Strip filler words like "modelo de", "pieza de", "el"
            cleaned_q = re.sub(r"^(el |la |un |una )?(modelo |pieza |archivo )?(cad )?(de |del )?", "", query_norm).strip() or query_norm
            # 1. Exact normalized match
            for e in entries:
                if e["norm"] == cleaned_q or e["norm"] == query_norm:
                    chosen = e
                    break
            # 2. Substring match
            if chosen is None:
                for e in entries:
                    if cleaned_q in e["norm"] or e["norm"] in cleaned_q:
                        chosen = e
                        break
            # 3. Token overlap score
            if chosen is None:
                q_tokens = set(cleaned_q.split())
                best_score = 0
                for e in entries:
                    overlap = len(q_tokens & set(e["norm"].split()))
                    if overlap > best_score:
                        best_score = overlap
                        chosen = e

        if chosen is None:
            avail = ", ".join(f"'{e['title']}'" for e in entries[:10])
            return f"No se encontró un modelo llamado '{model_name}'. Modelos disponibles en la carpeta models/: {avail}."

        prog_cfg = self.config.get("cad_default_program", "FreeCAD")

        def _do_open():
            return self.open_cad_in_configured_app(
                step_path=chosen["step"],
                stl_path=chosen["stl"],
                glb_path=chosen["glb"],
                model_name=chosen["title"],
                notify=True,
            )

        if self._defer_actions_mode:
            self._deferred_action_queue.append(lambda: _do_open())
            return f"Éxito: El modelo '{chosen['title']}' fue localizado y se abrirá en {prog_cfg} inmediatamente después de tu confirmación verbal."

        ok, note = _do_open()
        if ok:
            return f"Éxito: Se abrió el modelo '{chosen['title']}' automáticamente ({note})."
        return f"Error: {note}"

    def handle_save_memory_tool(self, key, value, category="preferencia"):
        try:
            saved = self.memory_store.upsert(key, value, category)
            self._refresh_ai_prompt_in_place()
            self.console_log(f"Nueva aplicación/memoria guardada: [{saved['key']}] = {saved['value']}")
            if hasattr(self, "memory_list_container"):
                self.after(0, self.refresh_memory_cards_in_config)
            return f"Éxito: Guardado en memoria permanente — '{saved['key']}': '{saved['value']}'."
        except Exception as ex:
            return f"Error al guardar en memoria: {ex}"

    def handle_delete_memory_tool(self, key):
        removed = self.memory_store.delete(key)
        if removed:
            self._refresh_ai_prompt_in_place()
            if hasattr(self, "memory_list_container"):
                self.after(0, self.refresh_memory_cards_in_config)
            return f"Éxito: Se eliminó el recuerdo '{key}' de la memoria permanente."
        return f"No se encontró ningún recuerdo coincidente con '{key}'."

    def handle_create_schedule_tool(self, title, schedule_type="reminder", delay_minutes=0.0, time_hhmm="", repeat="once", ai_action_prompt=""):
        try:
            item = self.schedule_manager.add_schedule(
                title=title,
                schedule_type=schedule_type,
                delay_minutes=delay_minutes,
                time_hhmm=time_hhmm,
                repeat=repeat,
                ai_action_prompt=ai_action_prompt
            )
            self.console_log(f"Nueva aplicación/programación creada: '{item['title']}' ({item['type']} • {item['time_hhmm']} • {item['repeat']})")
            self.after(0, self.refresh_schedules_list)
            rem_desc = ScheduleManager.format_remaining(item)
            extra = f" | Acción automática: '{ai_action_prompt}'" if ai_action_prompt else ""
            return f"Éxito: Programación '{item['title']}' registrada correctamente ({rem_desc}){extra}."
        except Exception as ex:
            return f"Error al crear programación: {ex}"

    def handle_manage_schedules_tool(self, action="list", target=""):
        act = str(action or "list").strip().lower()
        if act in ("delete", "cancel", "remove", "eliminar", "cancelar"):
            ok = self.schedule_manager.delete_schedule(target)
            self.after(0, self.refresh_schedules_list)
            if ok:
                return f"Éxito: Se canceló/eliminó la programación '{target}'."
            return f"No se encontró ninguna programación activa que coincida con '{target}'."

        items = self.schedule_manager.list_all()
        if not items:
            return "Actualmente no hay temporizadores, alarmas ni recordatorios registrados."
        lines = [
            f"- [{it['id']}] ({it['type']}) '{it['title']}' -> {ScheduleManager.format_remaining(it)}"
            + (f" | Acción IA: {it['ai_action_prompt']}" if it.get("ai_action_prompt") else "")
            for it in items
        ]
        return "Programaciones registradas:\n" + "\n".join(lines)

    def _on_schedule_triggered(self, item):
        """Invoked from ScheduleManager daemon thread when a timer, alarm, reminder, or AI routine fires."""
        title = item.get("title", "Aviso programado")
        stype = item.get("type", "reminder")
        ai_cmd = str(item.get("ai_action_prompt", "") or "").strip()

        # Subtle system chime on Windows
        if os.name == "nt" and self.config.get("desktop_notifications", True):
            try:
                import winsound
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            except Exception:
                pass

        self.after(0, self.refresh_schedules_list)

        if ai_cmd:
            # Autonomous AI Routine (e.g. "Every morning at 8:00 AM play my favorite song on YouTube")
            banner_title = "🤖 J.A.R.V.I.S. — Rutina Automática"
            msg_chat = f"⏰ Ejecutando rutina programada: **{title}**\nOrden: *{ai_cmd}*"
            self.notify_task_completion(banner_title, f"{title}: {ai_cmd}", level="info")
            self.after(0, lambda: self.add_chat_bubble("J.A.R.V.I.S.", msg_chat))

            def _run_routine():
                prep = self._prepare_pipelined_tts(f"Iniciando rutina programada: {title}.", force_speak=True)
                self._play_pipelined_tts(prep, force_speak=True)
                if self.jarvis_ai:
                    self.process_ai_response(ai_cmd)

            threading.Thread(target=_run_routine, daemon=True).start()
        else:
            type_titles = {
                "timer": "⏳ J.A.R.V.I.S. — Temporizador Finalizado",
                "alarm": "⏰ J.A.R.V.I.S. — Alarma",
                "reminder": "🔔 J.A.R.V.I.S. — Recordatorio",
            }
            hdr = type_titles.get(stype, "🔔 J.A.R.V.I.S. — Aviso")
            user_title = self.config.get("user_title", "Señor")
            spoken_msg = f"{user_title}, tiene un aviso programado: {title}."
            self.notify_task_completion(hdr, title, level="success")
            self.after(0, lambda: self.add_chat_bubble("J.A.R.V.I.S.", f"{hdr}\n{title}"))

            def _speak_alert():
                prep = self._prepare_pipelined_tts(spoken_msg, force_speak=True)
                self._play_pipelined_tts(prep, force_speak=True)

            threading.Thread(target=_speak_alert, daemon=True).start()

    def refresh_schedules_list(self):
        """Refreshes the native 'Recordatorios' window whenever schedules change."""
        rem_win = getattr(self, "_open_native_windows", {}).get("recordatorios")
        if rem_win is not None:
            try:
                if rem_win.winfo_exists():
                    rem_win.refresh_list()
            except Exception:
                pass

    # ==========================================
    # VIEW: DISPOSITIVOS (Cuadros limpios con imagen clicable)
    # ==========================================
    def _on_devices_tab_hw_event(self, _event):
        pass

    def refresh_devices_live_labels(self):
        pass

    @staticmethod
    def _render_device_tile_artwork(kind: str, label_text: str = "", out_size: int = 204) -> Image.Image:
        """
        Genera ilustraciones holográficas nítidas estilo Stark (2x supersampling)
        para cada cuadro de dispositivo en la pestaña 📡 Dispositivos.
        """
        from PIL import ImageDraw, ImageFont
        ss = out_size * 2
        img = Image.new("RGBA", (ss, ss), (6, 13, 28, 255))
        d = ImageDraw.Draw(img)

        # Cuadrícula técnica de fondo
        for g in range(0, ss, 36):
            d.line([(g, 0), (g, ss)], fill=(14, 30, 58, 255), width=2)
            d.line([(0, g), (ss, g)], fill=(14, 30, 58, 255), width=2)

        # Esquinas HUD
        m = 18
        clen = 32
        accent = (0, 229, 255, 255) if kind == "suit" else ((255, 179, 0, 255) if kind == "domotica" else (46, 213, 115, 255))
        for (cx, cy, sx, sy) in [(m, m, 1, 1), (ss - m, m, -1, 1), (m, ss - m, 1, -1), (ss - m, ss - m, -1, -1)]:
            d.line([(cx, cy), (cx + sx * clen, cy)], fill=accent, width=4)
            d.line([(cx, cy), (cx, cy + sy * clen)], fill=accent, width=4)

        c = ss // 2
        cy_icon = c - 18
        if kind == "suit":
            # Silueta Casco Iron Man Mark + Reactor Arc luminoso
            d.polygon(
                [(c - 78, cy_icon - 115), (c + 78, cy_icon - 115), (c + 96, cy_icon - 30), (c + 64, cy_icon + 60), (c, cy_icon + 86), (c - 64, cy_icon + 60), (c - 96, cy_icon - 30)],
                fill=(15, 36, 68, 255),
                outline=(0, 229, 255, 255),
                width=5,
            )
            d.polygon(
                [(c - 54, cy_icon - 90), (c - 20, cy_icon - 90), (c - 14, cy_icon - 40), (c + 14, cy_icon - 40), (c + 20, cy_icon - 90), (c + 54, cy_icon - 90),
                 (c + 66, cy_icon - 12), (c + 40, cy_icon + 44), (c - 40, cy_icon + 44), (c - 66, cy_icon - 12)],
                fill=(22, 52, 92, 255),
                outline=(0, 255, 204, 255),
                width=3,
            )
            d.polygon([(c - 56, cy_icon - 22), (c - 15, cy_icon - 14), (c - 19, cy_icon - 5), (c - 60, cy_icon - 13)], fill=(200, 255, 255, 255), outline=(0, 229, 255, 255))
            d.polygon([(c + 56, cy_icon - 22), (c + 15, cy_icon - 14), (c + 19, cy_icon - 5), (c + 60, cy_icon - 13)], fill=(200, 255, 255, 255), outline=(0, 229, 255, 255))
            ry = cy_icon + 116
            d.ellipse([c - 26, ry - 26, c + 26, ry + 26], fill=(10, 40, 70, 255), outline=(0, 255, 255, 255), width=4)
            d.ellipse([c - 12, ry - 12, c + 12, ry + 12], fill=(180, 255, 255, 255))

        elif kind == "domotica":
            d.polygon([(c - 114, cy_icon + 4), (c, cy_icon - 92), (c + 114, cy_icon + 4)], fill=(38, 28, 12, 255), outline=(255, 179, 0, 255), width=5)
            d.rectangle([c - 84, cy_icon + 4, c + 84, cy_icon + 114], fill=(20, 30, 52, 255), outline=(255, 179, 0, 255), width=5)
            d.ellipse([c - 26, cy_icon + 30, c + 26, cy_icon + 82], fill=(0, 229, 255, 65), outline=(0, 229, 255, 255), width=4)
            d.ellipse([c - 10, cy_icon + 46, c + 10, cy_icon + 66], fill=(0, 255, 204, 255))
            for rad in (34, 58, 82):
                d.arc([c - rad, cy_icon - 118 - rad // 2, c + rad, cy_icon - 118 + rad * 1.5], start=215, end=325, fill=(0, 229, 255, 255), width=5)

        else:
            d.rectangle([c - 100, cy_icon - 108, c + 100, cy_icon + 104], outline=(46, 213, 115, 255), width=6)
            d.rectangle([c - 114, cy_icon + 96, c + 114, cy_icon + 120], fill=(18, 46, 36, 255), outline=(46, 213, 115, 255), width=4)
            d.line([(c - 96, cy_icon - 34), (c + 96, cy_icon - 34)], fill=(165, 177, 194, 255), width=6)
            d.rectangle([c - 24, cy_icon - 60, c + 24, cy_icon - 12], fill=(22, 60, 85, 255), outline=(0, 229, 255, 255), width=4)
            d.polygon([(c - 10, cy_icon - 12), (c + 10, cy_icon - 12), (c, cy_icon + 4)], fill=(255, 179, 0, 255))
            d.line([(c - 72, cy_icon + 78), (c + 72, cy_icon + 78)], fill=(255, 107, 129, 255), width=6)
            d.polygon([(c - 34, cy_icon + 74), (c, cy_icon + 58), (c + 34, cy_icon + 74), (c, cy_icon + 88)], fill=(0, 229, 255, 110), outline=(0, 255, 204, 255), width=3)
            d.polygon([(c - 34, cy_icon + 74), (c - 34, cy_icon + 24), (c, cy_icon + 10), (c, cy_icon + 58)], fill=(0, 180, 220, 120), outline=(0, 255, 204, 255), width=3)
            d.polygon([(c + 34, cy_icon + 74), (c + 34, cy_icon + 24), (c, cy_icon + 10), (c, cy_icon + 58)], fill=(0, 140, 190, 120), outline=(0, 255, 204, 255), width=3)

        if label_text:
            try:
                fnt = ImageFont.truetype("segoeui.ttf", 24)
            except Exception:
                fnt = ImageFont.load_default()
            bbox = d.textbbox((0, 0), label_text.upper(), font=fnt)
            tw = bbox[2] - bbox[0]
            d.text((c - tw // 2, ss - 56), label_text.upper(), fill=accent, font=fnt)

        return img.resize((out_size, out_size), Image.Resampling.LANCZOS)

    def create_devices_view(self):
        frame = ctk.CTkFrame(self.views_container, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=0)
        frame.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(frame, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        ctk.CTkLabel(
            header,
            text="DISPOSITIVOS",
            font=("Segoe UI", 18, "bold"),
            text_color="#00e5ff",
        ).pack(anchor="w")
        ctk.CTkLabel(
            header,
            text="Haz clic sobre el cuadro de un dispositivo para abrir su ventana.",
            font=("Segoe UI", 11),
            text_color="#57606f",
        ).pack(anchor="w")

        grid_box = ctk.CTkScrollableFrame(frame, fg_color="#080c16", border_width=1, border_color="#1b2538")
        grid_box.grid(row=1, column=0, sticky="nsew", pady=4)
        for col_idx in range(3):
            grid_box.grid_columnconfigure(col_idx, weight=1)

        self._device_tile_images = []
        devices_catalog = [
            ("suit", "Diagnóstico del traje", "#00e5ff", lambda: self._open_or_focus_native_window("diagnostico-traje", SuitDiagnosticsWindow, "Diagnóstico del traje")),
            ("domotica", "Domótica", "#ffb300", lambda: self._open_or_focus_native_window("domotica", DomoticaWindow, "Domótica")),
            ("printer_3d", "Impresora 3D", "#2ed573", lambda: self._open_or_focus_native_window("printer-3d", Printer3DWindow, "Impresora 3D")),
        ]

        for idx, (dkind, dtitle, hover_col, open_fn) in enumerate(devices_catalog):
            pil_art = self._render_device_tile_artwork(dkind, label_text=dtitle, out_size=200)
            ctk_art = ctk.CTkImage(light_image=pil_art, dark_image=pil_art, size=(200, 200))
            self._device_tile_images.append(ctk_art)

            tile = ctk.CTkFrame(
                grid_box,
                width=216,
                height=216,
                fg_color="#060d1c",
                border_width=2,
                border_color="#1c2541",
                corner_radius=14,
                cursor="hand2",
            )
            tile.grid(row=idx // 3, column=idx % 3, padx=18, pady=24)
            tile.grid_propagate(False)

            lbl_img = ctk.CTkLabel(tile, image=ctk_art, text="", cursor="hand2")
            lbl_img.place(relx=0.5, rely=0.5, anchor="center")

            def _bind_tile(t_frame=tile, i_lbl=lbl_img, hc=hover_col, cb=open_fn):
                for w in (t_frame, i_lbl):
                    w.bind("<Button-1>", lambda _e: cb())
                    w.bind("<Enter>", lambda _e: t_frame.configure(border_color=hc))
                    w.bind("<Leave>", lambda _e: t_frame.configure(border_color="#1c2541"))

            _bind_tile()

        return frame

    # ==========================================
    # VIEW: PROTOCOLOS STARK (Instrucción libre en texto natural)
    # ==========================================
    def create_protocols_view(self):
        frame = ctk.CTkFrame(self.views_container, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=0)
        frame.grid_rowconfigure(1, weight=0)
        frame.grid_rowconfigure(2, weight=1)

        header = ctk.CTkFrame(frame, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        header.grid_columnconfigure(0, weight=1)

        t_col = ctk.CTkFrame(header, fg_color="transparent")
        t_col.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            t_col,
            text="⚡ PROTOCOLOS STARK",
            font=("Segoe UI", 18, "bold"),
            text_color="#00e5ff",
        ).pack(anchor="w")
        ctk.CTkLabel(
            t_col,
            text="Escribe con tus propias palabras qué debe hacer cada protocolo y J.A.R.V.I.S. ejecutará todo automáticamente.",
            font=("Segoe UI", 11),
            text_color="#57606f",
        ).pack(anchor="w")

        ctk.CTkButton(
            header,
            text="+ Nuevo Protocolo",
            font=("Segoe UI", 12, "bold"),
            fg_color="#00a8ff",
            hover_color="#00c0ff",
            height=36,
            command=lambda: ProtocolEditorWindow(self),
        ).grid(row=0, column=1, sticky="e", padx=(10, 0))

        tip = ctk.CTkFrame(frame, fg_color="#091428", border_width=1, border_color="#1b2538", corner_radius=8)
        tip.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        ctk.CTkLabel(
            tip,
            text='💡 Actívalos con el botón verde o diciendo en el chat / voz: "Jarvis, activa el Protocolo de Navidad".',
            font=("Segoe UI", 11),
            text_color="#a5b1c2",
        ).pack(anchor="w", padx=12, pady=7)

        self.protocols_scroll = ctk.CTkScrollableFrame(frame, fg_color="#080c16", border_width=1, border_color="#1b2538")
        self.protocols_scroll.grid(row=2, column=0, sticky="nsew", pady=4)
        self.protocols_scroll.grid_columnconfigure(0, weight=1)

        self.refresh_protocols_list()
        return frame

    def refresh_protocols_list(self):
        if not hasattr(self, "protocols_scroll"):
            return
        for w in self.protocols_scroll.winfo_children():
            w.destroy()

        protos = self.protocol_manager.list_all()
        if not protos:
            ctk.CTkLabel(
                self.protocols_scroll,
                text="No hay protocolos registrados todavía.\nPulsa '+ Nuevo Protocolo' y dile a J.A.R.V.I.S. qué hacer.",
                font=("Segoe UI", 13),
                text_color="#57606f",
                justify="center",
            ).pack(pady=45)
            return

        for proto in protos:
            card = ctk.CTkFrame(
                self.protocols_scroll,
                fg_color="#0e1726",
                border_width=1,
                border_color="#1f3558",
                corner_radius=10,
            )
            card.pack(fill="x", padx=12, pady=7)
            card.grid_columnconfigure(0, weight=1)

            left = ctk.CTkFrame(card, fg_color="transparent")
            left.grid(row=0, column=0, sticky="ew", padx=16, pady=12)

            ctk.CTkLabel(
                left,
                text=f"⚡ {proto.get('name', '')}",
                font=("Segoe UI", 15, "bold"),
                text_color="#00ffcc",
            ).pack(anchor="w")

            ctk.CTkLabel(
                left,
                text=proto.get("instructions", ""),
                font=("Segoe UI", 12),
                text_color="#ecf0f1",
                wraplength=540,
                justify="left",
                anchor="w",
            ).pack(anchor="w", pady=(4, 2))

            right = ctk.CTkFrame(card, fg_color="transparent")
            right.grid(row=0, column=1, sticky="ne", padx=14, pady=14)

            ctk.CTkButton(
                right,
                text="▶ ACTIVAR",
                font=("Segoe UI", 12, "bold"),
                fg_color="#2ed573",
                hover_color="#26af5f",
                text_color="#050b16",
                width=110,
                height=34,
                command=lambda p=proto: self.execute_protocol(p),
            ).pack(side="left", padx=(0, 6))

            ctk.CTkButton(
                right,
                text="✏️",
                width=34,
                height=34,
                fg_color="#1c2541",
                hover_color="#00a8ff",
                command=lambda p=proto: ProtocolEditorWindow(self, existing_protocol=p),
            ).pack(side="left", padx=(0, 6))

            ctk.CTkButton(
                right,
                text="🗑",
                width=34,
                height=34,
                fg_color="#e84118",
                hover_color="#c23616",
                command=lambda pid=proto["id"], pname=proto["name"]: self._delete_protocol_ui(pid, pname),
            ).pack(side="left")

    def _delete_protocol_ui(self, pid, pname):
        if not messagebox.askyesno("Eliminar Protocolo", f"¿Deseas eliminar el protocolo '{pname}'?"):
            return
        self.protocol_manager.delete_protocol(pid)
        self._refresh_ai_prompt_in_place()
        self.refresh_protocols_list()

    @staticmethod
    def _fallback_split_protocol_steps(instructions: str) -> list:
        """
        Descomponedor determinista de respaldo en español: divide un párrafo natural en pasos
        ordenados sin omitir cláusulas cuando se trabaja offline o si falla el JSON del modelo.
        """
        raw = str(instructions or "").strip()
        if not raw:
            return []

        # 1. Separar por saltos de línea y punto y coma
        coarse_chunks = []
        for line in re.split(r"[\r\n;]+", raw):
            cleaned = re.sub(r"^\s*(?:paso\s*\d+\s*[:.-]?|\d+\s*[.):-]|\-|\•|\*)\s*", "", line, flags=re.IGNORECASE).strip()
            if cleaned:
                coarse_chunks.append(cleaned)

        # 2. Separar conectores secuenciales explícitos respetando el orden exacto
        seq_pattern = re.compile(
            r"(?:,\s*|\s+)(?:y\s+)?(?:luego|despu[eé]s|posteriormente|a\s+continuaci[oó]n|seguidamente|por\s+[uú]ltimo|finalmente)\s+"
            r"|\.\s+(?=[A-ZÁÉÍÓÚÑa-záéíóúñ])",
            flags=re.IGNORECASE,
        )
        verb_lookahead = (
            r"(?:abre|abrir|ejecuta|ejecutar|enciende|encender|apaga|apagar|activa|activar|"
            r"desactiva|desactivar|cierra|cerrar|mueve|mover|sube|subir|baja|bajar|ajusta|ajustar|"
            r"pon|poner|reproduce|reproducir|busca|buscar|escribe|escribir|crea|crear|genera|generar|"
            r"espera|esperar|aguarda|programa|programar|inicia|iniciar|levanta|levantar|sella|sellar)\b"
        )
        clause_pattern = re.compile(
            rf",\s*(?:y\s+)?(?={verb_lookahead})|\s+y\s+(?:tambi[eé]n\s+)?(?={verb_lookahead})",
            flags=re.IGNORECASE,
        )

        steps = []
        for chunk in coarse_chunks:
            for sub in seq_pattern.split(chunk):
                sub = sub.strip(" .,")
                if not sub:
                    continue
                parts = [p.strip(" .,") for p in clause_pattern.split(sub) if p.strip(" .,")]
                steps.extend(parts)

        return steps if steps else [raw]

    def _decompose_protocol_instructions(self, proto_name: str, instructions: str) -> list:
        """
        Convierte el bloque de texto libre del protocolo en una lista ordenada de pasos atómicos
        [paso_1, paso_2, ..., paso_N] usando la IA activa (temperature=0.0) con respaldo determinista.
        """
        instr = str(instructions or "").strip()
        if not instr:
            return []

        fallback_steps = self._fallback_split_protocol_steps(instr)
        provider = self.config.get("ai_provider", "DeepSeek")

        apps_names = [a.get("name", "") for a in self.config.get("apps", []) if a.get("name")]
        decomp_prompt = (
            f"Eres el planificador secuencial de Protocolos Stark de J.A.R.V.I.S.\n"
            f"El usuario definió el protocolo '{proto_name}' con estas instrucciones en lenguaje natural:\n"
            f"\"\"\"{instr}\"\"\"\n\n"
            f"Aplicaciones/scripts registrados: {apps_names}\n\n"
            "TAREA: Descompón las instrucciones en una lista JSON ordenada de pasos ejecutables bajo la clave \"steps\".\n"
            "REGLAS ESTRICTAS E INQUEBRANTABLES:\n"
            "1. ORDEN 100% EXACTO: Mantén exactamente el mismo orden cronológico en que el usuario escribió las acciones de principio a fin.\n"
            "2. CERO OMISIONES: Toda acción mencionada por el usuario (abrir app/script, mover pieza del traje/hardware, encender/apagar domótica, esperar X segundos, recordar algo, usar ratón/teclado en un programa) DEBE aparecer como paso.\n"
            "3. UN SISTEMA POR PASO: Separa acciones de sistemas distintos en pasos independientes. Si dos micro-acciones ocurren seguidas DENTRO de la misma aplicación externa con interfaz gráfica (ej. 'abre Chrome y entra a YouTube a poner villancicos'), agrúpalas en un solo paso claro sobre esa app (ej. 'En Chrome entra a YouTube y reproduce villancicos').\n"
            "4. Responde ÚNICAMENTE con JSON válido con el formato exacto: {\"steps\": [\"paso 1\", \"paso 2\"]}"
        )

        try:
            if provider == "DeepSeek" and self.config.get("deepseek_api_key"):
                import requests
                resp = requests.post(
                    "https://api.deepseek.com/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.config.get('deepseek_api_key')}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self.config.get("deepseek_model", "deepseek-chat"),
                        "messages": [{"role": "user", "content": decomp_prompt}],
                        "response_format": {"type": "json_object"},
                        "temperature": 0.0,
                        "max_tokens": 1024,
                    },
                    timeout=20,
                )
                if resp.status_code == 200:
                    raw_json = resp.json()["choices"][0]["message"].get("content", "{}")
                    parsed = json.loads(raw_json)
                    ai_steps = [str(s).strip() for s in (parsed.get("steps") or []) if str(s).strip()]
                    if ai_steps:
                        return ai_steps
            elif provider != "DeepSeek" and self.config.get("gemini_api_key"):
                import google.generativeai as genai
                genai.configure(api_key=self.config.get("gemini_api_key"))
                model = genai.GenerativeModel(self.config.get("gemini_model", "gemini-3.5-flash"))
                resp = model.generate_content(
                    decomp_prompt,
                    generation_config={"temperature": 0.0, "max_output_tokens": 1024},
                )
                txt = (resp.text or "").strip()
                m = re.search(r"\{.*\}", txt, re.DOTALL)
                if m:
                    parsed = json.loads(m.group(0))
                    ai_steps = [str(s).strip() for s in (parsed.get("steps") or []) if str(s).strip()]
                    if ai_steps:
                        return ai_steps
        except Exception as ex:
            logger.warning(f"Decomposición IA de protocolo usó respaldo determinista: {ex}")

        return fallback_steps

    def _wait_for_protocol_async_completion(self, timeout_sec: float = 240.0) -> bool:
        """
        Bloquea el hilo del protocolo hasta que cualquier tarea asíncrona en curso (como ComputerAgent)
        termine por completo antes de permitir que inicie el siguiente paso.
        Devuelve False si fue abortado por el usuario (Esc).
        """
        t0 = time.time()
        while time.time() - t0 < timeout_sec:
            if getattr(self, "_protocol_abort_requested", False):
                return False
            ca = getattr(self, "computer_agent", None)
            if ca is not None and getattr(ca, "kill_switch_triggered", False):
                self._protocol_abort_requested = True
                return False
            if ca is None or not getattr(ca, "is_running", False):
                break
            time.sleep(0.20)
        return not getattr(self, "_protocol_abort_requested", False)

    def _execute_single_protocol_step_sync(
        self,
        proto_name: str,
        step_idx: int,
        total_steps: int,
        step_text: str,
        completed_history: list,
    ) -> str:
        """
        Ejecuta un único paso atómico del protocolo en una instancia aislada de herramientas,
        garantizando que la herramienta real se invoque de inmediato (sin diferir) y esperando
        a que concluya cualquier acción de Computer Use antes de retornar.
        """
        # Soporte nativo directo para pasos explícitos de espera ("espera 5 segundos", "aguarda 2 s")
        m_wait = re.match(
            r"^\s*(?:espera|esperar|aguarda|aguardar|pausa(?:\s+de)?)\s+(\d+(?:\.\d+)?)\s*(segundos?|segs?|s|minutos?|mins?|m)\b",
            step_text,
            flags=re.IGNORECASE,
        )
        if m_wait:
            val = float(m_wait.group(1))
            unit = m_wait.group(2).lower()
            secs = val * 60.0 if unit.startswith("m") else val
            end_t = time.time() + max(0.1, min(secs, 300.0))
            while time.time() < end_t:
                if getattr(self, "_protocol_abort_requested", False):
                    return "Espera cancelada por parada de emergencia."
                time.sleep(0.15)
            return f"Espera completada ({secs:.1f}s)."

        step_tools_invoked = []

        def _wrap_cb(tool_label, fn):
            def _inner(*a, **kw):
                prev_defer = self._defer_actions_mode
                self._defer_actions_mode = False
                try:
                    res = fn(*a, **kw)
                finally:
                    self._defer_actions_mode = prev_defer
                step_tools_invoked.append((tool_label, str(res)))
                return res
            return _inner

        step_sys_prompt = (
            self.build_effective_system_prompt()
            + "\n\nMODO EJECUCIÓN ATÓMICA DE PROTOCOLO STARK:\n"
            "- Estás ejecutando UN SOLO PASO puntual dentro de un protocolo secuencial.\n"
            "- DEBES invocar directamente la herramienta correspondiente a ESTE paso ahora mismo sin hacer preguntas ni pedir confirmación.\n"
            "- NO invoques `activate_protocol` ni adelantes pasos futuros; ejecuta única y exclusivamente el paso actual."
        )

        cb_kwargs = dict(
            system_instruction=step_sys_prompt,
            open_app_callback=_wrap_cb("open_external_app", lambda app_name: self.open_app_by_name(app_name, allow_defer=False)),
            generate_image_callback=_wrap_cb("generate_ai_image", self.trigger_image_generation),
            control_computer_callback=_wrap_cb("control_computer", self.trigger_computer_control),
            save_memory_callback=_wrap_cb("save_user_memory", self.handle_save_memory_tool),
            delete_memory_callback=_wrap_cb("delete_user_memory", self.handle_delete_memory_tool),
            create_schedule_callback=_wrap_cb("create_schedule", self.handle_create_schedule_tool),
            manage_schedules_callback=_wrap_cb("manage_schedules", self.handle_manage_schedules_tool),
            open_cad_model_callback=_wrap_cb("open_cad_model", self.handle_open_cad_model_tool),
            control_hardware_callback=_wrap_cb("control_hardware", self.handle_control_hardware_tool),
            control_smart_home_callback=_wrap_cb("control_smart_home", self.handle_control_smart_home_tool),
            activate_protocol_callback=None,
            manage_protocols_callback=_wrap_cb("manage_protocols", self.handle_manage_protocols_tool),
        )

        provider = self.config.get("ai_provider", "DeepSeek")
        step_client = self._create_protocol_step_ai_client(provider, cb_kwargs)
        if step_client is None:
            return "Error: Cliente de IA no disponible para ejecutar el paso."

        prev_ctx = (
            "Pasos ya completados antes de este:\n" + "\n".join(f"  { idx }. { txt }" for idx, txt in completed_history) + "\n\n"
            if completed_history
            else ""
        )
        prompt = (
            f"{prev_ctx}"
            f"[PROTOCOLO '{proto_name}' — PASO {step_idx} DE {total_steps}]\n"
            f"Ejecuta AHORA MISMO y sin omitir nada esta única instrucción: \"{step_text}\""
        )

        ai_reply = step_client.send_message(prompt)

        # Si el paso es accionable pero el modelo solo respondió con texto sin llamar herramienta, forzar 1 reintento inmediato
        purely_verbal = bool(
            re.match(r"^\s*(?:di|dime|saluda|salúdame|felicita|responde|comenta|avisa\s+en\s+el\s+chat)\b", step_text, flags=re.IGNORECASE)
        )
        if not step_tools_invoked and not purely_verbal:
            retry_prompt = (
                f"ATENCIÓN OBLIGATORIA: No invocaste ninguna herramienta para el Paso {step_idx} (\"{step_text}\"). "
                "Invoca AHORA MISMO la herramienta exacta (open_external_app, control_hardware, control_smart_home, "
                "control_computer, open_cad_model o create_schedule) para ejecutarlo."
            )
            ai_reply = step_client.send_message(retry_prompt)

        # Esperar a que termine cualquier tarea asíncrona disparada (ej. ComputerAgent en Chrome o CAD)
        ok_not_aborted = self._wait_for_protocol_async_completion()
        if not ok_not_aborted:
            return "Cancelado por parada de emergencia (Esc)."

        # Breve pausa de estabilización entre pasos consecutivos para respetar el orden físico en Windows/hardware
        time.sleep(0.45)

        if step_tools_invoked:
            return "; ".join(f"{lbl}: {res}" for lbl, res in step_tools_invoked)
        return str(ai_reply or "Paso ejecutado.").strip()

    def _create_protocol_step_ai_client(self, provider: str, cb_kwargs: dict):
        """Crea un cliente ligero aislado para un paso individual del protocolo."""
        if provider == "DeepSeek":
            api_key = self.config.get("deepseek_api_key")
            model = self.config.get("deepseek_model", "deepseek-v4-pro")
            if api_key:
                return JarvisDeepSeekAI(api_key=api_key, model_name=model, **cb_kwargs)
        else:
            api_key = self.config.get("gemini_api_key")
            model = self.config.get("gemini_model", "gemini-3.5-flash")
            if api_key:
                return JarvisAI(api_key=api_key, model_name=model, **cb_kwargs)
        return None

    def _start_protocol_runner_thread(self, proto: dict, announce_user_bubble: bool = True) -> list:
        """
        Descompone y lanza en un hilo dedicado la ejecución estrictamente secuencial (1 -> 2 -> ... -> N)
        del protocolo indicado. Devuelve la lista ordenada de pasos detectados.
        """
        pname = proto.get("name", "Protocolo")
        instr = str(proto.get("instructions") or "").strip()
        steps = self._decompose_protocol_instructions(pname, instr)
        if not steps:
            return []

        if announce_user_bubble:
            try:
                self.after(0, lambda: self.add_chat_bubble("Usuario", f"⚡ Activar {pname}"))
            except Exception:
                pass

        def _runner():
            self._protocol_running = True
            self._protocol_abort_requested = False
            if hasattr(self, "computer_agent") and self.computer_agent:
                self.computer_agent.kill_switch_triggered = False

            total = len(steps)
            completed_log = []
            self.console_log(f"⚡ [PROTOCOLO SECUENCIAL INICIADO]: '{pname}' ({total} pasos en orden estricto)")

            try:
                for idx, step_txt in enumerate(steps, 1):
                    if self._protocol_abort_requested:
                        break

                    self.console_log(f"⚡ [{pname} — Paso {idx}/{total}]: {step_txt}")
                    try:
                        self.after(0, lambda i=idx, t=total, p=pname: self.show_toast(f"⚡ {p}: Paso {i}/{t}"))
                    except Exception:
                        pass

                    step_res = self._execute_single_protocol_step_sync(
                        proto_name=pname,
                        step_idx=idx,
                        total_steps=total,
                        step_text=step_txt,
                        completed_history=[(j, s) for j, (s, _) in enumerate(completed_log, 1)],
                    )
                    completed_log.append((step_txt, step_res))

                    if self._protocol_abort_requested:
                        break

                if self._protocol_abort_requested:
                    summary_msg = (
                        f"🛑 Protocolo **{pname}** detenido manualmente tras {len(completed_log)}/{total} pasos, Señor."
                    )
                else:
                    lines_md = "\n".join(f"{i}. **{s}**" for i, (s, _) in enumerate(completed_log, 1))
                    summary_msg = (
                        f"✅ Protocolo **{pname}** ejecutado al 100% en orden estricto ({len(completed_log)}/{total} pasos):\n{lines_md}"
                    )

                self._record_async_jarvis_message(summary_msg)
                try:
                    self.after(0, lambda m=summary_msg: self.add_chat_bubble("J.A.R.V.I.S.", m))
                except Exception:
                    pass
                self.notify_task_completion(
                    f"⚡ {pname}",
                    f"Completados {len(completed_log)}/{total} pasos en orden.",
                    level="warning" if self._protocol_abort_requested else "success",
                )
            except Exception as ex:
                err_txt = f"Se produjo un error durante el protocolo **{pname}**: {ex}"
                logger.error(err_txt)
                try:
                    self.after(0, lambda m=err_txt: self.add_chat_bubble("J.A.R.V.I.S.", m))
                except Exception:
                    pass
            finally:
                self._protocol_running = False
                try:
                    if not (hasattr(self, "computer_agent") and self.computer_agent and self.computer_agent.is_running):
                        self.after(0, lambda: self.btn_send.configure(state="normal", text="ENVIAR"))
                except Exception:
                    pass

        threading.Thread(target=_runner, daemon=True, name=f"protocol_{pname}").start()
        return steps

    def execute_protocol(self, proto: dict) -> str:
        """
        Cuando el usuario pulsa ▶ ACTIVAR en la pestaña Protocolos, descompone las instrucciones
        en pasos atómicos y los ejecuta uno por uno en estricto orden secuencial sin omitir ninguno.
        """
        pname = proto.get("name", "Protocolo")
        if not self.jarvis_ai:
            messagebox.showwarning("IA no configurada", "Configura primero tu API Key de DeepSeek o Gemini en Configuración.")
            return "Error: IA no configurada."
        if getattr(self, "_protocol_running", False):
            self.show_toast("Ya hay un protocolo en ejecución")
            return "Aviso: Ya hay un protocolo ejecutándose."

        self.show_toast(f"Activando {pname}...")
        steps = self._start_protocol_runner_thread(proto, announce_user_bubble=True)
        return f"Éxito: Protocolo '{pname}' iniciado en orden estricto ({len(steps)} pasos)."

    def handle_activate_protocol_tool(self, protocol_name: str) -> str:
        """
        Cuando el usuario pide activar un protocolo por voz o chat, inicia el Motor Secuencial
        de Protocolos Stark para garantizar 0 omisiones y orden exacto 1..N.
        """
        proto = self.protocol_manager.find_protocol(protocol_name)
        if not proto:
            avail = ", ".join(f"'{p['name']}'" for p in self.protocol_manager.list_all())
            return f"No se encontró ningún protocolo llamado '{protocol_name}'. Protocolos disponibles: {avail}."

        if getattr(self, "_protocol_running", False):
            return f"El protocolo '{proto['name']}' o un protocolo previo ya se encuentra en ejecución."

        pname = proto["name"]
        instr = proto.get("instructions", "")
        preview_steps = self._fallback_split_protocol_steps(instr)
        self.console_log(f"⚡ [PROTOCOLO ACTIVADO VÍA CHAT/VOZ]: {pname} -> {instr}")

        if self._defer_actions_mode:
            self._deferred_action_queue.append(
                lambda p=proto: self._start_protocol_runner_thread(p, announce_user_bubble=False)
            )
        else:
            self._start_protocol_runner_thread(proto, announce_user_bubble=False)

        return (
            f"Éxito: El Motor Secuencial Stark ya inició el protocolo '{pname}' y ejecutará sus pasos "
            f"({len(preview_steps)} acciones detectadas) uno por uno en estricto orden sin omitir ninguno. "
            "NO invoques otras herramientas en este turno; confirma brevemente al usuario que el protocolo ha sido activado."
        )

    def handle_manage_protocols_tool(self, action="list", name="", instructions="") -> str:
        act = str(action or "list").strip().lower()
        if act in ("delete", "remove", "eliminar", "borrar"):
            ok = self.protocol_manager.delete_protocol(name)
            self._refresh_ai_prompt_in_place()
            self.after(0, self.refresh_protocols_list)
            return f"Éxito: Protocolo '{name}' eliminado." if ok else f"No se encontró el protocolo '{name}'."

        if act in ("create", "upsert", "crear", "guardar", "update"):
            saved = self.protocol_manager.upsert_protocol(
                name=name,
                instructions=instructions,
            )
            self._refresh_ai_prompt_in_place()
            self.after(0, self.refresh_protocols_list)
            return f"Éxito: Protocolo '{saved['name']}' guardado."

        return "Protocolos registrados:\n" + self.protocol_manager.format_for_prompt()

    # ==========================================
    # VIEW: CONFIGURATION & PERSONALIZATION
    # ==========================================
    def create_config_view(self):
        frame = ctk.CTkFrame(self.views_container, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=0)
        frame.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(frame, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ctk.CTkLabel(header, text="CENTRAL DE CONFIGURACIÓN Y PERSONALIZACIÓN", font=("Segoe UI", 18, "bold"), text_color="#00e5ff").pack(anchor="w")
        ctk.CTkLabel(
            header,
            text="Personaliza cómo se comporta J.A.R.V.I.S., tu perfil y memoria permanente, apariencia, voz y credenciales.",
            font=("Segoe UI", 11),
            text_color="#57606f"
        ).pack(anchor="w")

        scroll_body = ctk.CTkScrollableFrame(frame, fg_color="#080c16", border_width=1, border_color="#1b2538")
        scroll_body.grid(row=1, column=0, sticky="nsew", pady=4)
        scroll_body.grid_columnconfigure(0, weight=1)

        # -------------------------------------------------------
        # 1. COMPORTAMIENTO Y PERSONALIDAD DE J.A.R.V.I.S.
        # -------------------------------------------------------
        ctk.CTkLabel(
            scroll_body,
            text="🤖 COMPORTAMIENTO Y PERSONALIDAD DE J.A.R.V.I.S.",
            font=("Segoe UI", 13, "bold"),
            text_color="#00e5ff"
        ).pack(anchor="w", padx=15, pady=(15, 8))

        frame_persona = ctk.CTkFrame(scroll_body, fg_color="#0e1726", border_width=1, border_color="#1f2d40", corner_radius=8)
        frame_persona.pack(fill="x", padx=20, pady=(0, 15))

        row_p1 = ctk.CTkFrame(frame_persona, fg_color="transparent")
        row_p1.pack(fill="x", padx=15, pady=(12, 6))

        ctk.CTkLabel(row_p1, text="Cómo debe llamarte:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 8))
        self.opt_user_title = ctk.CTkOptionMenu(
            row_p1,
            values=["Señor", "Jefe", "Creador", "Mi nombre", "Amigo"],
            width=150
        )
        self.opt_user_title.pack(side="left", padx=(0, 20))

        ctk.CTkLabel(row_p1, text="Estilo de personalidad:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 8))
        self.opt_personality = ctk.CTkOptionMenu(
            row_p1,
            values=[
                "Clásico Stark (Sofisticado y leal)",
                "Directo y Conciso",
                "Sarcástico e Ingenioso",
                "Amigable y Cercano",
                "Técnico y Académico"
            ],
            width=250
        )
        self.opt_personality.pack(side="left")

        row_p2 = ctk.CTkFrame(frame_persona, fg_color="transparent")
        row_p2.pack(fill="x", padx=15, pady=(4, 8))
        ctk.CTkLabel(row_p2, text="Extensión de las respuestas:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 8))
        self.opt_resp_length = ctk.CTkOptionMenu(
            row_p2,
            values=["Breve y al grano", "Equilibrada", "Detallada"],
            width=180
        )
        self.opt_resp_length.pack(side="left")

        ctk.CTkLabel(
            frame_persona,
            text="Instrucciones base del sistema (Cómo actúa J.A.R.V.I.S.):",
            font=("Segoe UI", 11, "bold"),
            text_color="#a5b1c2"
        ).pack(anchor="w", padx=15, pady=(4, 2))
        self.txt_system_prompt = ctk.CTkTextbox(frame_persona, height=90, fg_color="#080c16", border_width=1, border_color="#1b2538", font=("Segoe UI", 11))
        self.txt_system_prompt.pack(fill="x", padx=15, pady=(0, 14))

        # -------------------------------------------------------
        # 2. COSAS SOBRE MÍ Y MEMORIA PERMANENTE DEL USUARIO
        # -------------------------------------------------------
        ctk.CTkLabel(
            scroll_body,
            text="👤 COSAS SOBRE MÍ Y MEMORIA PERMANENTE",
            font=("Segoe UI", 13, "bold"),
            text_color="#ffb300"
        ).pack(anchor="w", padx=15, pady=(5, 8))

        frame_about = ctk.CTkFrame(scroll_body, fg_color="#0e1726", border_width=1, border_color="#1f2d40", corner_radius=8)
        frame_about.pack(fill="x", padx=20, pady=(0, 15))

        row_name = ctk.CTkFrame(frame_about, fg_color="transparent")
        row_name.pack(fill="x", padx=15, pady=(12, 6))
        ctk.CTkLabel(row_name, text="Tu Nombre:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 10))
        self.ent_user_name = ctk.CTkEntry(row_name, width=240, placeholder_text="Ej: Edwin / Mau")
        self.ent_user_name.pack(side="left")

        ctk.CTkLabel(
            frame_about,
            text="Cosas sobre mí (canción favorita, gustos, qué estudias/trabajas, rutinas, preferencias):",
            font=("Segoe UI", 11, "bold"),
            text_color="#a5b1c2"
        ).pack(anchor="w", padx=15, pady=(4, 2))
        self.txt_about_me = ctk.CTkTextbox(frame_about, height=85, fg_color="#080c16", border_width=1, border_color="#1b2538", font=("Segoe UI", 12))
        self.txt_about_me.pack(fill="x", padx=15, pady=(0, 10))

        # Learned Memories Manager inside Config
        ctk.CTkLabel(
            frame_about,
            text="🧠 Recuerdos guardados en la Memoria Permanente de J.A.R.V.I.S.:",
            font=("Segoe UI", 11, "bold"),
            text_color="#00e5ff"
        ).pack(anchor="w", padx=15, pady=(4, 4))

        add_mem_row = ctk.CTkFrame(frame_about, fg_color="transparent")
        add_mem_row.pack(fill="x", padx=15, pady=(0, 6))
        self.ent_mem_key = ctk.CTkEntry(add_mem_row, width=170, placeholder_text="Dato (ej. Canción favorita)")
        self.ent_mem_key.pack(side="left", padx=(0, 6))
        self.ent_mem_val = ctk.CTkEntry(add_mem_row, placeholder_text="Valor (ej. Viva La Vida - Coldplay)")
        self.ent_mem_val.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(
            add_mem_row,
            text="+ Guardar Recuerdo",
            width=135,
            fg_color="#10ac84",
            hover_color="#1dd1a1",
            font=("Segoe UI", 11, "bold"),
            command=self._add_memory_from_config_ui
        ).pack(side="right")

        self.memory_list_container = ctk.CTkFrame(frame_about, fg_color="#080c16", corner_radius=6)
        self.memory_list_container.pack(fill="x", padx=15, pady=(2, 14))

        # -------------------------------------------------------
        # 3. APARIENCIA, FUENTE, VOZ Y SISTEMA
        # -------------------------------------------------------
        ctk.CTkLabel(
            scroll_body,
            text="🎨 APARIENCIA, TAMAÑO DE FUENTE, VOZ Y AVISOS",
            font=("Segoe UI", 13, "bold"),
            text_color="#00e5ff"
        ).pack(anchor="w", padx=15, pady=(5, 8))

        frame_ui = ctk.CTkFrame(scroll_body, fg_color="#0e1726", border_width=1, border_color="#1f2d40", corner_radius=8)
        frame_ui.pack(fill="x", padx=20, pady=(0, 15))

        row_ui1 = ctk.CTkFrame(frame_ui, fg_color="transparent")
        row_ui1.pack(fill="x", padx=15, pady=(12, 8))

        ctk.CTkLabel(row_ui1, text="Tamaño de fuente del chat:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 8))
        self.opt_font_size = ctk.CTkOptionMenu(
            row_ui1,
            values=["Pequeña (11)", "Normal (13)", "Grande (15)", "Extra Grande (17)"],
            width=165,
            command=self._on_font_option_preview
        )
        self.opt_font_size.pack(side="left", padx=(0, 22))

        ctk.CTkLabel(row_ui1, text="Velocidad de voz (TTS):", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 8))
        self.opt_tts_speed = ctk.CTkOptionMenu(
            row_ui1,
            values=["Pausada (-10%)", "Normal (+0%)", "Rápida (+15%)", "Muy rápida (+25%)"],
            width=165
        )
        self.opt_tts_speed.pack(side="left")

        row_ui2 = ctk.CTkFrame(frame_ui, fg_color="transparent")
        row_ui2.pack(fill="x", padx=15, pady=(4, 14))

        self.sw_wake_word = ctk.CTkSwitch(
            row_ui2,
            text='Requerir palabra clave "Jarvis" en Live Talking',
            font=("Segoe UI", 11),
            progress_color="#00e5ff"
        )
        self.sw_wake_word.pack(side="left", padx=(0, 24))

        self.sw_notifications = ctk.CTkSwitch(
            row_ui2,
            text="Notificaciones nativas de escritorio y sonido al terminar tareas/alarmas",
            font=("Segoe UI", 11),
            progress_color="#2ed573"
        )
        self.sw_notifications.pack(side="left")

        # -------------------------------------------------------
        # 3B. PROGRAMA CAD / 3D PREDETERMINADO (FREECAD, CREALITY, ETC.)
        # -------------------------------------------------------
        ctk.CTkLabel(
            scroll_body,
            text="📐 PROGRAMA PREDETERMINADO PARA ABRIR MODELOS CAD / 3D",
            font=("Segoe UI", 13, "bold"),
            text_color="#00ffcc"
        ).pack(anchor="w", padx=15, pady=(5, 8))

        frame_cad_cfg = ctk.CTkFrame(scroll_body, fg_color="#0e1726", border_width=1, border_color="#1f2d40", corner_radius=8)
        frame_cad_cfg.pack(fill="x", padx=20, pady=(0, 15))

        row_cad1 = ctk.CTkFrame(frame_cad_cfg, fg_color="transparent")
        row_cad1.pack(fill="x", padx=15, pady=(12, 6))

        ctk.CTkLabel(
            row_cad1,
            text="Abrir modelos automáticamente en:",
            font=("Segoe UI", 11, "bold"),
            text_color="#a5b1c2"
        ).pack(side="left", padx=(0, 10))

        self.opt_cad_program = ctk.CTkOptionMenu(
            row_cad1,
            values=[
                "FreeCAD",
                "Creality Print",
                "UltiMaker Cura",
                "Bambu Studio",
                "PrusaSlicer",
                "OrcaSlicer",
                "Fusion 360",
                "Blender",
                "Predeterminado de Windows",
                "Personalizado (.exe)",
            ],
            width=220
        )
        self.opt_cad_program.pack(side="left")

        row_cad2 = ctk.CTkFrame(frame_cad_cfg, fg_color="transparent")
        row_cad2.pack(fill="x", padx=15, pady=(2, 12))

        ctk.CTkLabel(
            row_cad2,
            text="Ruta del ejecutable (Opcional — detección automática si se deja vacío):",
            font=("Segoe UI", 10),
            text_color="#7f8fa6"
        ).pack(anchor="w", pady=(0, 3))

        cad_path_bar = ctk.CTkFrame(row_cad2, fg_color="transparent")
        cad_path_bar.pack(fill="x")

        self.ent_cad_path = ctk.CTkEntry(
            cad_path_bar,
            placeholder_text="Automático (ej. FreeCAD 1.1 detectado solo) o ruta C:\\...\\programa.exe"
        )
        self.ent_cad_path.pack(side="left", fill="x", expand=True, padx=(0, 8))

        def _browse_cad_exe():
            p = filedialog.askopenfilename(
                title="Seleccionar ejecutable de programa CAD o Laminador 3D",
                filetypes=[("Ejecutables (*.exe)", "*.exe"), ("Todos los archivos", "*.*")]
            )
            if p:
                self.ent_cad_path.delete(0, "end")
                self.ent_cad_path.insert(0, p)

        ctk.CTkButton(
            cad_path_bar,
            text="📂 Examinar",
            width=105,
            fg_color="#1c2541",
            hover_color="#3a0ca3",
            font=("Segoe UI", 11, "bold"),
            command=_browse_cad_exe
        ).pack(side="right")

        # -------------------------------------------------------
        # 3C. MÉTODO DE PAGO Y DIRECCIÓN DE ENTREGA (STARK PAY — DPAPI)
        # -------------------------------------------------------
        ctk.CTkLabel(
            scroll_body,
            text="💳 MÉTODO DE PAGO Y ENTREGA (STARK PAY — BÓVEDA ENCRIPTADA)",
            font=("Segoe UI", 13, "bold"),
            text_color="#ffb300",
        ).pack(anchor="w", padx=15, pady=(5, 8))

        frame_pay_cfg = ctk.CTkFrame(
            scroll_body,
            fg_color="#0e1726",
            border_width=1,
            border_color="#1f2d40",
            corner_radius=8,
        )
        frame_pay_cfg.pack(fill="x", padx=20, pady=(0, 15))

        self.lbl_payment_vault_status = ctk.CTkLabel(
            frame_pay_cfg,
            text="⚪ Sin tarjeta guardada actualmente.",
            font=("Segoe UI", 11, "bold"),
            text_color="#a5b1c2",
            anchor="w",
        )
        self.lbl_payment_vault_status.pack(fill="x", padx=15, pady=(12, 4))

        ctk.CTkLabel(
            frame_pay_cfg,
            text="🔒 Seguridad Stark: Tus datos se cifran localmente con Windows DPAPI. J.A.R.V.I.S. siempre mostrará el resumen del carrito y esperará tu confirmación explícita antes de pagar.",
            font=("Segoe UI", 10),
            text_color="#7f8fa6",
            wraplength=680,
            justify="left",
            anchor="w",
        ).pack(fill="x", padx=15, pady=(0, 8))

        row_pay1 = ctk.CTkFrame(frame_pay_cfg, fg_color="transparent")
        row_pay1.pack(fill="x", padx=15, pady=(2, 6))
        ctk.CTkLabel(row_pay1, text="Nombre del Titular:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 8))
        self.ent_pay_holder = ctk.CTkEntry(row_pay1, width=250, placeholder_text="Ej: MAURICIO SANCHEZ")
        self.ent_pay_holder.pack(side="left", padx=(0, 18))

        ctk.CTkLabel(row_pay1, text="Teléfono (entregas):", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 8))
        self.ent_pay_phone = ctk.CTkEntry(row_pay1, width=165, placeholder_text="Ej: 5512345678")
        self.ent_pay_phone.pack(side="left")

        row_pay2 = ctk.CTkFrame(frame_pay_cfg, fg_color="transparent")
        row_pay2.pack(fill="x", padx=15, pady=(2, 6))
        ctk.CTkLabel(row_pay2, text="Número de Tarjeta:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 8))
        self.ent_pay_number = ctk.CTkEntry(row_pay2, width=220, placeholder_text="16 dígitos sin espacios", show="•")
        self.ent_pay_number.pack(side="left", padx=(0, 16))

        ctk.CTkLabel(row_pay2, text="Vencimiento:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 6))
        self.ent_pay_expiry = ctk.CTkEntry(row_pay2, width=85, placeholder_text="MM/AA")
        self.ent_pay_expiry.pack(side="left", padx=(0, 16))

        ctk.CTkLabel(row_pay2, text="CVV:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 6))
        self.ent_pay_cvv = ctk.CTkEntry(row_pay2, width=75, placeholder_text="•••", show="•")
        self.ent_pay_cvv.pack(side="left")

        row_pay3 = ctk.CTkFrame(frame_pay_cfg, fg_color="transparent")
        row_pay3.pack(fill="x", padx=15, pady=(2, 8))
        ctk.CTkLabel(
            row_pay3,
            text="Dirección de entrega / facturación predeterminada (para pedidos a domicilio o envíos):",
            font=("Segoe UI", 11, "bold"),
            text_color="#a5b1c2",
        ).pack(anchor="w", pady=(0, 3))
        self.ent_pay_address = ctk.CTkEntry(
            row_pay3,
            placeholder_text="Calle, Número, Colonia, Ciudad, C.P. y referencias de entrega",
        )
        self.ent_pay_address.pack(fill="x")

        row_pay_btns = ctk.CTkFrame(frame_pay_cfg, fg_color="transparent")
        row_pay_btns.pack(fill="x", padx=15, pady=(4, 14))
        self._pay_fields_visible = False

        ctk.CTkButton(
            row_pay_btns,
            text="💾 Guardar Método de Pago",
            font=("Segoe UI", 11, "bold"),
            fg_color="#2ed573",
            hover_color="#26af5f",
            text_color="#050b16",
            width=195,
            height=32,
            command=self._save_payment_method_from_ui,
        ).pack(side="left", padx=(0, 8))

        self.btn_toggle_pay_vis = ctk.CTkButton(
            row_pay_btns,
            text="👁 Mostrar datos",
            font=("Segoe UI", 11, "bold"),
            fg_color="#1c2541",
            hover_color="#00a8ff",
            width=130,
            height=32,
            command=self._toggle_payment_fields_visibility,
        )
        self.btn_toggle_pay_vis.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            row_pay_btns,
            text="🗑 Eliminar Tarjeta",
            font=("Segoe UI", 11, "bold"),
            fg_color="#e84118",
            hover_color="#c23616",
            width=140,
            height=32,
            command=self._clear_payment_method_from_ui,
        ).pack(side="left")

        # -------------------------------------------------------
        # 4. CREDENCIALES DE IA (DEEPSEEK / GEMINI)
        # -------------------------------------------------------
        ctk.CTkLabel(
            scroll_body,
            text="🔑 PROVEEDOR Y CREDENCIALES DE INTELIGENCIA ARTIFICIAL",
            font=("Segoe UI", 13, "bold"),
            text_color="#00e5ff"
        ).pack(anchor="w", padx=15, pady=(5, 8))

        self.lbl_provider_sel = ctk.CTkLabel(scroll_body, text="Proveedor de IA Activo:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2")
        self.lbl_provider_sel.pack(anchor="w", padx=20, pady=2)

        self.opt_ai_provider = ctk.CTkOptionMenu(
            scroll_body,
            values=["DeepSeek", "Gemini"],
            width=250,
            command=self.on_ai_provider_changed
        )
        self.opt_ai_provider.pack(anchor="w", padx=20, pady=(0, 12))

        self.frame_deepseek = ctk.CTkFrame(scroll_body, fg_color="#0e1726", border_width=1, border_color="#1f2d40", corner_radius=6)
        self.frame_deepseek.pack(fill="x", padx=20, pady=(0, 12))
        ctk.CTkLabel(self.frame_deepseek, text="Configuración DeepSeek", font=("Segoe UI", 12, "bold"), text_color="#00d2d3").pack(anchor="w", padx=15, pady=(10, 5))
        ctk.CTkLabel(self.frame_deepseek, text="DeepSeek API Key:", font=("Segoe UI", 11), text_color="#a5b1c2").pack(anchor="w", padx=15, pady=2)
        self.ent_deepseek_key = ctk.CTkEntry(self.frame_deepseek, placeholder_text="sk-...", width=480, show="*")
        self.ent_deepseek_key.pack(anchor="w", padx=15, pady=(0, 8))
        ctk.CTkLabel(self.frame_deepseek, text="Modelo de DeepSeek:", font=("Segoe UI", 11), text_color="#a5b1c2").pack(anchor="w", padx=15, pady=2)
        self.opt_deepseek_model = ctk.CTkOptionMenu(
            self.frame_deepseek,
            values=["deepseek-v4-pro", "deepseek-flash", "deepseek-chat", "deepseek-reasoner"],
            width=250
        )
        self.opt_deepseek_model.pack(anchor="w", padx=15, pady=(0, 12))

        self.frame_gemini = ctk.CTkFrame(scroll_body, fg_color="#0e1726", border_width=1, border_color="#1f2d40", corner_radius=6)
        self.frame_gemini.pack(fill="x", padx=20, pady=(0, 15))
        ctk.CTkLabel(self.frame_gemini, text="Configuración Gemini AI", font=("Segoe UI", 12, "bold"), text_color="#00e5ff").pack(anchor="w", padx=15, pady=(10, 5))
        ctk.CTkLabel(self.frame_gemini, text="Gemini API Key:", font=("Segoe UI", 11), text_color="#a5b1c2").pack(anchor="w", padx=15, pady=2)
        self.ent_api_key = ctk.CTkEntry(self.frame_gemini, placeholder_text="AIzaSy...", width=480, show="*")
        self.ent_api_key.pack(anchor="w", padx=15, pady=(0, 8))
        ctk.CTkLabel(self.frame_gemini, text="Modelo de Gemini:", font=("Segoe UI", 11), text_color="#a5b1c2").pack(anchor="w", padx=15, pady=2)
        self.opt_model = ctk.CTkOptionMenu(
            self.frame_gemini,
            values=[
                "gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.6-flash",
                "gemini-3.1-pro", "gemini-3.1-flash-lite", "gemini-3-flash",
                "gemini-1.5-flash", "gemini-1.5-pro"
            ],
            width=250
        )
        self.opt_model.pack(anchor="w", padx=15, pady=(0, 12))

        # Save Configuration Button
        self.btn_save_config = ctk.CTkButton(
            scroll_body,
            text="💾 GUARDAR PERSONALIZACIÓN Y CONECTAR SISTEMA",
            font=("Segoe UI", 13, "bold"),
            fg_color="#00a8ff",
            hover_color="#00c0ff",
            height=42,
            command=self.save_config_from_fields
        )
        self.btn_save_config.pack(anchor="w", padx=20, pady=(6, 30))

        return frame

    def _on_font_option_preview(self, selection):
        import re
        m = re.search(r"(\d+)", str(selection))
        if m:
            self.apply_font_size(int(m.group(1)))

    def _add_memory_from_config_ui(self):
        k = self.ent_mem_key.get().strip()
        v = self.ent_mem_val.get().strip()
        if not k or not v:
            self.show_toast("Ingrese dato y valor para recordar")
            return
        self.memory_store.upsert(k, v, "preferencia")
        self.ent_mem_key.delete(0, "end")
        self.ent_mem_val.delete(0, "end")
        self.refresh_memory_cards_in_config()
        self._refresh_ai_prompt_in_place()
        self.show_toast("Recuerdo guardado en memoria")

    def _delete_memory_from_config_ui(self, mem_id):
        self.memory_store.delete(mem_id)
        self.refresh_memory_cards_in_config()
        self._refresh_ai_prompt_in_place()

    def refresh_memory_cards_in_config(self):
        if not hasattr(self, "memory_list_container"):
            return
        for w in self.memory_list_container.winfo_children():
            w.destroy()

        items = self.memory_store.list_all()
        if not items:
            ctk.CTkLabel(
                self.memory_list_container,
                text="Sin recuerdos guardados todavía. Puedes añadir uno arriba o decirle cosas a J.A.R.V.I.S. en el chat.",
                font=("Segoe UI", 11),
                text_color="#57606f"
            ).pack(anchor="w", padx=10, pady=8)
            return

        for it in items:
            row = ctk.CTkFrame(self.memory_list_container, fg_color="#0e1726", corner_radius=6)
            row.pack(fill="x", padx=8, pady=3)
            ctk.CTkLabel(
                row,
                text=f"• {it.get('key')}: ",
                font=("Segoe UI", 11, "bold"),
                text_color="#00e5ff"
            ).pack(side="left", padx=(10, 2), pady=5)
            ctk.CTkLabel(
                row,
                text=str(it.get("value", "")),
                font=("Segoe UI", 11),
                text_color="#ecf0f1"
            ).pack(side="left", pady=5)
            ctk.CTkButton(
                row,
                text="✕",
                width=24,
                height=22,
                fg_color="#e84118",
                hover_color="#c23616",
                font=("Segoe UI", 10, "bold"),
                command=lambda mid=it["id"]: self._delete_memory_from_config_ui(mid)
            ).pack(side="right", padx=6, pady=4)

    def on_ai_provider_changed(self, provider):
        """Highlights the active provider section."""
        if provider == "DeepSeek":
            self.frame_deepseek.configure(border_color="#00d2d3", border_width=2)
            self.frame_gemini.configure(border_color="#1f2d40", border_width=1)
        else:
            self.frame_gemini.configure(border_color="#00e5ff", border_width=2)
            self.frame_deepseek.configure(border_color="#1f2d40", border_width=1)

    def load_config_values_into_fields(self):
        """Fills all personalization, memory, appearance, and API widgets with current config values."""
        provider = self.config.get("ai_provider", "DeepSeek")
        if provider in self.opt_ai_provider._values:
            self.opt_ai_provider.set(provider)
        self.on_ai_provider_changed(provider)

        # Behavior & Persona
        utitle = self.config.get("user_title", "Señor")
        if utitle in self.opt_user_title._values:
            self.opt_user_title.set(utitle)

        pstyle = self.config.get("personality_style", "Clásico Stark (Sofisticado y leal)")
        if pstyle in self.opt_personality._values:
            self.opt_personality.set(pstyle)

        rlen = self.config.get("response_length", "Equilibrada")
        if rlen in self.opt_resp_length._values:
            self.opt_resp_length.set(rlen)

        self.txt_system_prompt.delete("1.0", "end")
        self.txt_system_prompt.insert("1.0", self.config.get("system_prompt", ""))

        # About Me & Memories
        self.ent_user_name.delete(0, "end")
        self.ent_user_name.insert(0, self.config.get("user_name", ""))

        self.txt_about_me.delete("1.0", "end")
        self.txt_about_me.insert("1.0", self.config.get("about_me", ""))
        self.refresh_memory_cards_in_config()

        # Font, Voice & Switches
        fsize = int(self.config.get("font_size", 13) or 13)
        font_map = {11: "Pequeña (11)", 13: "Normal (13)", 15: "Grande (15)", 17: "Extra Grande (17)"}
        self.opt_font_size.set(font_map.get(fsize, "Normal (13)"))

        rate_val = self.config.get("tts_speed", "+0%")
        rate_map = {
            "-10%": "Pausada (-10%)",
            "+0%": "Normal (+0%)",
            "+15%": "Rápida (+15%)",
            "+25%": "Muy rápida (+25%)",
        }
        self.opt_tts_speed.set(rate_map.get(rate_val, "Normal (+0%)"))

        if self.config.get("wake_word_required", True):
            self.sw_wake_word.select()
        else:
            self.sw_wake_word.deselect()

        if self.config.get("desktop_notifications", True):
            self.sw_notifications.select()
        else:
            self.sw_notifications.deselect()

        cad_prog = self.config.get("cad_default_program", "FreeCAD")
        if cad_prog in self.opt_cad_program._values:
            self.opt_cad_program.set(cad_prog)
        else:
            self.opt_cad_program.set("FreeCAD")

        self.ent_cad_path.delete(0, "end")
        self.ent_cad_path.insert(0, self.config.get("cad_program_path", ""))

        # Payment Vault (Stark Pay)
        self._refresh_payment_fields_from_vault()

        # DeepSeek & Gemini Keys
        self.ent_deepseek_key.delete(0, "end")
        self.ent_deepseek_key.insert(0, self.config.get("deepseek_api_key", ""))
        ds_model = self.config.get("deepseek_model", "deepseek-v4-pro")
        if ds_model in self.opt_deepseek_model._values:
            self.opt_deepseek_model.set(ds_model)

        self.ent_api_key.delete(0, "end")
        self.ent_api_key.insert(0, self.config.get("gemini_api_key", ""))
        gem_model = self.config.get("gemini_model", "gemini-3.5-flash")
        if gem_model in self.opt_model._values:
            self.opt_model.set(gem_model)

    def save_config_from_fields(self):
        """Saves all personalization, profile, appearance, and API settings and hot-reloads J.A.R.V.I.S."""
        import re
        self.config["ai_provider"] = self.opt_ai_provider.get()
        self.config["deepseek_api_key"] = self.ent_deepseek_key.get().strip()
        self.config["deepseek_model"] = self.opt_deepseek_model.get()
        self.config["gemini_api_key"] = self.ent_api_key.get().strip()
        self.config["gemini_model"] = self.opt_model.get()

        self.config["user_title"] = self.opt_user_title.get()
        self.config["personality_style"] = self.opt_personality.get()
        self.config["response_length"] = self.opt_resp_length.get()
        sys_txt = self.txt_system_prompt.get("1.0", "end").strip()
        if sys_txt:
            self.config["system_prompt"] = sys_txt

        self.config["user_name"] = self.ent_user_name.get().strip()
        self.config["about_me"] = self.txt_about_me.get("1.0", "end").strip()

        m_font = re.search(r"(\d+)", self.opt_font_size.get())
        fsize = int(m_font.group(1)) if m_font else 13
        self.config["font_size"] = fsize
        self.apply_font_size(fsize)

        rate_sel = self.opt_tts_speed.get()
        m_rate = re.search(r"([+-]\d+%)", rate_sel)
        self.config["tts_speed"] = m_rate.group(1) if m_rate else "+0%"

        self.config["wake_word_required"] = bool(self.sw_wake_word.get())
        self.config["desktop_notifications"] = bool(self.sw_notifications.get())
        self.config["cad_default_program"] = self.opt_cad_program.get()
        self.config["cad_program_path"] = self.ent_cad_path.get().strip()

        # Si el usuario también llenó datos de tarjeta antes de pulsar el botón general de guardar, persistirlos en la bóveda
        if hasattr(self, "ent_pay_number") and self.ent_pay_number.get().strip():
            try:
                self.payment_vault.save_card(
                    cardholder_name=self.ent_pay_holder.get().strip(),
                    card_number=self.ent_pay_number.get().strip(),
                    expiry_mm_yy=self.ent_pay_expiry.get().strip(),
                    cvv=self.ent_pay_cvv.get().strip(),
                    delivery_address=self.ent_pay_address.get().strip(),
                    contact_phone=self.ent_pay_phone.get().strip(),
                )
                self._refresh_payment_fields_from_vault()
            except ValueError as ve:
                messagebox.showerror("Datos de Tarjeta Inválidos", str(ve))
                return

        if save_config(self.config):
            self.show_toast("Personalización y configuración guardadas")
            messagebox.showinfo("Configuración Guardada", "Toda tu personalización, perfil y configuración han sido guardados con éxito.")
            self.init_ai_client()
            self.update_system_status()
        else:
            messagebox.showerror("Error de Guardado", "No se pudo guardar la configuración en el archivo local.")

    def _refresh_payment_fields_from_vault(self):
        if not hasattr(self, "lbl_payment_vault_status"):
            return
        card = self.payment_vault.load_card()
        summary = self.payment_vault.get_masked_summary()
        if summary.get("has_card"):
            self.lbl_payment_vault_status.configure(
                text=f"🟢 Método activo: {summary['brand']} {summary['masked_number']}  |  Titular: {summary['cardholder_name']}  |  Vence: {summary['expiry_mm_yy']}",
                text_color="#2ed573",
            )
            self.ent_pay_holder.delete(0, "end")
            self.ent_pay_holder.insert(0, card.get("cardholder_name", ""))
            self.ent_pay_number.delete(0, "end")
            self.ent_pay_number.insert(0, card.get("card_number", ""))
            self.ent_pay_expiry.delete(0, "end")
            self.ent_pay_expiry.insert(0, card.get("expiry_mm_yy", ""))
            self.ent_pay_cvv.delete(0, "end")
            self.ent_pay_cvv.insert(0, card.get("cvv", ""))
            self.ent_pay_address.delete(0, "end")
            self.ent_pay_address.insert(0, card.get("delivery_address", ""))
            self.ent_pay_phone.delete(0, "end")
            self.ent_pay_phone.insert(0, card.get("contact_phone", ""))
        else:
            self.lbl_payment_vault_status.configure(
                text="⚪ Sin tarjeta guardada actualmente.",
                text_color="#a5b1c2",
            )
            for ent in (
                self.ent_pay_holder,
                self.ent_pay_number,
                self.ent_pay_expiry,
                self.ent_pay_cvv,
                self.ent_pay_address,
                self.ent_pay_phone,
            ):
                ent.delete(0, "end")

    def _toggle_payment_fields_visibility(self):
        self._pay_fields_visible = not getattr(self, "_pay_fields_visible", False)
        mask_char = "" if self._pay_fields_visible else "•"
        self.ent_pay_number.configure(show=mask_char)
        self.ent_pay_cvv.configure(show=mask_char)
        self.btn_toggle_pay_vis.configure(
            text="🙈 Ocultar datos" if self._pay_fields_visible else "👁 Mostrar datos"
        )

    def _save_payment_method_from_ui(self):
        try:
            summary = self.payment_vault.save_card(
                cardholder_name=self.ent_pay_holder.get().strip(),
                card_number=self.ent_pay_number.get().strip(),
                expiry_mm_yy=self.ent_pay_expiry.get().strip(),
                cvv=self.ent_pay_cvv.get().strip(),
                delivery_address=self.ent_pay_address.get().strip(),
                contact_phone=self.ent_pay_phone.get().strip(),
            )
            self._pay_fields_visible = False
            self.ent_pay_number.configure(show="•")
            self.ent_pay_cvv.configure(show="•")
            self.btn_toggle_pay_vis.configure(text="👁 Mostrar datos")
            self._refresh_payment_fields_from_vault()
            self._refresh_ai_prompt_in_place()
            self.show_toast(f"💳 {summary['brand']} •••• {summary['last4']} guardada")
            messagebox.showinfo(
                "Método de Pago Guardado",
                f"Tarjeta {summary['brand']} terminada en •••• {summary['last4']} guardada y encriptada localmente con éxito.",
            )
        except ValueError as ve:
            messagebox.showerror("Datos de Tarjeta Inválidos", str(ve))
        except Exception as ex:
            messagebox.showerror("Error al Guardar Tarjeta", f"No se pudo guardar en la bóveda encriptada: {ex}")

    def _clear_payment_method_from_ui(self):
        if not self.payment_vault.has_saved_card():
            self.show_toast("No hay tarjeta guardada para eliminar")
            return
        if not messagebox.askyesno("Eliminar Método de Pago", "¿Deseas borrar los datos de tu tarjeta guardada?"):
            return
        self.payment_vault.clear_card()
        self._refresh_payment_fields_from_vault()
        self._refresh_ai_prompt_in_place()
        self.show_toast("Tarjeta eliminada de la bóveda")

if __name__ == "__main__":
    app = JarvisApp()
    app.mainloop()
