"""
Módulo de Memoria Permanente del Usuario y Motor de Programaciones (Temporizadores, Alarmas, Recordatorios y Rutinas IA) para J.A.R.V.I.S.
Persiste automáticamente los datos en memory.json y schedules.json.
"""

import os
import json
import time
import uuid
import logging
import threading
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("memory_scheduler")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MEMORY_FILE = os.path.join(BASE_DIR, "memory.json")
SCHEDULES_FILE = os.path.join(BASE_DIR, "schedules.json")
CHAT_HISTORY_FILE = os.path.join(BASE_DIR, "chat_history.json")
PROTOCOLS_FILE = os.path.join(BASE_DIR, "protocols.json")


class UserMemoryStore:
    """Almacén persistente de preferencias, gustos, datos personales y notas a largo plazo del usuario."""

    def __init__(self, filepath: str = MEMORY_FILE):
        self.filepath = filepath
        self._lock = threading.Lock()
        self.items: List[Dict[str, Any]] = []
        self.load()

    def load(self):
        with self._lock:
            if not os.path.exists(self.filepath):
                self.items = []
                return
            try:
                with open(self.filepath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self.items = data.get("items", []) if isinstance(data, dict) else []
            except Exception as ex:
                logger.error(f"Error loading memory.json: {ex}")
                self.items = []

    def save(self):
        with self._lock:
            self._save_unlocked()

    def _save_unlocked(self):
        try:
            with open(self.filepath, "w", encoding="utf-8") as f:
                json.dump({"items": self.items}, f, indent=4, ensure_ascii=False)
        except Exception as ex:
            logger.error(f"Error saving memory.json: {ex}")

    def upsert(self, key: str, value: str, category: str = "preferencia") -> Dict[str, Any]:
        """Guarda o actualiza un recuerdo permanente por clave (insensible a mayúsculas)."""
        k_clean = str(key or "").strip()
        v_clean = str(value or "").strip()
        cat_clean = str(category or "preferencia").strip().lower()
        if not k_clean or not v_clean:
            raise ValueError("Tanto la clave como el valor del recuerdo son obligatorios.")

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        with self._lock:
            for item in self.items:
                if str(item.get("key", "")).strip().lower() == k_clean.lower():
                    item["key"] = k_clean
                    item["value"] = v_clean
                    item["category"] = cat_clean
                    item["updated_at"] = now_str
                    self._save_unlocked()
                    return dict(item)

            new_item = {
                "id": f"mem_{uuid.uuid4().hex[:8]}",
                "key": k_clean,
                "value": v_clean,
                "category": cat_clean,
                "updated_at": now_str,
            }
            self.items.append(new_item)
            self._save_unlocked()
            return dict(new_item)

    def delete(self, key_or_id: str) -> bool:
        target = str(key_or_id or "").strip().lower()
        if not target:
            return False
        with self._lock:
            before = len(self.items)
            self.items = [
                it for it in self.items
                if str(it.get("id", "")).lower() != target
                and str(it.get("key", "")).strip().lower() != target
                and target not in str(it.get("key", "")).strip().lower()
            ]
            removed = len(self.items) < before
            if removed:
                self._save_unlocked()
            return removed

    def list_all(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(it) for it in self.items]

    def format_for_prompt(self) -> str:
        items = self.list_all()
        if not items:
            return ""
        lines = [
            f"- {it.get('key')}: {it.get('value')} ({it.get('category', 'info')})"
            for it in items
        ]
        return "\n".join(lines)


class ScheduleManager:
    """
    Motor en segundo plano para Temporizadores, Recordatorios, Alarmas y Rutinas Autónomas de J.A.R.V.I.S.
    Soporta:
      - Temporizadores relativos (delay_minutes > 0, ej. en 15 minutos)
      - Horas específicas (time_hhmm = '08:00' / '20:30')
      - Repetición: 'once' (una vez), 'daily' (todos los días), 'weekdays' (lun-vie), 'weekends' (sáb-dom)
      - Acción opcional de IA (ai_action_prompt): orden que J.A.R.V.I.S. ejecutará automáticamente al activarse
    """

    def __init__(self, filepath: str = SCHEDULES_FILE, on_trigger_callback: Optional[Callable[[Dict[str, Any]], None]] = None):
        self.filepath = filepath
        self.on_trigger_callback = on_trigger_callback
        self._lock = threading.Lock()
        self.schedules: List[Dict[str, Any]] = []
        self._running = False
        self._worker_thread: Optional[threading.Thread] = None
        self.load()

    def load(self):
        with self._lock:
            if not os.path.exists(self.filepath):
                self.schedules = []
                return
            try:
                with open(self.filepath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self.schedules = data.get("schedules", []) if isinstance(data, dict) else []
            except Exception as ex:
                logger.error(f"Error loading schedules.json: {ex}")
                self.schedules = []

    def _save_unlocked(self):
        try:
            with open(self.filepath, "w", encoding="utf-8") as f:
                json.dump({"schedules": self.schedules}, f, indent=4, ensure_ascii=False)
        except Exception as ex:
            logger.error(f"Error saving schedules.json: {ex}")

    def start(self):
        if self._running:
            return
        self._running = True
        self._worker_thread = threading.Thread(target=self._loop, daemon=True)
        self._worker_thread.start()

    def stop(self):
        self._running = False

    @staticmethod
    def _normalize_hhmm(time_str: str) -> str:
        """Convierte cadenas como '8:00', '08:00 am', '2:30 pm', '20:15' a formato 24h 'HH:MM'."""
        raw = str(time_str or "").strip().lower()
        if not raw:
            return ""
        is_pm = "pm" in raw or "p.m" in raw
        is_am = "am" in raw or "a.m" in raw
        cleaned = (
            raw.replace("a.m.", "").replace("p.m.", "")
            .replace("a.m", "").replace("p.m", "")
            .replace("am", "").replace("pm", "").strip()
        )
        parts = cleaned.split(":")
        try:
            hh = int(parts[0].strip())
            mm = int(parts[1].strip()) if len(parts) > 1 else 0
            if is_pm and hh < 12:
                hh += 12
            elif is_am and hh == 12:
                hh = 0
            hh = max(0, min(23, hh))
            mm = max(0, min(59, mm))
            return f"{hh:02d}:{mm:02d}"
        except Exception:
            return ""

    @staticmethod
    def _compute_next_epoch_for_hhmm(hhmm: str, now_dt: Optional[datetime] = None) -> float:
        now = now_dt or datetime.now()
        hh, mm = [int(x) for x in hhmm.split(":")]
        candidate = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate.timestamp()

    def add_schedule(
        self,
        title: str,
        schedule_type: str = "reminder",
        delay_minutes: float = 0.0,
        time_hhmm: str = "",
        repeat: str = "once",
        ai_action_prompt: str = ""
    ) -> Dict[str, Any]:
        """Crea y persiste un temporizador, recordatorio, alarma o rutina autónoma."""
        clean_title = str(title or "").strip() or "Aviso programado"
        stype = str(schedule_type or "reminder").strip().lower()
        if stype not in ("timer", "reminder", "alarm", "routine"):
            stype = "routine" if ai_action_prompt else ("timer" if delay_minutes > 0 else "reminder")

        rep = str(repeat or "once").strip().lower()
        if rep in ("diario", "daily", "todos los dias", "todos los días", "todas las mañanas", "cada dia", "cada día"):
            rep = "daily"
        elif rep in ("weekdays", "entre semana", "lunes a viernes"):
            rep = "weekdays"
        elif rep in ("weekends", "fin de semana", "fines de semana"):
            rep = "weekends"
        else:
            rep = "once"

        norm_hhmm = self._normalize_hhmm(time_hhmm)
        delay_val = float(delay_minutes or 0.0)
        ai_cmd = str(ai_action_prompt or "").strip()
        if ai_cmd and stype not in ("routine",):
            stype = "routine"

        now_ts = time.time()
        target_epoch: Optional[float] = None

        if delay_val > 0 and rep == "once":
            target_epoch = now_ts + (delay_val * 60.0)
            if not norm_hhmm:
                norm_hhmm = datetime.fromtimestamp(target_epoch).strftime("%H:%M")
        elif norm_hhmm:
            if rep == "once":
                target_epoch = self._compute_next_epoch_for_hhmm(norm_hhmm)
        else:
            # Fallback por defecto: 5 minutos si no se indicó ni delay ni hora
            delay_val = 5.0
            target_epoch = now_ts + 300.0
            norm_hhmm = datetime.fromtimestamp(target_epoch).strftime("%H:%M")

        item = {
            "id": f"sch_{uuid.uuid4().hex[:8]}",
            "title": clean_title,
            "type": stype,
            "delay_minutes": delay_val,
            "time_hhmm": norm_hhmm,
            "repeat": rep,
            "target_epoch": target_epoch,
            "ai_action_prompt": ai_cmd,
            "enabled": True,
            "status": "active",
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "last_triggered_date": "",
            "last_triggered_at": "",
        }

        with self._lock:
            self.schedules.append(item)
            self._save_unlocked()
        return dict(item)

    def toggle_schedule(self, schedule_id: str, enabled: Optional[bool] = None) -> bool:
        with self._lock:
            for s in self.schedules:
                if s.get("id") == schedule_id:
                    new_state = (not s.get("enabled", True)) if enabled is None else bool(enabled)
                    s["enabled"] = new_state
                    if new_state:
                        s["status"] = "active"
                        if s.get("repeat") == "once":
                            if float(s.get("delay_minutes") or 0) > 0 and (not s.get("target_epoch") or s["target_epoch"] <= time.time()):
                                s["target_epoch"] = time.time() + float(s["delay_minutes"]) * 60.0
                            elif s.get("time_hhmm") and (not s.get("target_epoch") or s["target_epoch"] <= time.time()):
                                s["target_epoch"] = self._compute_next_epoch_for_hhmm(s["time_hhmm"])
                    else:
                        s["status"] = "paused"
                    self._save_unlocked()
                    return True
        return False

    def delete_schedule(self, id_or_title: str) -> bool:
        target = str(id_or_title or "").strip().lower()
        if not target:
            return False
        with self._lock:
            before = len(self.schedules)
            self.schedules = [
                s for s in self.schedules
                if str(s.get("id", "")).lower() != target
                and str(s.get("title", "")).strip().lower() != target
                and target not in str(s.get("title", "")).strip().lower()
            ]
            removed = len(self.schedules) < before
            if removed:
                self._save_unlocked()
            return removed

    def list_all(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(s) for s in self.schedules]

    @classmethod
    def format_remaining(cls, item: Dict[str, Any]) -> str:
        if not item.get("enabled", True):
            if item.get("status") == "completed":
                return "✔ Completado"
            return "⏸ En pausa"

        rep = item.get("repeat", "once")
        hhmm = item.get("time_hhmm", "")
        now = datetime.now()
        now_ts = now.timestamp()

        if rep == "once" and item.get("target_epoch"):
            rem = max(0, int(round(float(item["target_epoch"]) - now_ts)))
            h, rem2 = divmod(rem, 3600)
            m, s = divmod(rem2, 60)
            if h > 0:
                return f"Faltan {h}h {m:02d}m {s:02d}s ({hhmm})"
            if m > 0:
                return f"Faltan {m}m {s:02d}s"
            return f"Faltan {s}s"

        rep_labels = {
            "daily": "Todos los días",
            "weekdays": "Lun–Vie",
            "weekends": "Sáb–Dom",
            "once": "Una vez",
        }
        rep_txt = rep_labels.get(rep, rep)
        if hhmm:
            try:
                nxt_ts = cls._compute_next_epoch_for_hhmm(hhmm, now)
                # Si hoy ya se disparó y la hora coincide con el minuto actual, sumar al día siguiente
                rem = max(0, int(round(nxt_ts - now_ts)))
                h, rem2 = divmod(rem, 3600)
                m, _ = divmod(rem2, 60)
                return f"{rep_txt} • {hhmm} (próx. en {h}h {m:02d}m)"
            except Exception:
                return f"{rep_txt} • {hhmm}"
        return rep_txt

    def _loop(self):
        while self._running:
            triggered_now: List[Dict[str, Any]] = []
            now_dt = datetime.now()
            now_ts = now_dt.timestamp()
            today_str = now_dt.strftime("%Y-%m-%d")
            cur_hhmm = now_dt.strftime("%H:%M")
            weekday = now_dt.weekday()  # 0=Mon .. 6=Sun

            with self._lock:
                dirty = False
                for s in self.schedules:
                    if not s.get("enabled", True):
                        continue
                    rep = s.get("repeat", "once")
                    if rep == "once":
                        t_ep = s.get("target_epoch")
                        if t_ep is not None and now_ts >= float(t_ep):
                            s["enabled"] = False
                            s["status"] = "completed"
                            s["last_triggered_date"] = today_str
                            s["last_triggered_at"] = now_dt.strftime("%Y-%m-%d %H:%M:%S")
                            dirty = True
                            triggered_now.append(dict(s))
                    else:
                        if s.get("time_hhmm") != cur_hhmm:
                            continue
                        if s.get("last_triggered_date") == today_str:
                            continue
                        if rep == "weekdays" and weekday >= 5:
                            continue
                        if rep == "weekends" and weekday < 5:
                            continue
                        s["last_triggered_date"] = today_str
                        s["last_triggered_at"] = now_dt.strftime("%Y-%m-%d %H:%M:%S")
                        dirty = True
                        triggered_now.append(dict(s))

                if dirty:
                    self._save_unlocked()

            for item in triggered_now:
                if self.on_trigger_callback:
                    try:
                        self.on_trigger_callback(item)
                    except Exception as ex:
                        logger.error(f"Error executing triggered schedule '{item.get('title')}': {ex}")

            time.sleep(1.0)


class ConversationHistoryStore:
    """
    Historial persistente de la conversación entre el usuario y J.A.R.V.I.S. (chat_history.json).
    Permite recordar el contexto completo entre reinicios del programa, cambios de configuración
    y ejecuciones autónomas en segundo plano, además de conservar un resumen compacto de temas previos.
    """

    def __init__(self, filepath: str = CHAT_HISTORY_FILE, max_turns: int = 120):
        self.filepath = filepath
        self.max_turns = max(20, int(max_turns))
        self._lock = threading.Lock()
        self.turns: List[Dict[str, Any]] = []
        self.rolling_summary: str = ""
        self.load()

    def load(self):
        with self._lock:
            if not os.path.exists(self.filepath):
                self.turns = []
                self.rolling_summary = ""
                return
            try:
                with open(self.filepath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    raw_turns = data.get("turns", [])
                    self.turns = [
                        t for t in raw_turns
                        if isinstance(t, dict) and t.get("role") in ("user", "assistant") and str(t.get("content", "")).strip()
                    ]
                    self.rolling_summary = str(data.get("rolling_summary", "") or "")
                else:
                    self.turns = []
                    self.rolling_summary = ""
            except Exception as ex:
                logger.error(f"Error loading chat_history.json: {ex}")
                self.turns = []
                self.rolling_summary = ""

    def _save_unlocked(self):
        try:
            with open(self.filepath, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "rolling_summary": self.rolling_summary,
                        "turns": self.turns,
                    },
                    f,
                    indent=2,
                    ensure_ascii=False,
                )
        except Exception as ex:
            logger.error(f"Error saving chat_history.json: {ex}")

    def _compact_overflow_unlocked(self):
        if len(self.turns) <= self.max_turns:
            return
        overflow_count = len(self.turns) - self.max_turns
        dropped = self.turns[:overflow_count]
        self.turns = self.turns[overflow_count:]

        # Condense dropped turns into rolling_summary bullets (bounded to ~2200 chars)
        new_bullets = []
        for t in dropped:
            role_lbl = "Usuario" if t.get("role") == "user" else "Jarvis"
            txt = " ".join(str(t.get("content", "")).split())
            if len(txt) > 140:
                txt = txt[:137] + "..."
            if txt:
                new_bullets.append(f"- {role_lbl}: {txt}")

        combined = (self.rolling_summary + "\n" + "\n".join(new_bullets)).strip()
        if len(combined) > 2200:
            lines = combined.splitlines()
            while len("\n".join(lines)) > 2200 and len(lines) > 1:
                lines.pop(0)
            combined = "\n".join(lines)
        self.rolling_summary = combined

    def append_turn(self, role: str, content: str, image_path: Optional[str] = None):
        clean_role = "user" if str(role).lower() == "user" else "assistant"
        clean_text = str(content or "").strip()
        if not clean_text and not image_path:
            return
        entry: Dict[str, Any] = {
            "role": clean_role,
            "content": clean_text or "[Imagen adjunta]",
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        if image_path:
            entry["image_name"] = os.path.basename(image_path)

        with self._lock:
            self.turns.append(entry)
            self._compact_overflow_unlocked()
            self._save_unlocked()

    def get_context_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "rolling_summary": self.rolling_summary,
                "turns": [dict(t) for t in self.turns],
            }

    def list_turns(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        with self._lock:
            if limit and limit > 0:
                return [dict(t) for t in self.turns[-limit:]]
            return [dict(t) for t in self.turns]

    def clear(self):
        with self._lock:
            self.turns = []
            self.rolling_summary = ""
            self._save_unlocked()


class ProtocolManager:
    """
    Gestor persistente de Protocolos Stark basados en instrucciones naturales.
    El usuario simplemente escribe en lenguaje natural qué debe hacer J.A.R.V.I.S.
    y el núcleo de IA decide y ejecuta automáticamente todas las herramientas necesarias
    (apps/scripts, hardware del traje/Dum-E/impresora 3D, domótica, computer use y voz).
    """

    DEFAULT_SEED_PROTOCOLS = [
        {
            "id": "proto_navidad",
            "name": "Protocolo de Navidad",
            "instructions": (
                "Ejecuta el script Arbol de navidad, pon el reactor arc en modo pulso al 90%, "
                "haz que Dum-E salude y dime que el Protocolo de Navidad está activado."
            ),
        },
        {
            "id": "proto_taller",
            "name": "Modo Taller Stark",
            "instructions": (
                "Abre la aplicación Image to model (CAD), enciende el reactor arc estable al 80%, "
                "abre la pinza de Dum-E para asistencia y confírmame que el taller está listo."
            ),
        },
    ]

    def __init__(self, filepath: str = PROTOCOLS_FILE):
        self.filepath = filepath
        self._lock = threading.RLock()
        self.protocols: List[Dict[str, Any]] = []
        self.load()

    @staticmethod
    def _norm(s: str) -> str:
        import unicodedata, re
        s_nfd = unicodedata.normalize("NFD", str(s or "").lower())
        no_acc = "".join(ch for ch in s_nfd if unicodedata.category(ch) != "Mn")
        cleaned = re.sub(r"[^a-z0-9]+", " ", no_acc).strip()
        cleaned = re.sub(r"^(activa |activar |ejecuta |ejecutar |inicia |iniciar )?(el |la )?(protocolo |modo )?(de |del )?", "", cleaned).strip()
        return cleaned or no_acc.strip()

    @classmethod
    def _migrate_entry(cls, p: Dict[str, Any]) -> Dict[str, Any]:
        """Convierte automáticamente protocolos antiguos por pasos a un único texto natural 'instructions'."""
        instr = str(p.get("instructions") or "").strip()
        if not instr:
            parts = []
            for st in p.get("steps", []):
                stype = st.get("step_type", "")
                tgt = st.get("target", "")
                act = st.get("action", "")
                val = st.get("value")
                prm = st.get("prompt", "")
                if stype == "app" and tgt:
                    parts.append(f"abre o ejecuta '{tgt}'")
                elif stype == "hardware":
                    v_s = f" al valor {val}" if val is not None else ""
                    parts.append(f"en hardware '{tgt}' ejecuta '{act}'{v_s}")
                elif stype == "smart_home":
                    parts.append(f"en domótica ejecuta '{act}' sobre '{tgt}'")
                elif stype == "ai_command":
                    parts.append(prm or tgt)
            vp = str(p.get("voice_phrase") or "").strip()
            if vp:
                parts.append(f"responde diciendo: \"{vp}\"")
            instr = ", ".join(parts) if parts else str(p.get("description") or "").strip()

        return {
            "id": p.get("id") or f"proto_{uuid.uuid4().hex[:8]}",
            "name": str(p.get("name") or "Protocolo").strip(),
            "instructions": instr,
            "updated_at": p.get("updated_at") or datetime.now().strftime("%Y-%m-%d %H:%M"),
        }

    def load(self):
        with self._lock:
            if not os.path.exists(self.filepath):
                self.protocols = json.loads(json.dumps(self.DEFAULT_SEED_PROTOCOLS))
                self._save_unlocked()
                return
            try:
                with open(self.filepath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                raw_list = data.get("protocols", []) if isinstance(data, dict) else []
                migrated = [self._migrate_entry(p) for p in raw_list if isinstance(p, dict)]
                self.protocols = migrated
                self._save_unlocked()
            except Exception as ex:
                logger.error(f"Error loading protocols.json: {ex}")
                self.protocols = json.loads(json.dumps(self.DEFAULT_SEED_PROTOCOLS))

    def _save_unlocked(self):
        try:
            with open(self.filepath, "w", encoding="utf-8") as f:
                json.dump({"protocols": self.protocols}, f, indent=4, ensure_ascii=False)
        except Exception as ex:
            logger.error(f"Error saving protocols.json: {ex}")

    def list_all(self) -> List[Dict[str, Any]]:
        with self._lock:
            return json.loads(json.dumps(self.protocols))

    def find_protocol(self, query_or_id: str) -> Optional[Dict[str, Any]]:
        raw = str(query_or_id or "").strip()
        if not raw:
            return None
        q_low = raw.lower()
        q_norm = self._norm(raw)
        with self._lock:
            for p in self.protocols:
                if str(p.get("id", "")).lower() == q_low or str(p.get("name", "")).lower() == q_low:
                    return json.loads(json.dumps(p))
            for p in self.protocols:
                p_norm = self._norm(p.get("name", ""))
                if q_norm and (q_norm == p_norm or q_norm in p_norm or p_norm in q_norm):
                    return json.loads(json.dumps(p))
        return None

    def upsert_protocol(
        self,
        name: str,
        instructions: str = "",
        protocol_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_name = str(name or "").strip()
        clean_instr = str(instructions or "").strip()
        if not clean_name:
            raise ValueError("El nombre del protocolo no puede estar vacío.")
        if not clean_instr:
            raise ValueError("Las instrucciones del protocolo no pueden estar vacías.")

        with self._lock:
            target_idx = -1
            for i, p in enumerate(self.protocols):
                if (protocol_id and p.get("id") == protocol_id) or p.get("name", "").strip().lower() == clean_name.lower():
                    target_idx = i
                    break

            entry = {
                "id": protocol_id or (self.protocols[target_idx]["id"] if target_idx >= 0 else f"proto_{uuid.uuid4().hex[:8]}"),
                "name": clean_name,
                "instructions": clean_instr,
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            }
            if target_idx >= 0:
                self.protocols[target_idx] = entry
            else:
                self.protocols.append(entry)
            self._save_unlocked()
            return json.loads(json.dumps(entry))

    def delete_protocol(self, query_or_id: str) -> bool:
        found = self.find_protocol(query_or_id)
        if not found:
            return False
        fid = found["id"]
        with self._lock:
            before = len(self.protocols)
            self.protocols = [p for p in self.protocols if p.get("id") != fid]
            if len(self.protocols) < before:
                self._save_unlocked()
                return True
        return False

    def format_for_prompt(self) -> str:
        items = self.list_all()
        if not items:
            return "(Sin protocolos personalizados registrados aún.)"
        lines = [
            f"- '{p['name']}': \"{p.get('instructions', '')}\""
            for p in items
        ]
        return "\n".join(lines)
