"""
Módulo Interno de Control de Hardware Físico en Tiempo Real — J.A.R.V.I.S. Stark Protocol
==========================================================================================
Orquesta conexiones persistentes de baja latencia (<50 ms, sin usar mouse ni abrir ventanas)
hacia microcontroladores ESP32/Arduino (Wi-Fi UDP, Wi-Fi HTTP, Puerto Serial USB mantenido
abierto para evitar reinicios por DTR), brazo robótico Dum-E, Impresora 3D (Moonraker /
OctoPrint) y Domótica (Home Assistant REST API).

Incluye modo Simulador Local transparente cuando un nodo aún no tiene placa física conectada,
límites mecánicos de seguridad por servo (min_angle..max_angle) para proteger piezas impresas
en 3D, y callbacks en tiempo real hacia la ventana nativa "Diagnóstico del traje".
"""

import os
import json
import time
import socket
import logging
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

try:
    import serial
    import serial.tools.list_ports
    _SERIAL_AVAILABLE = True
except ImportError:
    serial = None
    _SERIAL_AVAILABLE = False

logger = logging.getLogger("armor_controller")

HARDWARE_CONFIG_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "hardware_config.json"
)


DEFAULT_MODULES: Dict[str, Dict[str, Any]] = {
    "helmet": {
        "id": "helmet",
        "name": "Casco Mark",
        "category": "armor",
        "transport": "sim",          # sim | serial | wifi_udp | wifi_http
        "endpoint": "",              # ej. COM3 | 192.168.1.51:4210 | http://192.168.1.51
        "baudrate": 115200,
        "min_angle": 0,
        "max_angle": 105,
        "online": True,
        "battery": 98,
        "state": {
            "mask": "closed",        # open | closed
            "servo_angle": 0,
            "eyes_led": "cyan",      # off | cyan | combat_red | gold
            "hud_active": True,
        },
    },
    "arc_reactor": {
        "id": "arc_reactor",
        "name": "Reactor Arc (Pecho)",
        "category": "armor",
        "transport": "sim",
        "endpoint": "",
        "baudrate": 115200,
        "min_angle": 0,
        "max_angle": 100,
        "online": True,
        "battery": 100,
        "state": {
            "power": "on",           # on | off
            "output_pct": 65,
            "led_mode": "steady",    # off | steady | pulse | overdrive
            "core_temp_c": 36.4,
        },
    },
    "right_arm": {
        "id": "right_arm",
        "name": "Brazo / Guante Derecho",
        "category": "armor",
        "transport": "sim",
        "endpoint": "",
        "baudrate": 115200,
        "min_angle": 0,
        "max_angle": 160,
        "online": True,
        "battery": 95,
        "state": {
            "gauntlet": "closed",    # open | closed | aim
            "servo_angle": 20,
            "repulsor_pct": 0,
            "wrist_laser": "safe",   # safe | armed
        },
    },
    "left_arm": {
        "id": "left_arm",
        "name": "Brazo / Guante Izquierdo",
        "category": "armor",
        "transport": "sim",
        "endpoint": "",
        "baudrate": 115200,
        "min_angle": 0,
        "max_angle": 160,
        "online": True,
        "battery": 94,
        "state": {
            "gauntlet": "closed",
            "servo_angle": 20,
            "repulsor_pct": 0,
            "shield_mode": "retracted",  # retracted | deployed
        },
    },
    "back_flaps": {
        "id": "back_flaps",
        "name": "Flaps / Aerofrenos Dorsales",
        "category": "armor",
        "transport": "sim",
        "endpoint": "",
        "baudrate": 115200,
        "min_angle": 0,
        "max_angle": 90,
        "online": True,
        "battery": 96,
        "state": {
            "flaps": "retracted",    # retracted | auto | deployed
            "servo_angle": 0,
        },
    },
    "boots": {
        "id": "boots",
        "name": "Botas Propulsoras",
        "category": "armor",
        "transport": "sim",
        "endpoint": "",
        "baudrate": 115200,
        "min_angle": 0,
        "max_angle": 100,
        "online": True,
        "battery": 93,
        "state": {
            "thrusters": "standby",  # standby | hover | active | off
            "thrust_pct": 0,
        },
    },
    "dum_e": {
        "id": "dum_e",
        "name": "Dum-E (Brazo Robótico)",
        "category": "robotics",
        "transport": "sim",
        "endpoint": "",
        "baudrate": 115200,
        "min_angle": 0,
        "max_angle": 180,
        "online": True,
        "battery": 100,
        "state": {
            "mode": "idle",          # idle | assist | wave | hold | home
            "base_angle": 90,
            "arm_angle": 45,
            "gripper": "open",       # open | closed
        },
    },
    "printer_3d": {
        "id": "printer_3d",
        "name": "Impresora 3D (Taller)",
        "category": "workshop",
        "transport": "sim",          # sim | moonraker | octoprint
        "endpoint": "",              # ej. http://192.168.1.80:7125
        "api_key": "",
        "min_angle": 0,
        "max_angle": 300,
        "online": True,
        "battery": 100,
        "state": {
            "printer_state": "standby",
            "nozzle_temp": 25.0,
            "bed_temp": 24.0,
            "progress_pct": 0.0,
        },
    },
}


MODULE_ALIASES: Dict[str, str] = {
    "helmet": "helmet",
    "casco": "helmet",
    "mascara": "helmet",
    "visor": "helmet",
    "faceplate": "helmet",
    "arc reactor": "arc_reactor",
    "reactor": "arc_reactor",
    "pecho": "arc_reactor",
    "energia": "arc_reactor",
    "right arm": "right_arm",
    "brazo derecho": "right_arm",
    "guante derecho": "right_arm",
    "mano derecha": "right_arm",
    "repulsor derecho": "right_arm",
    "left arm": "left_arm",
    "brazo izquierdo": "left_arm",
    "guante izquierdo": "left_arm",
    "mano izquierda": "left_arm",
    "repulsor izquierdo": "left_arm",
    "back flaps": "back_flaps",
    "flaps": "back_flaps",
    "aerofrenos": "back_flaps",
    "alerones": "back_flaps",
    "espalda": "back_flaps",
    "boots": "boots",
    "botas": "boots",
    "propulsores": "boots",
    "pies": "boots",
    "dum e": "dum_e",
    "dume": "dum_e",
    "brazo robotico": "dum_e",
    "printer 3d": "printer_3d",
    "3d printer": "printer_3d",
    "impresora": "printer_3d",
    "impresora 3d": "printer_3d",
}


def _norm_key(text: str) -> str:
    s = unicodedata.normalize("NFD", str(text or "").lower().strip())
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return " ".join(s.replace("-", " ").replace("_", " ").split())


class RealtimeHardwareController:
    """
    Orquestador central y persistente para la armadura de Iron Man, Dum-E,
    Impresora 3D y Domótica en tiempo real.
    """

    def __init__(self, app_config_getter: Optional[Callable[[], Dict[str, Any]]] = None):
        self._lock = threading.RLock()
        self._app_config_getter = app_config_getter
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []
        self._serial_pool: Dict[str, Any] = {}
        self._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._udp_sock.setblocking(False)
        self._http_session = requests.Session()
        self._executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="stark_hw")
        self.telemetry_log: List[str] = []

        self.modules: Dict[str, Dict[str, Any]] = self._load_hardware_state()
        self._append_log("Orquestador Stark inicializado. Enlace físico en tiempo real activo.")

    # ------------------------------------------------------------------
    # Persistencia de configuración física y calibración
    # ------------------------------------------------------------------
    def _deep_copy_defaults(self) -> Dict[str, Dict[str, Any]]:
        return json.loads(json.dumps(DEFAULT_MODULES))

    def _load_hardware_state(self) -> Dict[str, Dict[str, Any]]:
        mods = self._deep_copy_defaults()
        if not os.path.exists(HARDWARE_CONFIG_FILE):
            return mods
        try:
            with open(HARDWARE_CONFIG_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            saved_mods = saved.get("modules", {})
            for mid, default_m in mods.items():
                if mid in saved_mods and isinstance(saved_mods[mid], dict):
                    sm = saved_mods[mid]
                    for k in ("transport", "endpoint", "baudrate", "min_angle", "max_angle", "api_key"):
                        if k in sm:
                            default_m[k] = sm[k]
                    if isinstance(sm.get("state"), dict):
                        default_m["state"].update(sm["state"])
        except Exception as ex:
            logger.error(f"Error loading hardware_config.json: {ex}")
        return mods

    def save_hardware_state(self) -> bool:
        with self._lock:
            try:
                serializable = {"modules": {}}
                for mid, m in self.modules.items():
                    serializable["modules"][mid] = {
                        "transport": m.get("transport", "sim"),
                        "endpoint": m.get("endpoint", ""),
                        "baudrate": m.get("baudrate", 115200),
                        "min_angle": m.get("min_angle", 0),
                        "max_angle": m.get("max_angle", 180),
                        "api_key": m.get("api_key", ""),
                        "state": dict(m.get("state", {})),
                    }
                with open(HARDWARE_CONFIG_FILE, "w", encoding="utf-8") as f:
                    json.dump(serializable, f, indent=2, ensure_ascii=False)
                return True
            except Exception as ex:
                logger.error(f"Error saving hardware_config.json: {ex}")
                return False

    # ------------------------------------------------------------------
    # Suscripción de UI en vivo (Diagnóstico del traje)
    # ------------------------------------------------------------------
    def add_listener(self, callback: Callable[[Dict[str, Any]], None]):
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[Dict[str, Any]], None]):
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def _notify_listeners(self, event: Dict[str, Any]):
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(event)
            except Exception:
                pass

    def _append_log(self, msg: str):
        stamp = time.strftime("%H:%M:%S")
        line = f"[{stamp}] {msg}"
        with self._lock:
            self.telemetry_log.append(line)
            if len(self.telemetry_log) > 120:
                self.telemetry_log = self.telemetry_log[-120:]
        self._notify_listeners({"type": "log", "line": line})

    # ------------------------------------------------------------------
    # Utilidades de puertos y configuración por nodo
    # ------------------------------------------------------------------
    @staticmethod
    def list_serial_ports() -> List[str]:
        if not _SERIAL_AVAILABLE or serial is None:
            return []
        try:
            return [p.device for p in serial.tools.list_ports.comports()]
        except Exception:
            return []

    def update_module_config(
        self,
        module_id: str,
        transport: str,
        endpoint: str,
        min_angle: int = 0,
        max_angle: int = 180,
        baudrate: int = 115200,
        api_key: str = "",
    ) -> Tuple[bool, str]:
        with self._lock:
            if module_id not in self.modules:
                return False, f"Módulo desconocido: {module_id}"
            mod = self.modules[module_id]
            old_ep = mod.get("endpoint", "")
            old_tr = mod.get("transport", "sim")
            if old_tr == "serial" and old_ep and (old_ep != endpoint or transport != "serial"):
                self._close_serial(old_ep)

            lo = max(0, min(300, int(min_angle)))
            hi = max(lo, min(300, int(max_angle)))
            mod["transport"] = transport.strip().lower()
            mod["endpoint"] = endpoint.strip()
            mod["min_angle"] = lo
            mod["max_angle"] = hi
            mod["baudrate"] = int(baudrate or 115200)
            if api_key is not None:
                mod["api_key"] = api_key.strip()

        self.save_hardware_state()
        ok, status_msg = self.ping_module(module_id)
        self._append_log(f"Configuración actualizada en {mod['name']}: [{transport}] {endpoint or 'Local'} -> {status_msg}")
        self._notify_listeners({"type": "state_update", "module_id": module_id})
        return ok, status_msg

    def _close_serial(self, port_name: str):
        ser = self._serial_pool.pop(port_name, None)
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

    def _get_or_open_serial(self, port_name: str, baudrate: int = 115200):
        if not _SERIAL_AVAILABLE or serial is None:
            raise RuntimeError("Librería 'pyserial' no instalada (ejecute: pip install pyserial).")
        ser = self._serial_pool.get(port_name)
        if ser is not None and getattr(ser, "is_open", False):
            return ser
        ser = serial.Serial(port=port_name, baudrate=baudrate, timeout=0.15, write_timeout=0.2)
        self._serial_pool[port_name] = ser
        return ser

    def ping_module(self, module_id: str) -> Tuple[bool, str]:
        with self._lock:
            mod = self.modules.get(module_id)
            if not mod:
                return False, "Módulo no encontrado."
            tr = mod.get("transport", "sim")
            ep = mod.get("endpoint", "").strip()
            baud = int(mod.get("baudrate", 115200))

        t0 = time.perf_counter()
        if tr == "sim":
            mod["online"] = True
            return True, "Enlace Simulador Stark activo (0.2 ms)"

        if not ep:
            mod["online"] = False
            return False, "Falta especificar puerto COM o IP del dispositivo."

        try:
            if tr == "serial":
                ser = self._get_or_open_serial(ep, baud)
                ser.write(b'{"cmd":"ping"}\n')
                ms = (time.perf_counter() - t0) * 1000.0
                mod["online"] = True
                return True, f"Serial {ep} conectado ({ms:.1f} ms)"

            if tr == "wifi_udp":
                host, port_s = (ep.split(":", 1) + ["4210"])[:2]
                self._udp_sock.sendto(b'{"cmd":"ping"}', (host.strip(), int(port_s)))
                ms = (time.perf_counter() - t0) * 1000.0
                mod["online"] = True
                return True, f"UDP listo hacia {host}:{port_s} ({ms:.1f} ms)"

            if tr in ("wifi_http", "moonraker", "octoprint"):
                url = ep if ep.startswith("http") else f"http://{ep}"
                headers = {}
                if tr == "octoprint" and mod.get("api_key"):
                    headers["X-Api-Key"] = mod["api_key"]
                probe = "/printer/info" if tr == "moonraker" else ("/api/version" if tr == "octoprint" else "/status")
                resp = self._http_session.get(url.rstrip("/") + probe, headers=headers, timeout=1.5)
                ms = (time.perf_counter() - t0) * 1000.0
                mod["online"] = resp.status_code < 500
                return mod["online"], f"HTTP {resp.status_code} ({ms:.1f} ms)"

            return False, f"Transporte no reconocido: {tr}"
        except Exception as ex:
            mod["online"] = False
            return False, f"Sin respuesta física ({ex})"

    # ------------------------------------------------------------------
    # Despacho físico de baja latencia (<50 ms)
    # ------------------------------------------------------------------
    def _clamp_angle(self, mod: Dict[str, Any], val: float) -> int:
        lo = int(mod.get("min_angle", 0))
        hi = int(mod.get("max_angle", 180))
        return max(lo, min(hi, int(round(float(val)))))

    def _transmit_payload(self, mod: Dict[str, Any], payload: Dict[str, Any]) -> Tuple[bool, float, str]:
        """Envía el comando JSON por el transporte configurado y retorna (ok, latencia_ms, nota)."""
        t0 = time.perf_counter()
        tr = mod.get("transport", "sim")
        ep = mod.get("endpoint", "").strip()
        encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")

        if tr == "sim":
            mod["online"] = True
            ms = (time.perf_counter() - t0) * 1000.0
            return True, ms, "Simulador en vivo"

        if not ep:
            mod["online"] = False
            return False, 0.0, "Endpoint físico vacío"

        try:
            if tr == "serial":
                ser = self._get_or_open_serial(ep, int(mod.get("baudrate", 115200)))
                ser.write(encoded)
                mod["online"] = True
                return True, (time.perf_counter() - t0) * 1000.0, f"Serial {ep}"

            if tr == "wifi_udp":
                host, port_s = (ep.split(":", 1) + ["4210"])[:2]
                self._udp_sock.sendto(encoded.strip(), (host.strip(), int(port_s)))
                mod["online"] = True
                return True, (time.perf_counter() - t0) * 1000.0, f"UDP {host}:{port_s}"

            if tr == "wifi_http":
                url = ep if ep.startswith("http") else f"http://{ep}"
                resp = self._http_session.post(f"{url.rstrip('/')}/command", json=payload, timeout=1.5)
                mod["online"] = resp.status_code < 400
                return mod["online"], (time.perf_counter() - t0) * 1000.0, f"HTTP {resp.status_code}"

            if tr in ("moonraker", "octoprint"):
                return self._transmit_3d_printer_command(mod, payload, t0)

            return False, 0.0, f"Transporte '{tr}' inválido"
        except Exception as ex:
            mod["online"] = False
            return False, (time.perf_counter() - t0) * 1000.0, f"Error físico: {ex}"

    def _transmit_3d_printer_command(
        self, mod: Dict[str, Any], payload: Dict[str, Any], t0: float
    ) -> Tuple[bool, float, str]:
        tr = mod.get("transport")
        ep = mod.get("endpoint", "").strip()
        url = (ep if ep.startswith("http") else f"http://{ep}").rstrip("/")
        cmd = payload.get("action", "status")
        headers = {"X-Api-Key": mod.get("api_key", "")} if mod.get("api_key") else {}

        if tr == "moonraker":
            if cmd == "status":
                r = self._http_session.get(
                    f"{url}/printer/objects/query?print_stats&extruder&heater_bed&display_status",
                    timeout=2.0,
                )
                if r.status_code == 200:
                    st = r.json().get("result", {}).get("status", {})
                    mod["state"]["printer_state"] = st.get("print_stats", {}).get("state", "standby")
                    mod["state"]["nozzle_temp"] = round(float(st.get("extruder", {}).get("temperature", 0.0)), 1)
                    mod["state"]["bed_temp"] = round(float(st.get("heater_bed", {}).get("temperature", 0.0)), 1)
                    mod["state"]["progress_pct"] = round(float(st.get("display_status", {}).get("progress", 0.0)) * 100.0, 1)
                mod["online"] = r.status_code == 200
                return mod["online"], (time.perf_counter() - t0) * 1000.0, "Moonraker API"
            if cmd in ("pause", "resume", "cancel"):
                r = self._http_session.post(f"{url}/printer/print/{cmd}", timeout=2.0)
                mod["online"] = r.status_code < 400
                return mod["online"], (time.perf_counter() - t0) * 1000.0, f"Moonraker {cmd}"
            if cmd == "preheat":
                nozzle = int(payload.get("value") or 200)
                gcode = f"M104 S{nozzle}\nM140 S60"
                r = self._http_session.post(f"{url}/printer/gcode/script", json={"script": gcode}, timeout=2.0)
                mod["online"] = r.status_code < 400
                return mod["online"], (time.perf_counter() - t0) * 1000.0, f"Precalentando {nozzle}°C"

        elif tr == "octoprint":
            if cmd == "status":
                r = self._http_session.get(f"{url}/api/printer", headers=headers, timeout=2.0)
                if r.status_code == 200:
                    data = r.json()
                    mod["state"]["printer_state"] = data.get("state", {}).get("text", "Operational")
                    temps = data.get("temperature", {})
                    mod["state"]["nozzle_temp"] = temps.get("tool0", {}).get("actual", 0.0)
                    mod["state"]["bed_temp"] = temps.get("bed", {}).get("actual", 0.0)
                mod["online"] = r.status_code == 200
                return mod["online"], (time.perf_counter() - t0) * 1000.0, "OctoPrint API"
            if cmd in ("pause", "resume", "cancel"):
                body = {"command": "cancel"} if cmd == "cancel" else {"command": "pause", "action": cmd}
                r = self._http_session.post(f"{url}/api/job", headers=headers, json=body, timeout=2.0)
                mod["online"] = r.status_code < 400
                return mod["online"], (time.perf_counter() - t0) * 1000.0, f"OctoPrint {cmd}"

        return False, (time.perf_counter() - t0) * 1000.0, "Comando de impresora no soportado"

    # ------------------------------------------------------------------
    # Control individual y protocolos sincronizados (Paralelo <50 ms)
    # ------------------------------------------------------------------
    def resolve_target(self, raw_target: str) -> str:
        raw_clean = str(raw_target or "").strip().lower()
        if raw_clean in self.modules:
            return raw_clean
        norm = _norm_key(raw_target)
        if norm in MODULE_ALIASES:
            return MODULE_ALIASES[norm]
        underscored = norm.replace(" ", "_")
        if underscored in self.modules:
            return underscored
        if norm in ("protocol", "protocolo", "suit", "traje", "armadura", "iron man", "ironman", "all", "todo", "todos"):
            return "protocol"
        if norm in ("both arms", "ambos brazos", "brazos", "repulsores", "ambos guantes", "guantes"):
            return "both_arms"
        for k, mid in MODULE_ALIASES.items():
            if k in norm:
                return mid
        return norm

    def execute_command(
        self,
        target: str,
        action: str,
        value: Optional[Any] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Punto de entrada principal para la tool de IA `control_hardware` y el panel HUD.
        Opera extremidades individuales, protocolos completos de armadura, Dum-E o Impresora 3D.
        """
        act_norm = _norm_key(action)
        resolved = self.resolve_target(target)

        # 1. Consulta diagnóstica completa
        if act_norm in ("status", "estado", "diagnostico", "diagnostics", "telemetria"):
            if resolved in self.modules:
                if resolved == "printer_3d" and self.modules["printer_3d"]["transport"] != "sim":
                    self._transmit_payload(self.modules["printer_3d"], {"action": "status"})
                return self.format_single_status(resolved)
            return self.get_diagnostics_summary()

        # 2. Protocolos globales sincronizados en paralelo
        protocol_aliases = {
            "combat_mode": ("combat mode", "modo combate", "combate", "batalla", "alerta roja"),
            "standby_mode": ("standby mode", "modo reposo", "reposo", "normal", "standby"),
            "open_suit": ("open suit", "abrir traje", "abrir armadura", "modo centinela", "entrar al traje", "salir del traje"),
            "seal_suit": ("seal suit", "sellar traje", "cerrar traje", "cerrar armadura", "presurizar", "seal"),
            "repulsor_test": ("repulsor test", "prueba repulsores", "cargar repulsores", "disparar repulsores"),
            "emergency_off": ("emergency off", "emergency", "apagado emergencia", "apagar todo", "corte total"),
        }
        explicit_proto_names = {_norm_key(pid) for pid in protocol_aliases}
        if resolved == "protocol" or act_norm in explicit_proto_names:
            combined = _norm_key(f"{target} {action}")
            for proto_id, triggers in protocol_aliases.items():
                if act_norm == _norm_key(proto_id) or any(t in combined for t in triggers):
                    return self.run_protocol(proto_id)

        # 3. Ambos brazos simultáneos
        if resolved == "both_arms":
            f1 = self._executor.submit(self._apply_module_action, "right_arm", act_norm, value, extra)
            f2 = self._executor.submit(self._apply_module_action, "left_arm", act_norm, value, extra)
            r1 = f1.result()
            r2 = f2.result()
            self.save_hardware_state()
            return f"Ejecución sincronizada en ambos brazos:\n- {r1}\n- {r2}"

        # 4. Módulo específico
        if resolved in self.modules:
            res = self._apply_module_action(resolved, act_norm, value, extra)
            self.save_hardware_state()
            return res

        return (
            f"Módulo o protocolo '{target}' no reconocido. Módulos disponibles: "
            "Casco (helmet), Reactor Arc (arc_reactor), Brazo Derecho (right_arm), "
            "Brazo Izquierdo (left_arm), Flaps Dorsales (back_flaps), Botas (boots), "
            "Dum-E (dum_e), Impresora 3D (printer_3d) o protocolos 'combat_mode', 'standby_mode', 'open_suit', 'seal_suit'."
        )

    def _apply_module_action(
        self,
        module_id: str,
        act_norm: str,
        value: Optional[Any] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> str:
        with self._lock:
            mod = self.modules[module_id]
            st = mod["state"]

            if module_id == "helmet":
                if any(k in act_norm for k in ("open", "abrir", "levanta", "subir")):
                    st["mask"] = "open"
                    st["servo_angle"] = mod["max_angle"]
                elif any(k in act_norm for k in ("close", "cerrar", "bajar", "sellar")):
                    st["mask"] = "closed"
                    st["servo_angle"] = mod["min_angle"]
                elif "angle" in act_norm or "angulo" in act_norm or "servo" in act_norm:
                    ang = self._clamp_angle(mod, value if value is not None else 0)
                    st["servo_angle"] = ang
                    st["mask"] = "open" if ang > (mod["min_angle"] + mod["max_angle"]) // 2 else "closed"
                elif any(k in act_norm for k in ("red", "rojo", "combate")):
                    st["eyes_led"] = "combat_red"
                elif any(k in act_norm for k in ("gold", "dorado", "ambar")):
                    st["eyes_led"] = "gold"
                elif any(k in act_norm for k in ("off", "apagar")):
                    st["eyes_led"] = "off"
                elif any(k in act_norm for k in ("cyan", "azul", "encender", "on", "led")):
                    st["eyes_led"] = str(value or "cyan") if str(value or "") in ("cyan", "combat_red", "gold", "off") else "cyan"
                elif value is not None:
                    ang = self._clamp_angle(mod, value)
                    st["servo_angle"] = ang
                    st["mask"] = "open" if ang > 35 else "closed"

            elif module_id == "arc_reactor":
                if any(k in act_norm for k in ("off", "apagar")):
                    st["power"] = "off"
                    st["output_pct"] = 0
                    st["led_mode"] = "off"
                elif any(k in act_norm for k in ("overdrive", "max", "combate")):
                    st["power"] = "on"
                    st["output_pct"] = 100
                    st["led_mode"] = "overdrive"
                elif any(k in act_norm for k in ("pulse", "pulso")):
                    st["power"] = "on"
                    st["led_mode"] = "pulse"
                    if value is not None:
                        st["output_pct"] = max(0, min(100, int(float(value))))
                else:
                    st["power"] = "on"
                    st["led_mode"] = "steady"
                    st["output_pct"] = max(0, min(100, int(float(value if value is not None else 75))))

            elif module_id in ("right_arm", "left_arm"):
                if any(k in act_norm for k in ("open", "abrir")):
                    st["gauntlet"] = "open"
                    st["servo_angle"] = mod["max_angle"]
                elif any(k in act_norm for k in ("close", "cerrar")):
                    st["gauntlet"] = "closed"
                    st["servo_angle"] = mod["min_angle"]
                elif any(k in act_norm for k in ("repulsor", "carga", "charge", "fire", "dispara")):
                    pct = max(0, min(100, int(float(value if value is not None else 85))))
                    st["repulsor_pct"] = pct
                    st["gauntlet"] = "aim" if pct > 0 else "closed"
                elif "laser" in act_norm and module_id == "right_arm":
                    st["wrist_laser"] = "safe" if "off" in act_norm or "safe" in act_norm else "armed"
                elif ("shield" in act_norm or "escudo" in act_norm) and module_id == "left_arm":
                    st["shield_mode"] = "retracted" if "retract" in act_norm or "cerrar" in act_norm else "deployed"
                elif value is not None:
                    st["servo_angle"] = self._clamp_angle(mod, value)

            elif module_id == "back_flaps":
                if any(k in act_norm for k in ("deploy", "abrir", "desplegar", "frenar")):
                    st["flaps"] = "deployed"
                    st["servo_angle"] = mod["max_angle"]
                elif any(k in act_norm for k in ("retract", "cerrar", "retraer", "guardar")):
                    st["flaps"] = "retracted"
                    st["servo_angle"] = mod["min_angle"]
                elif "auto" in act_norm:
                    st["flaps"] = "auto"
                    st["servo_angle"] = (mod["min_angle"] + mod["max_angle"]) // 3
                elif value is not None:
                    ang = self._clamp_angle(mod, value)
                    st["servo_angle"] = ang
                    st["flaps"] = "deployed" if ang > 15 else "retracted"

            elif module_id == "boots":
                if any(k in act_norm for k in ("off", "apagar", "corte")):
                    st["thrusters"] = "off"
                    st["thrust_pct"] = 0
                elif "hover" in act_norm or "flotar" in act_norm:
                    st["thrusters"] = "hover"
                    st["thrust_pct"] = int(float(value if value is not None else 35))
                elif any(k in act_norm for k in ("thrust", "propuls", "vuelo", "encender", "activar")):
                    pct = max(0, min(100, int(float(value if value is not None else 60))))
                    st["thrusters"] = "active" if pct > 0 else "standby"
                    st["thrust_pct"] = pct
                else:
                    st["thrusters"] = "standby"
                    st["thrust_pct"] = max(0, min(100, int(float(value if value is not None else 0))))

            elif module_id == "dum_e":
                if any(k in act_norm for k in ("wave", "saluda", "saludo")):
                    st["mode"] = "wave"
                    st["base_angle"] = 90
                    st["arm_angle"] = 125
                    st["gripper"] = "open"
                elif any(k in act_norm for k in ("grab", "sujeta", "agarra", "cerrar pinza", "close")):
                    st["gripper"] = "closed"
                    st["mode"] = "hold"
                elif any(k in act_norm for k in ("release", "suelta", "abrir pinza", "open")):
                    st["gripper"] = "open"
                    st["mode"] = "assist"
                elif any(k in act_norm for k in ("home", "reposo", "idle", "descansa")):
                    st["mode"] = "idle"
                    st["base_angle"] = 90
                    st["arm_angle"] = 35
                else:
                    st["mode"] = "assist"
                    if value is not None:
                        st["base_angle"] = self._clamp_angle(mod, value)
                    if isinstance(extra, dict) and "arm_angle" in extra:
                        st["arm_angle"] = self._clamp_angle(mod, extra["arm_angle"])

            elif module_id == "printer_3d":
                p_cmd = "status"
                if "paus" in act_norm:
                    p_cmd = "pause"
                    st["printer_state"] = "paused"
                elif "resum" in act_norm or "reanud" in act_norm:
                    p_cmd = "resume"
                    st["printer_state"] = "printing"
                elif "cancel" in act_norm or "deten" in act_norm:
                    p_cmd = "cancel"
                    st["printer_state"] = "cancelled"
                elif "preheat" in act_norm or "precalent" in act_norm or "calent" in act_norm:
                    p_cmd = "preheat"
                    st["nozzle_temp"] = float(value if value is not None else 205)
                    st["bed_temp"] = 60.0
                payload = {"module": module_id, "action": p_cmd, "value": value, "state": dict(st)}
                ok, ms, note = self._transmit_payload(mod, payload)
                msg = f"{mod['name']}: '{p_cmd}' -> {st} ({note}, {ms:.1f} ms)"
                self._append_log(msg)
                self._notify_listeners({"type": "state_update", "module_id": module_id})
                return ("Éxito: " if ok else "Aviso (modo local): ") + msg

            payload = {"module": module_id, "action": act_norm, "state": dict(st)}

        ok, ms, note = self._transmit_payload(mod, payload)
        summary = f"{mod['name']} actualizado en {ms:.1f} ms ({note}) -> {self._compact_state_str(module_id)}"
        self._append_log(summary)
        self._notify_listeners({"type": "state_update", "module_id": module_id})
        return ("Éxito: " if ok else "Aviso (sin enlace físico, estado actualizado en HUD): ") + summary

    def run_protocol(self, protocol_id: str) -> str:
        """Ejecuta un protocolo completo en paralelo sobre todas las partes de la armadura."""
        t0 = time.perf_counter()
        plan: List[Tuple[str, str, Any]] = []
        label = protocol_id

        if protocol_id == "combat_mode":
            label = "PROTOCOLO MODO COMBATE"
            plan = [
                ("helmet", "close", None),
                ("helmet", "combat_red", None),
                ("arc_reactor", "overdrive", 100),
                ("right_arm", "repulsor", 90),
                ("left_arm", "repulsor", 90),
                ("back_flaps", "auto", None),
                ("boots", "hover", 40),
            ]
        elif protocol_id == "standby_mode":
            label = "PROTOCOLO MODO REPOSO"
            plan = [
                ("helmet", "cyan", None),
                ("arc_reactor", "steady", 55),
                ("right_arm", "repulsor", 0),
                ("left_arm", "repulsor", 0),
                ("back_flaps", "retract", 0),
                ("boots", "standby", 0),
            ]
        elif protocol_id == "open_suit":
            label = "PROTOCOLO APERTURA DE ARMADURA (CENTINELA)"
            plan = [
                ("helmet", "open", None),
                ("helmet", "cyan", None),
                ("right_arm", "open", None),
                ("left_arm", "open", None),
                ("back_flaps", "deploy", None),
                ("boots", "off", 0),
            ]
        elif protocol_id == "seal_suit":
            label = "PROTOCOLO SELLADO Y PRESURIZACIÓN MARK"
            plan = [
                ("helmet", "close", None),
                ("helmet", "cyan", None),
                ("right_arm", "close", None),
                ("left_arm", "close", None),
                ("back_flaps", "retract", None),
                ("arc_reactor", "steady", 75),
            ]
        elif protocol_id == "repulsor_test":
            label = "PRUEBA SINCRONIZADA DE REPULSORES"
            plan = [
                ("arc_reactor", "pulse", 95),
                ("right_arm", "repulsor", 100),
                ("left_arm", "repulsor", 100),
            ]
        elif protocol_id == "emergency_off":
            label = "CORTE DE EMERGENCIA DE ARMADURA"
            plan = [
                ("boots", "off", 0),
                ("right_arm", "repulsor", 0),
                ("left_arm", "repulsor", 0),
                ("back_flaps", "retract", 0),
                ("arc_reactor", "off", 0),
                ("helmet", "open", None),
            ]

        futures = [self._executor.submit(self._apply_module_action, m, a, v, None) for (m, a, v) in plan]
        for f in futures:
            f.result()

        total_ms = (time.perf_counter() - t0) * 1000.0
        self.save_hardware_state()
        msg = f"{label} completado en {total_ms:.1f} ms sobre {len(plan)} subsistemas simultáneos."
        self._append_log(f"⚡ {msg}")
        self._notify_listeners({"type": "protocol", "protocol": protocol_id})
        return f"Éxito: {msg}"

    # ------------------------------------------------------------------
    # Domótica en Tiempo Real (Home Assistant directo sin abrir ventana)
    # ------------------------------------------------------------------
    def control_smart_home(self, action: str, device_query: str = "", value: Optional[Any] = None) -> str:
        """Controla o consulta luces, interruptores y clima en Home Assistant vía REST API directa."""
        cfg = self._app_config_getter() if self._app_config_getter else {}
        ha_url = str(cfg.get("homeassistant_url", "") or "").strip().rstrip("/")
        ha_token = str(cfg.get("homeassistant_token", "") or "").strip()

        if not ha_url or not ha_token:
            return (
                "Aviso: Home Assistant aún no tiene URL o Token configurados. "
                "Puede configurarlos abriendo la app nativa 'Domotica'."
            )

        headers = {"Authorization": f"Bearer {ha_token}", "Content-Type": "application/json"}
        t0 = time.perf_counter()
        try:
            resp = self._http_session.get(f"{ha_url}/api/states", headers=headers, timeout=4.0)
            if resp.status_code != 200:
                return f"Error de conexión con Home Assistant (HTTP {resp.status_code})."
            entities = resp.json()
        except Exception as ex:
            return f"No se pudo conectar con Home Assistant en {ha_url}: {ex}"

        act_norm = _norm_key(action)
        q_norm = _norm_key(device_query)
        controllable_domains = ("light", "switch", "input_boolean", "fan", "climate", "cover", "lock", "sensor", "binary_sensor")
        pool = [
            e for e in entities
            if e.get("entity_id", "").split(".")[0] in controllable_domains
        ]

        if act_norm in ("list", "status", "estado", "listar") and not q_norm:
            if not pool:
                return "Conectado a Home Assistant, pero no se encontraron entidades compatibles."
            lines = []
            for e in pool[:25]:
                fn = e.get("attributes", {}).get("friendly_name") or e.get("entity_id")
                unit = e.get("attributes", {}).get("unit_of_measurement", "")
                lines.append(f"- {fn} ({e['entity_id']}): {e.get('state')} {unit}".strip())
            return "Estado actual de Domótica:\n" + "\n".join(lines)

        # Buscar mejor coincidencia por friendly_name o entity_id
        matched = None
        best_score = 0
        q_tokens = set(q_norm.split())
        for e in pool:
            eid = e.get("entity_id", "")
            fname = e.get("attributes", {}).get("friendly_name") or eid
            cand_norm = _norm_key(f"{fname} {eid}")
            if q_norm and (q_norm == _norm_key(fname) or q_norm == _norm_key(eid)):
                matched = e
                break
            if q_norm and q_norm in cand_norm:
                matched = e
                best_score = 100
                break
            overlap = len(q_tokens & set(cand_norm.split()))
            if overlap > best_score:
                best_score = overlap
                matched = e

        if not matched:
            avail = ", ".join(
                (e.get("attributes", {}).get("friendly_name") or e.get("entity_id", ""))
                for e in pool[:10]
            )
            return f"No se encontró el dispositivo '{device_query}' en Home Assistant. Disponibles: {avail}."

        eid = matched["entity_id"]
        domain = eid.split(".")[0]
        fname = matched.get("attributes", {}).get("friendly_name") or eid

        if act_norm in ("status", "estado", "leer"):
            unit = matched.get("attributes", {}).get("unit_of_measurement", "")
            return f"{fname} ({eid}) está actualmente en: {matched.get('state')} {unit}".strip()

        service = "toggle"
        payload: Dict[str, Any] = {"entity_id": eid}

        if domain == "climate" and (value is not None or "temp" in act_norm or "grado" in act_norm):
            service = "set_temperature"
            payload["temperature"] = float(value if value is not None else 22)
        elif any(k in act_norm for k in ("on", "encend", "prender", "activar", "abrir")):
            service = "open_cover" if domain == "cover" else ("unlock" if domain == "lock" else "turn_on")
            if domain == "light" and value is not None:
                try:
                    payload["brightness_pct"] = max(1, min(100, int(float(value))))
                except Exception:
                    pass
        elif any(k in act_norm for k in ("off", "apag", "desactivar", "cerrar")):
            service = "close_cover" if domain == "cover" else ("lock" if domain == "lock" else "turn_off")

        try:
            r_svc = self._http_session.post(
                f"{ha_url}/api/services/{domain}/{service}",
                headers=headers,
                json=payload,
                timeout=4.0,
            )
            ms = (time.perf_counter() - t0) * 1000.0
            if r_svc.status_code in (200, 201):
                msg = f"Domótica ejecutada en {ms:.0f} ms: '{fname}' -> {service} ({payload})"
                self._append_log(f"🏠 {msg}")
                return f"Éxito: {msg}"
            return f"Error al ejecutar {domain}.{service} en '{fname}': HTTP {r_svc.status_code}"
        except Exception as ex:
            return f"Fallo al enviar orden a Home Assistant: {ex}"

    # ------------------------------------------------------------------
    # Formateadores legibles de estado
    # ------------------------------------------------------------------
    def _compact_state_str(self, module_id: str) -> str:
        st = self.modules[module_id]["state"]
        if module_id == "helmet":
            return f"Máscara={st['mask'].upper()} ({st['servo_angle']}°), Ojos={st['eyes_led']}"
        if module_id == "arc_reactor":
            return f"Energía={st['power'].upper()} ({st['output_pct']}% | {st['led_mode']})"
        if module_id in ("right_arm", "left_arm"):
            return f"Guante={st['gauntlet'].upper()} ({st['servo_angle']}°), Repulsor={st['repulsor_pct']}%"
        if module_id == "back_flaps":
            return f"Flaps={st['flaps'].upper()} ({st['servo_angle']}°)"
        if module_id == "boots":
            return f"Propulsores={st['thrusters'].upper()} ({st['thrust_pct']}%)"
        if module_id == "dum_e":
            return f"Modo={st['mode']}, Base={st['base_angle']}°, Brazo={st['arm_angle']}°, Pinza={st['gripper']}"
        if module_id == "printer_3d":
            return f"Estado={st['printer_state']}, Boquilla={st['nozzle_temp']}°C, Cama={st['bed_temp']}°C"
        return str(st)

    def format_single_status(self, module_id: str) -> str:
        mod = self.modules[module_id]
        link = "SIMULADOR" if mod["transport"] == "sim" else f"{mod['transport'].upper()} ({mod['endpoint'] or 'sin IP/COM'})"
        online_txt = "ONLINE" if mod.get("online", True) else "OFFLINE"
        return f"{mod['name']} [{online_txt} | {link}]: {self._compact_state_str(module_id)}"

    def get_diagnostics_summary(self) -> str:
        lines = ["DIAGNÓSTICO EN TIEMPO REAL — SUBSISTEMAS FÍSICOS STARK:"]
        for mid in self.modules:
            lines.append(f"- {self.format_single_status(mid)}")
        return "\n".join(lines)
