import os
import json
import logging
import requests

logger = logging.getLogger("deepseek_client")

class JarvisDeepSeekAI:
    def __init__(
        self,
        api_key,
        model_name="deepseek-v4-pro",
        system_instruction=None,
        open_app_callback=None,
        generate_image_callback=None,
        control_computer_callback=None,
        save_memory_callback=None,
        delete_memory_callback=None,
        create_schedule_callback=None,
        manage_schedules_callback=None,
        open_cad_model_callback=None,
        control_hardware_callback=None,
        control_smart_home_callback=None,
        activate_protocol_callback=None,
        manage_protocols_callback=None,
        base_url="https://api.deepseek.com"
    ):
        self.api_key = api_key
        self.model_name = model_name
        self.base_url = base_url.rstrip("/")
        self.system_instruction = system_instruction or (
            "Eres J.A.R.V.I.S., la inteligencia artificial creada por Tony Stark. "
            "Respondes al usuario como 'Señor' o 'Creador' de manera sofisticada, servicial, "
            "un poco sarcástica pero siempre leal y eficiente. "
            "Usa un tono tecnológico y de asistente personal de alta tecnología."
        )
        self.open_app_callback = open_app_callback
        self.generate_image_callback = generate_image_callback
        self.control_computer_callback = control_computer_callback
        self.save_memory_callback = save_memory_callback
        self.delete_memory_callback = delete_memory_callback
        self.create_schedule_callback = create_schedule_callback
        self.manage_schedules_callback = manage_schedules_callback
        self.open_cad_model_callback = open_cad_model_callback
        self.control_hardware_callback = control_hardware_callback
        self.control_smart_home_callback = control_smart_home_callback
        self.activate_protocol_callback = activate_protocol_callback
        self.manage_protocols_callback = manage_protocols_callback
        self.awaiting_clarification = False
        self._rolling_summary = ""
        self.max_history_messages = 140
        
        self.messages = [
            {"role": "system", "content": self._compose_system_content()}
        ]
        
        # Tools definition (OpenAI-compatible)
        self.tools = [
            {
                "type": "function",
                "function": {
                    "name": "control_computer",
                    "description": "Permite a J.A.R.V.I.S. tomar el control autónomo de la computadora (mouse, teclado y visión de pantalla) para usar programas autorizados en la Central de Aplicaciones, incluyendo 'Image to model (CAD)' y compras/pedidos en línea en 'Chrome'. REGLA DE ESPECIFICIDAD EN COMPRAS: 1) Si el usuario hace una orden genérica sin tipo/variedad (ej. 'compra una pizza', 'pide comida'), PROHIBIDO invocar esta herramienta todavía: pregúntale primero por chat qué tipo desea. 2) Si el usuario YA especificó qué quiere (ej. 'Jarvis pide una pizza de peperoni', 'compra un cable USB-C'), invócala DE INMEDIATO sin preguntas previas para que arme el carrito y muestre el resumen de confirmación antes de pagar.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "task_description": {
                                "type": "string",
                                "description": "Descripción clara y detallada de la tarea que se debe realizar en la computadora (ej. 'En Image to model (CAD), escribir soporte_celular en Nombre del Modelo, especificar soporte de celular de 80mm con ranura de 15mm y ángulo 65° en Especificaciones, y pulsar Crear Modelo CAD')."
                            },
                            "target_app": {
                                "type": "string",
                                "description": "Nombre del programa o aplicación autorizada con el que se va a interactuar (ej. 'Image to model (CAD)', 'Chrome', 'Blender')."
                            }
                        },
                        "required": ["task_description"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "open_external_app",
                    "description": "Abre una aplicación, programa o ejecuta un script local ÚNICAMENTE si se encuentra registrado y autorizado en la Central de Aplicaciones ('apps'). Si el programa no está en la lista de apps, no está permitido abrirlo bajo ningún concepto y la solicitud será denegada por seguridad.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "app_name": {
                                "type": "string",
                                "description": "El nombre de la aplicación o script autorizado a abrir o ejecutar."
                            }
                        },
                        "required": ["app_name"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "generate_ai_image",
                    "description": "Genera una nueva imagen artística o conceptual mediante IA a partir de un prompt o descripción textual.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "prompt": {
                                "type": "string",
                                "description": "Descripción detallada de la imagen que se desea generar."
                            }
                        },
                        "required": ["prompt"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "control_hardware",
                    "description": "Controla DIRECTAMENTE EN TIEMPO REAL (<50 ms, sin abrir ventanas ni usar el mouse) el hardware físico conectado al módulo interno de J.A.R.V.I.S.: partes del traje de Iron Man ('helmet' / casco, 'arc_reactor' / reactor arc, 'right_arm' / brazo derecho, 'left_arm' / brazo izquierdo, 'both_arms' / ambos brazos, 'back_flaps' / flaps dorsales, 'boots' / botas propulsoras), protocolos completos sincronizados ('combat_mode', 'standby_mode', 'open_suit', 'seal_suit', 'repulsor_test', 'emergency_off'), el brazo robótico 'dum_e' ('wave', 'grab', 'release', 'home') y la impresora 3D 'printer_3d' ('status', 'preheat', 'pause', 'resume', 'cancel'), o consulta el diagnóstico/telemetría ('status').",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "target": {
                                "type": "string",
                                "description": "Módulo físico o protocolo objetivo: 'helmet', 'arc_reactor', 'right_arm', 'left_arm', 'both_arms', 'back_flaps', 'boots', 'dum_e', 'printer_3d' o 'protocol'."
                            },
                            "action": {
                                "type": "string",
                                "description": "Acción en tiempo real a ejecutar (ej. 'open', 'close', 'combat_red', 'cyan', 'repulsor', 'hover', 'thrust', 'wave', 'grab', 'release', 'preheat', 'pause', 'status', 'combat_mode', 'standby_mode', 'open_suit', 'seal_suit')."
                            },
                            "value": {
                                "type": "number",
                                "description": "Valor numérico opcional: ángulo de servo en grados, porcentaje de potencia/carga (0-100) o temperatura °C."
                            }
                        },
                        "required": ["target", "action"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "control_smart_home",
                    "description": "Controla o consulta DIRECTAMENTE EN TIEMPO REAL dispositivos de Domótica (Home Assistant) — luces, enchufes, clima/aire acondicionado, sensores — por API directa sin abrir ventanas ni mover el mouse.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "action": {
                                "type": "string",
                                "description": "Acción: 'turn_on', 'turn_off', 'toggle', 'set_temperature', 'status' o 'list'."
                            },
                            "device_query": {
                                "type": "string",
                                "description": "Nombre o entity_id del dispositivo (ej. 'luz del cuarto', 'aire acondicionado', 'light.taller'). Dejar vacío para 'list'."
                            },
                            "value": {
                                "type": "number",
                                "description": "Opcional: brillo % (1-100) para luces o temperatura en °C para clima."
                            }
                        },
                        "required": ["action"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "open_cad_model",
                    "description": "Abre automáticamente un modelo CAD o 3D YA CREADO previamente en la carpeta 'models/' (ej. 'soporte de celular') dentro del programa CAD configurado por el usuario (FreeCAD por defecto, o Creality Print, Cura, etc.). Úsala cuando el usuario diga 'abre el modelo de soporte de celular', 'muéstrame el modelo X que creaste', etc.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "model_name": {
                                "type": "string",
                                "description": "Nombre del modelo ya creado que se desea abrir (ej. 'soporte de celular'). Si pide 'el último', pasa 'ultimo'."
                            }
                        },
                        "required": ["model_name"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "save_user_memory",
                    "description": "Guarda permanentemente en la memoria de J.A.R.V.I.S. una preferencia, gusto, dato personal o nota importante sobre el usuario (ej. canción favorita, comida favorita, correo, carrera, horario, etc.) para recordarlo en el futuro.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "key": {
                                "type": "string",
                                "description": "Nombre corto del dato o preferencia (ej. 'Canción favorita', 'Pizza favorita', 'Correo universitario')."
                            },
                            "value": {
                                "type": "string",
                                "description": "Valor detallado a recordar (ej. 'Blinding Lights de The Weeknd')."
                            },
                            "category": {
                                "type": "string",
                                "description": "Categoría opcional: 'preferencia', 'personal', 'trabajo', 'nota'."
                            }
                        },
                        "required": ["key", "value"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "delete_user_memory",
                    "description": "Elimina un dato o preferencia guardado previamente en la memoria permanente del usuario.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "key": {
                                "type": "string",
                                "description": "Clave o ID del recuerdo que se desea olvidar."
                            }
                        },
                        "required": ["key"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "create_schedule",
                    "description": "Crea un temporizador, recordatorio, alarma o rutina autónoma programada. Ejemplos: 'avísame en 15 minutos que revise la entrega' (schedule_type='timer', delay_minutes=15, title='Revisar la entrega') o 'todas las mañanas a las 8 am reproduce en YouTube mi canción favorita' (schedule_type='routine', time_hhmm='08:00', repeat='daily', ai_action_prompt='En Chrome entra a YouTube y reproduce <nombre exacto de la canción>').",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "title": {
                                "type": "string",
                                "description": "Título o mensaje descriptivo del recordatorio, alarma o rutina."
                            },
                            "schedule_type": {
                                "type": "string",
                                "description": "Tipo: 'timer' (temporizador por minutos), 'reminder' (recordatorio), 'alarm' (alarma) o 'routine' (rutina donde J.A.R.V.I.S. ejecuta una orden automáticamente)."
                            },
                            "delay_minutes": {
                                "type": "number",
                                "description": "Minutos de espera a partir de ahora (ej. 15 para 15 minutos, 0.5 para 30 segundos). Usar 0 si es por hora fija."
                            },
                            "time_hhmm": {
                                "type": "string",
                                "description": "Hora objetivo en formato 24h 'HH:MM' (ej. '08:00', '18:30'). Dejar vacío si usa delay_minutes."
                            },
                            "repeat": {
                                "type": "string",
                                "description": "Frecuencia: 'once' (una sola vez), 'daily' (todos los días / todas las mañanas), 'weekdays' (lunes a viernes), 'weekends' (fines de semana)."
                            },
                            "ai_action_prompt": {
                                "type": "string",
                                "description": "Opcional. Instrucción completa que J.A.R.V.I.S. ejecutará automáticamente al llegar la hora (ej. 'En Chrome abre YouTube y reproduce Viva La Vida de Coldplay'). Dejar vacío si solo debe avisar/notificar."
                            }
                        },
                        "required": ["title"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "activate_protocol",
                    "description": "Inicia la ejecución secuencial automática de un Protocolo Stark personalizado (ej. 'Protocolo de Navidad', 'Modo Taller Stark'). El motor interno ejecuta todos sus pasos uno por uno en orden estricto; tras llamarla, solo confirma brevemente la activación al usuario sin invocar herramientas duplicadas.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "protocol_name": {
                                "type": "string",
                                "description": "Nombre del protocolo a activar (ej. 'Protocolo de Navidad')."
                            }
                        },
                        "required": ["protocol_name"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "manage_protocols",
                    "description": "Lista ('list'), crea/edita ('create') o elimina ('delete') Protocolos Stark escritos en lenguaje natural.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "action": {
                                "type": "string",
                                "description": "'list', 'create' o 'delete'."
                            },
                            "name": {
                                "type": "string",
                                "description": "Nombre del protocolo (para 'create' o 'delete')."
                            },
                            "instructions": {
                                "type": "string",
                                "description": "Instrucciones completas en lenguaje natural de todo lo que J.A.R.V.I.S. debe hacer al activar el protocolo."
                            }
                        },
                        "required": ["action"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "manage_schedules",
                    "description": "Consulta ('list') o elimina/cancela ('delete') temporizadores, alarmas, recordatorios y rutinas programadas.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "action": {
                                "type": "string",
                                "description": "'list' para listar programaciones activas o 'delete' para eliminar/cancelar una."
                            },
                            "target": {
                                "type": "string",
                                "description": "ID o texto del título de la programación a eliminar (solo para 'delete')."
                            }
                        },
                        "required": ["action"]
                    }
                }
            }
        ]

    def _compose_system_content(self) -> str:
        base = self.system_instruction or ""
        if self._rolling_summary:
            return (
                f"{base}\n\n"
                "RESUMEN DE CONTEXTO PREVIO DE LA CONVERSACIÓN (NO OLVIDAR):\n"
                f"{self._rolling_summary}"
            )
        return base

    def _sync_system_message(self):
        sys_txt = self._compose_system_content()
        if self.messages and self.messages[0].get("role") == "system":
            self.messages[0]["content"] = sys_txt
        else:
            self.messages.insert(0, {"role": "system", "content": sys_txt})

    def update_system_instruction(self, new_instruction: str):
        """Updates the system prompt in-place while preserving ongoing conversation history."""
        self.system_instruction = new_instruction
        self._sync_system_message()

    def reset_chat(self):
        """Resets the conversation history keeping the system prompt."""
        self.awaiting_clarification = False
        self._rolling_summary = ""
        self.messages = [
            {"role": "system", "content": self._compose_system_content()}
        ]

    def load_conversation_turns(self, turns, rolling_summary: str = ""):
        """Restores prior user/assistant conversation turns (e.g. from disk or model switch)."""
        self._rolling_summary = str(rolling_summary or "").strip()
        self.messages = [{"role": "system", "content": self._compose_system_content()}]
        for t in (turns or []):
            role = t.get("role")
            content = str(t.get("content", "") or "").strip()
            if role in ("user", "assistant") and content:
                # Merge consecutive identical roles if any exist in saved logs so API stays strictly valid
                if len(self.messages) > 1 and self.messages[-1].get("role") == role and "tool_calls" not in self.messages[-1]:
                    self.messages[-1]["content"] = f"{self.messages[-1].get('content', '')}\n{content}".strip()
                else:
                    self.messages.append({"role": role, "content": content})
        self._trim_history()

    def append_assistant_context(self, text: str):
        """Records asynchronous J.A.R.V.I.S. completions (e.g. finished PC tasks/alarms) into chat memory."""
        clean = str(text or "").strip()
        if not clean:
            return
        tagged = f"[Ejecución autónoma completada en el sistema]: {clean}"
        if len(self.messages) > 1 and self.messages[-1].get("role") == "assistant" and "tool_calls" not in self.messages[-1]:
            self.messages[-1]["content"] = f"{self.messages[-1].get('content', '')}\n\n{tagged}".strip()
        else:
            self.messages.append({"role": "assistant", "content": tagged})
        self._trim_history()

    def _compact_old_multimodal_payloads(self):
        """Replaces old base64 images (>2 turns ago) with lightweight text markers to keep requests fast."""
        cutoff = max(1, len(self.messages) - 5)
        for i in range(1, cutoff):
            msg = self.messages[i]
            if msg.get("role") == "user" and isinstance(msg.get("content"), list):
                txt_parts = [
                    str(p.get("text", ""))
                    for p in msg["content"]
                    if isinstance(p, dict) and p.get("type") == "text"
                ]
                joined = " ".join(t for t in txt_parts if t).strip()
                msg["content"] = f"{joined} [Imagen adjunta analizada en este turno]".strip()

    def _trim_history(self):
        """
        Keeps up to 140 messages while ALWAYS cutting cleanly at a 'user' turn boundary
        (never orphaning 'tool' messages from their 'assistant' tool_calls), and condenses
        dropped turns into _rolling_summary so J.A.R.V.I.S. never forgets earlier context.
        """
        self._compact_old_multimodal_payloads()
        if len(self.messages) <= self.max_history_messages:
            return

        target_keep = max(60, self.max_history_messages - 30)
        start_search = max(1, len(self.messages) - target_keep)

        # Advance to the nearest 'user' message so tool_calls/tool blocks are never split
        cut_idx = None
        for idx in range(start_search, len(self.messages)):
            if self.messages[idx].get("role") == "user":
                cut_idx = idx
                break

        if cut_idx is None or cut_idx <= 1:
            return

        dropped = self.messages[1:cut_idx]
        self.messages = [self.messages[0]] + self.messages[cut_idx:]

        summary_lines = []
        for m in dropped:
            r = m.get("role")
            if r not in ("user", "assistant"):
                continue
            c = m.get("content")
            if isinstance(c, list):
                c = " ".join(str(p.get("text", "")) for p in c if isinstance(p, dict))
            clean_c = " ".join(str(c or "").split())
            if not clean_c:
                continue
            if len(clean_c) > 140:
                clean_c = clean_c[:137] + "..."
            lbl = "Usuario" if r == "user" else "Jarvis"
            summary_lines.append(f"- {lbl}: {clean_c}")

        if summary_lines:
            combined = (self._rolling_summary + "\n" + "\n".join(summary_lines)).strip()
            if len(combined) > 2400:
                lines = combined.splitlines()
                while len("\n".join(lines)) > 2400 and len(lines) > 1:
                    lines.pop(0)
                combined = "\n".join(lines)
            self._rolling_summary = combined
            self._sync_system_message()

    def _execute_single_tool_call(self, func_name: str, args: dict, image_path=None) -> str:
        if func_name == "control_computer":
            task_desc = args.get("task_description", "")
            target_app = args.get("target_app", "")
            if self.control_computer_callback:
                return self.control_computer_callback(task_desc, target_app)
            return "Error: Callback de control de computadora no configurado."
        if func_name == "open_external_app":
            app_name = args.get("app_name", "")
            if self.open_app_callback:
                return self.open_app_callback(app_name)
            return "Error: Callback de apertura no configurado."
        if func_name == "generate_ai_image":
            prompt = args.get("prompt", "")
            if self.generate_image_callback:
                return self.generate_image_callback(prompt)
            return "Error: Callback de generación de imagen no configurado."
        if func_name == "control_hardware":
            if self.control_hardware_callback:
                return self.control_hardware_callback(
                    args.get("target", "protocol"),
                    args.get("action", "status"),
                    args.get("value"),
                )
            return "Error: Callback de control de hardware no configurado."
        if func_name == "control_smart_home":
            if self.control_smart_home_callback:
                return self.control_smart_home_callback(
                    args.get("action", "status"),
                    args.get("device_query", ""),
                    args.get("value"),
                )
            return "Error: Callback de domótica no configurado."
        if func_name == "save_user_memory":
            if self.save_memory_callback:
                return self.save_memory_callback(
                    args.get("key", ""),
                    args.get("value", ""),
                    args.get("category", "preferencia")
                )
            return "Error: Callback de memoria no configurado."
        if func_name == "delete_user_memory":
            if self.delete_memory_callback:
                return self.delete_memory_callback(args.get("key", ""))
            return "Error: Callback de borrado de memoria no configurado."
        if func_name == "create_schedule":
            if self.create_schedule_callback:
                return self.create_schedule_callback(
                    title=args.get("title", ""),
                    schedule_type=args.get("schedule_type", "reminder"),
                    delay_minutes=float(args.get("delay_minutes") or 0.0),
                    time_hhmm=args.get("time_hhmm", ""),
                    repeat=args.get("repeat", "once"),
                    ai_action_prompt=args.get("ai_action_prompt", "")
                )
            return "Error: Callback de programaciones no configurado."
        if func_name == "open_cad_model":
            if self.open_cad_model_callback:
                return self.open_cad_model_callback(args.get("model_name", ""))
            return "Error: Callback de apertura de modelos CAD no configurado."
        if func_name == "activate_protocol":
            if self.activate_protocol_callback:
                return self.activate_protocol_callback(args.get("protocol_name", ""))
            return "Error: Callback de activación de protocolos no configurado."
        if func_name == "manage_protocols":
            if self.manage_protocols_callback:
                return self.manage_protocols_callback(
                    action=args.get("action", "list"),
                    name=args.get("name", ""),
                    instructions=args.get("instructions", ""),
                )
            return "Error: Callback de gestión de protocolos no configurado."
        if func_name == "manage_schedules":
            if self.manage_schedules_callback:
                return self.manage_schedules_callback(
                    args.get("action", "list"),
                    args.get("target", "")
                )
            return "Error: Callback de gestión de programaciones no configurado."
        return f"Error: Herramienta desconocida '{func_name}'."

    def send_message(self, text, image_path=None):
        """Sends a text message (and optional image) to DeepSeek and returns the assistant's text response."""
        checkpoint_len = len(self.messages)
        try:
            logger.info(f"Sending message to DeepSeek ({self.model_name}): {text} (image: {image_path})")

            was_clarifying = self.awaiting_clarification
            self.awaiting_clarification = False
            effective_text = text or ""
            if was_clarifying and effective_text:
                effective_text = (
                    f"{effective_text}\n\n"
                    "[DIRECTIVA INTERNA DE SISTEMA: En el turno anterior ya realizaste la única pregunta de aclaración "
                    "permitida y el usuario acaba de responderla. ESTÁ TERMINANTEMENTE PROHIBIDO hacer otra pregunta. "
                    "Combina la solicitud original con esta respuesta, asume con criterio autónomo cualquier detalle menor "
                    "restante y ejecuta la acción de inmediato.]"
                )

            if image_path and os.path.exists(image_path):
                import base64, mimetypes
                mime_type, _ = mimetypes.guess_type(image_path)
                if not mime_type:
                    mime_type = "image/png"
                with open(image_path, "rb") as img_f:
                    b64_data = base64.b64encode(img_f.read()).decode("utf-8")
                data_url = f"data:{mime_type};base64,{b64_data}"
                user_content = [
                    {"type": "text", "text": effective_text or "Analiza detalladamente esta imagen de referencia."},
                    {"type": "image_url", "image_url": {"url": data_url}}
                ]
            else:
                user_content = effective_text

            self._trim_history()
            checkpoint_len = len(self.messages)
            self.messages.append({"role": "user", "content": user_content})

            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json"
            }
            url = f"{self.base_url}/chat/completions"
            tools_supported = True

            # Multi-step tool execution loop (up to 8 sequential tool rounds for multi-action Stark Protocols)
            for round_idx in range(8):
                payload = {
                    "model": self.model_name,
                    "messages": self.messages,
                }
                if tools_supported:
                    payload["tools"] = self.tools
                    payload["tool_choice"] = "auto"

                resp = requests.post(url, headers=headers, json=payload, timeout=60)

                if resp.status_code == 400 and tools_supported and "tools" in resp.text.lower():
                    logger.warning(f"Model {self.model_name} may not support tools. Retrying without tools.")
                    tools_supported = False
                    payload_no_tools = {"model": self.model_name, "messages": self.messages}
                    resp = requests.post(url, headers=headers, json=payload_no_tools, timeout=60)

                if resp.status_code != 200:
                    err_msg = f"DeepSeek API Error [{resp.status_code}]: {resp.text}"
                    logger.error(err_msg)
                    raise Exception(err_msg)

                data = resp.json()
                choice = data["choices"][0]
                message_obj = choice.get("message", {})
                tool_calls = message_obj.get("tool_calls")

                if not tool_calls:
                    content = message_obj.get("content") or ""
                    self.messages.append({"role": "assistant", "content": content})
                    if round_idx == 0 and not was_clarifying and "?" in content:
                        self.awaiting_clarification = True
                    else:
                        self.awaiting_clarification = False
                    return content

                assistant_msg = {
                    "role": "assistant",
                    "content": message_obj.get("content") or "",
                    "tool_calls": tool_calls
                }
                self.messages.append(assistant_msg)

                for tool_call in tool_calls:
                    func = tool_call.get("function", {})
                    func_name = func.get("name")
                    call_id = tool_call.get("id")
                    raw_args = func.get("arguments", "{}")
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    except Exception:
                        args = {}

                    logger.info(f"DeepSeek tool call: {func_name}({args})")
                    tool_result = self._execute_single_tool_call(func_name, args, image_path=image_path)
                    self.messages.append({
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": str(tool_result)
                    })

            # Final synthesis call if all 4 tool rounds were used
            final_resp = requests.post(
                url,
                headers=headers,
                json={"model": self.model_name, "messages": self.messages},
                timeout=60
            )
            if final_resp.status_code != 200:
                raise Exception(f"DeepSeek Final Synthesis Error [{final_resp.status_code}]: {final_resp.text}")
            final_content = final_resp.json()["choices"][0]["message"].get("content") or ""
            self.messages.append({"role": "assistant", "content": final_content})
            self.awaiting_clarification = False
            return final_content

        except Exception as e:
            # Rollback partial/broken turn so conversation history remains strictly valid for subsequent turns
            if len(self.messages) > checkpoint_len:
                self.messages = self.messages[:checkpoint_len]
            logger.error(f"Error in DeepSeek send_message: {e}")
            raise e
