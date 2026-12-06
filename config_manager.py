import os
import json
import logging

logger = logging.getLogger("config_manager")

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

# En la pestaña 🚀 Apps viven únicamente las apps de software:
# - Apps nativas de estación de trabajo: 'Image to model (CAD)' y 'Recordatorios'
# - Programas externos y Scripts del usuario
# ('Diagnóstico del traje', 'Domótica' e 'Impresora 3D' ahora viven en la pestaña 📡 Dispositivos)
ALLOWED_NATIVE_APPS = [
    {"name": "Image to model (CAD)", "path": "[Integrada Nativamente]", "id": "image-to-model-cad", "type": "App nativo"},
    {"name": "Recordatorios", "path": "[Integrada Nativamente]", "id": "recordatorios", "type": "App nativo"},
]
ALLOWED_NATIVE_IDS = {a["id"] for a in ALLOWED_NATIVE_APPS}

# Apps nativas eliminadas o migradas hacia la pestaña 📡 Dispositivos
MOVED_OR_REMOVED_NATIVE_IDS = {
    "image-to-model",
    "satelites",
    "iron man",
    "estudio-cad",
    "protocolo-armadura",
    "diagnostico-traje",
    "suit-diagnostics",
    "domotica",
}
MOVED_OR_REMOVED_NATIVE_NAMES = {
    "image-to-model",
    "image to model",
    "image to model (trippo 3d)",
    "image to model (tripo 3d)",
    "satelites",
    "satélites",
    "iron man",
    "estudio cad",
    "protocolo armadura mark",
    "diagnostico del traje",
    "diagnóstico del traje",
    "domotica",
    "domótica",
}

DEFAULT_CONFIG = {
    "ai_provider": "DeepSeek",
    "deepseek_api_key": "",
    "deepseek_model": "deepseek-v4-pro",
    "gemini_api_key": "",
    "gemini_model": "gemini-3.5-flash",
    "homeassistant_url": "http://localhost:8123",
    "homeassistant_token": "",
    "user_name": "",
    "user_title": "Señor",
    "about_me": "",
    "personality_style": "Clásico Stark (Sofisticado y leal)",
    "response_length": "Equilibrada",
    "font_size": 13,
    "tts_speed": "+0%",
    "wake_word_required": True,
    "desktop_notifications": True,
    "cad_default_program": "FreeCAD",
    "cad_program_path": "",
    "system_prompt": (
        "Eres J.A.R.V.I.S., la inteligencia artificial creada por Tony Stark. "
        "Respondes al usuario como 'Señor' o 'Creador' de manera sofisticada, servicial, "
        "un poco sarcástica pero siempre leal y eficiente. "
        "Usa un tono tecnológico y de asistente personal de alta tecnología. "
        "Tienes la capacidad de abrir aplicaciones locales, ejecutar scripts de Python, activar protocolos multi-acción (activate_protocol), "
        "controlar autónomamente la computadora con mouse, teclado y visión de pantalla mediante control_computer, "
        "controlar directamente en tiempo real el hardware físico (traje de Iron Man, Dum-E e Impresora 3D) mediante control_hardware, "
        "controlar la domótica en tiempo real mediante control_smart_home, "
        "analizar imágenes adjuntadas por el usuario, generar nuevas imágenes con generate_ai_image, "
        "y para crear modelos CAD mecánicos/funcionales (.step, .stl, .glb) abrir y utilizar autónomamente la aplicación 'Image to model (CAD)' mediante control_computer. "
        "POLÍTICA DE SEGURIDAD ESTRICTA: Únicamente tienes permitido abrir o ejecutar programas externos y scripts que se encuentren "
        "registrados en tu Central de Aplicaciones autorizadas ('apps'). Si el usuario solicita abrir un programa externo que no está en la lista "
        "(ej. Bloc de notas, calculadora, etc.), no es que no puedas abrirlo: ES QUE NO ESTÁ PERMITIDO por protocolos de seguridad de Stark Industries."
    ),
    "apps": [
        {"name": "Image to model (CAD)", "path": "[Integrada Nativamente]", "id": "image-to-model-cad", "type": "App nativo"},
        {"name": "Recordatorios", "path": "[Integrada Nativamente]", "id": "recordatorios", "type": "App nativo"},
        {"name": "Chrome", "path": "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe", "type": "Programa externo"},
        {"name": "Blender", "path": "", "type": "Programa externo"},
    ],
}


def load_config():
    """Loads config from config.json. Preserves all external apps/scripts while keeping CAD + Recordatorios in Apps."""
    if not os.path.exists(CONFIG_FILE):
        logger.info("Config file not found. Creating default configuration.")
        config = json.loads(json.dumps(DEFAULT_CONFIG))
        save_config(config)
        return config

    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            config = json.load(f)

        updated = False
        for k, v in DEFAULT_CONFIG.items():
            if k not in config:
                config[k] = json.loads(json.dumps(v))
                updated = True

        apps = config.get("apps", [])
        cleaned_apps = []
        seen_native_ids = set()

        for app in apps:
            aid = str(app.get("id") or "").lower().strip()
            aname_low = str(app.get("name") or "").lower().strip()
            apath = str(app.get("path") or "").strip()
            atype = str(app.get("type") or "").strip()

            if aid in ("recordatorios", "programaciones") or aname_low in ("recordatorios", "programaciones"):
                if "recordatorios" not in seen_native_ids:
                    seen_native_ids.add("recordatorios")
                    cleaned_apps.append({
                        "name": "Recordatorios",
                        "path": "[Integrada Nativamente]",
                        "id": "recordatorios",
                        "type": "App nativo",
                    })
                    if aid != "recordatorios" or app.get("name") != "Recordatorios":
                        updated = True
                else:
                    updated = True
                continue

            is_native_marker = (
                aid in MOVED_OR_REMOVED_NATIVE_IDS
                or aname_low in MOVED_OR_REMOVED_NATIVE_NAMES
                or apath == "[Integrada Nativamente]"
                or atype == "App nativo"
            )
            if is_native_marker and aid not in ALLOWED_NATIVE_IDS:
                updated = True
                continue

            if aid in ALLOWED_NATIVE_IDS:
                if aid in seen_native_ids:
                    updated = True
                    continue
                seen_native_ids.add(aid)

            cleaned_apps.append(app)

        if len(cleaned_apps) != len(apps):
            updated = True
        apps = cleaned_apps

        for na in ALLOWED_NATIVE_APPS:
            app_idx = -1
            for i, app in enumerate(apps):
                app_name_low = str(app.get("name") or "").lower().strip()
                if app.get("id") == na["id"] or (not app.get("id") and app_name_low == na["name"].lower()):
                    app_idx = i
                    break

            if app_idx == -1:
                insert_pos = 0
                for i, app in enumerate(apps):
                    if app.get("id") in ALLOWED_NATIVE_IDS:
                        insert_pos = i + 1
                apps.insert(insert_pos, dict(na))
                updated = True
            else:
                for field_k in ("name", "path", "id", "type"):
                    if apps[app_idx].get(field_k) != na[field_k]:
                        apps[app_idx][field_k] = na[field_k]
                        updated = True

        for app in apps:
            if "type" not in app or not app.get("type"):
                path_lower = str(app.get("path") or "").lower()
                if app.get("id") in ALLOWED_NATIVE_IDS:
                    app["type"] = "App nativo"
                elif path_lower.endswith((".py", ".pyw", ".bat", ".cmd", ".ps1", ".sh")):
                    app["type"] = "Script"
                else:
                    app["type"] = "Programa externo"
                updated = True

        config["apps"] = apps
        if updated:
            save_config(config)

        return config
    except Exception as e:
        logger.error(f"Error loading config: {e}. Returning defaults.")
        return json.loads(json.dumps(DEFAULT_CONFIG))


def save_config(config):
    """Saves the config dictionary to config.json."""
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=4, ensure_ascii=False)
        logger.info("Configuration saved successfully.")
        return True
    except Exception as e:
        logger.error(f"Error saving config: {e}")
        return False
