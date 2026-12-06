import os
import logging
import warnings

# Suppress google.generativeai deprecation warning
warnings.filterwarnings("ignore", category=FutureWarning)

import google.generativeai as genai

logger = logging.getLogger("gemini_client")

class JarvisAI:
    def __init__(
        self,
        api_key,
        model_name="gemini-3.5-flash",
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
    ):
        self.api_key = api_key
        self.model_name = model_name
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
        self._tool_called_in_turn = False
        
        # Configure API key
        genai.configure(api_key=self.api_key)
        
        # Define tool functions inside the class to capture self context
        def control_computer(task_description: str, target_app: str = "") -> str:
            """Permite a J.A.R.V.I.S. tomar el control autónomo de la computadora (mouse, teclado y visión de pantalla) para interactuar con programas autorizados en la Central de Aplicaciones, incluyendo 'Image to model (CAD)' y compras/pedidos en 'Chrome'. REGLA DE ESPECIFICIDAD: Si piden una compra genérica ('compra una pizza'), NO invoques esta herramienta aún y pregunta por chat qué tipo desea; si ya es específica ('pide una pizza de peperoni'), invócala DE INMEDIATO sin preguntar nada previo para armar el carrito y pausar en el resumen de confirmación.
            
            Args:
                task_description: Descripción detallada de la tarea a realizar en la computadora.
                target_app: Nombre de la aplicación autorizada involucrada (ej. 'Image to model (CAD)', 'Chrome', 'Blender').
            """
            self._tool_called_in_turn = True
            logger.info(f"Jarvis AI tool call: control_computer('{task_description}', target_app='{target_app}')")
            if self.control_computer_callback:
                return self.control_computer_callback(task_description, target_app)
            return "Error: Callback de control de computadora no configurado en el sistema."

        def open_external_app(app_name: str) -> str:
            """Abre una aplicación o script local ÚNICAMENTE si se encuentra registrado y autorizado en la Central de Aplicaciones ('apps'). Si el programa no está registrado en la lista de apps, no está permitido abrirlo bajo ningún concepto y la solicitud será denegada por seguridad.
            
            Args:
                app_name: El nombre de la aplicación o script autorizado a abrir o ejecutar.
            """
            self._tool_called_in_turn = True
            logger.info(f"Jarvis AI tool call: open_external_app('{app_name}')")
            if self.open_app_callback:
                return self.open_app_callback(app_name)
            return "Error: Callback de apertura de aplicación no configurado en el sistema."

        def generate_ai_image(prompt: str) -> str:
            """Genera una imagen conceptual o artística mediante IA a partir de un texto descriptivo.
            
            Args:
                prompt: Descripción en texto de la imagen a generar.
            """
            self._tool_called_in_turn = True
            logger.info(f"Jarvis AI tool call: generate_ai_image('{prompt}')")
            if self.generate_image_callback:
                return self.generate_image_callback(prompt)
            return "Error: Callback de generación de imagen no configurado."

        def control_hardware(target: str, action: str, value: float = -1.0) -> str:
            """Controla DIRECTAMENTE EN TIEMPO REAL (<50 ms, sin abrir ventanas ni mover el mouse) el hardware físico conectado a J.A.R.V.I.S.: partes del traje de Iron Man ('helmet', 'arc_reactor', 'right_arm', 'left_arm', 'both_arms', 'back_flaps', 'boots'), protocolos sincronizados ('combat_mode', 'standby_mode', 'open_suit', 'seal_suit', 'repulsor_test', 'emergency_off'), el brazo robótico 'dum_e' y la impresora 3D 'printer_3d', o consulta telemetría ('status').

            Args:
                target: Módulo físico o 'protocol' (ej. 'helmet', 'right_arm', 'dum_e', 'printer_3d', 'protocol').
                action: Acción en tiempo real (ej. 'open', 'close', 'repulsor', 'combat_mode', 'wave', 'status').
                value: Ángulo, porcentaje (0-100) o temperatura opcional (-1 si no aplica).
            """
            self._tool_called_in_turn = True
            eff_val = None if value is None or float(value) < 0 else value
            logger.info(f"Jarvis AI tool call: control_hardware('{target}', '{action}', {eff_val})")
            if self.control_hardware_callback:
                return self.control_hardware_callback(target, action, eff_val)
            return "Error: Callback de hardware físico no configurado."

        def control_smart_home(action: str, device_query: str = "", value: float = -1.0) -> str:
            """Controla o consulta en tiempo real dispositivos de Domótica (Home Assistant) — luces, interruptores, clima — vía API directa sin abrir ventanas.

            Args:
                action: 'turn_on', 'turn_off', 'toggle', 'set_temperature', 'status' o 'list'.
                device_query: Nombre o entity_id del dispositivo (vacío para 'list').
                value: Brillo (1-100) o temperatura en °C opcional (-1 si no aplica).
            """
            self._tool_called_in_turn = True
            eff_val = None if value is None or float(value) < 0 else value
            if self.control_smart_home_callback:
                return self.control_smart_home_callback(action, device_query, eff_val)
            return "Error: Callback de domótica no configurado."

        def save_user_memory(key: str, value: str, category: str = "preferencia") -> str:
            """Guarda permanentemente en la memoria de J.A.R.V.I.S. una preferencia, gusto o dato personal del usuario (ej. canción favorita, correo, comida favorita)."""
            self._tool_called_in_turn = True
            if self.save_memory_callback:
                return self.save_memory_callback(key, value, category)
            return "Error: Callback de memoria no configurado."

        def delete_user_memory(key: str) -> str:
            """Elimina un recuerdo o preferencia guardado previamente en la memoria del usuario."""
            self._tool_called_in_turn = True
            if self.delete_memory_callback:
                return self.delete_memory_callback(key)
            return "Error: Callback de borrado de memoria no configurado."

        def create_schedule(
            title: str,
            schedule_type: str = "reminder",
            delay_minutes: float = 0.0,
            time_hhmm: str = "",
            repeat: str = "once",
            ai_action_prompt: str = ""
        ) -> str:
            """Crea un temporizador ('timer' con delay_minutes), recordatorio ('reminder'), alarma ('alarm' con time_hhmm='HH:MM') o rutina autónoma ('routine' con ai_action_prompt que J.A.R.V.I.S. ejecutará a la hora indicada)."""
            self._tool_called_in_turn = True
            if self.create_schedule_callback:
                return self.create_schedule_callback(
                    title=title,
                    schedule_type=schedule_type,
                    delay_minutes=float(delay_minutes or 0.0),
                    time_hhmm=time_hhmm,
                    repeat=repeat,
                    ai_action_prompt=ai_action_prompt
                )
            return "Error: Callback de programaciones no configurado."

        def manage_schedules(action: str = "list", target: str = "") -> str:
            """Lista ('list') o elimina/cancela ('delete') programaciones, alarmas o temporizadores."""
            self._tool_called_in_turn = True
            if self.manage_schedules_callback:
                return self.manage_schedules_callback(action, target)
            return "Error: Callback de gestión de programaciones no configurado."

        def open_cad_model(model_name: str) -> str:
            """Abre automáticamente un modelo CAD o 3D YA CREADO previamente en la carpeta 'models/' (ej. 'soporte de celular') dentro del programa CAD configurado por el usuario (FreeCAD por defecto, Creality Print, Cura, etc.).
            
            Args:
                model_name: Nombre del modelo previamente creado que se desea abrir (ej. 'soporte de celular' o 'ultimo').
            """
            self._tool_called_in_turn = True
            if self.open_cad_model_callback:
                return self.open_cad_model_callback(model_name)
            return "Error: Callback de apertura de modelos CAD no configurado."

        def activate_protocol(protocol_name: str) -> str:
            """Inicia la ejecución secuencial automática del Protocolo Stark indicado (ej. 'Protocolo de Navidad'). El motor interno ejecuta cada paso en orden estricto; tras llamarla, solo confirma brevemente la activación al usuario."""
            self._tool_called_in_turn = True
            if self.activate_protocol_callback:
                return self.activate_protocol_callback(protocol_name)
            return "Error: Callback de protocolos no configurado."

        def manage_protocols(
            action: str = "list",
            name: str = "",
            instructions: str = "",
        ) -> str:
            """Lista ('list'), crea/edita ('create', pasando el texto libre en 'instructions') o elimina ('delete') Protocolos Stark."""
            self._tool_called_in_turn = True
            if self.manage_protocols_callback:
                return self.manage_protocols_callback(
                    action=action,
                    name=name,
                    instructions=instructions,
                )
            return "Error: Callback de gestión de protocolos no configurado."

        self.tools = [
            control_computer,
            open_external_app,
            generate_ai_image,
            control_hardware,
            control_smart_home,
            activate_protocol,
            manage_protocols,
            open_cad_model,
            save_user_memory,
            delete_user_memory,
            create_schedule,
            manage_schedules,
        ]
        
        self._rolling_summary = ""

        # Initialize model
        self.model = genai.GenerativeModel(
            model_name=self.model_name,
            system_instruction=self._compose_system_content(),
            tools=self.tools
        )
        
        # Start chat with automatic tool call execution
        self.chat = self.model.start_chat(enable_automatic_function_calling=True)

    def _compose_system_content(self) -> str:
        base = self.system_instruction or ""
        if self._rolling_summary:
            return (
                f"{base}\n\n"
                "RESUMEN DE CONTEXTO PREVIO DE LA CONVERSACIÓN (NO OLVIDAR):\n"
                f"{self._rolling_summary}"
            )
        return base

    def _rebuild_chat_with_history(self, gemini_history):
        self.model = genai.GenerativeModel(
            model_name=self.model_name,
            system_instruction=self._compose_system_content(),
            tools=self.tools
        )
        self.chat = self.model.start_chat(history=gemini_history, enable_automatic_function_calling=True)

    def update_system_instruction(self, new_instruction: str):
        """Updates system instruction while preserving existing Gemini chat history."""
        self.system_instruction = new_instruction
        old_history = list(self.chat.history) if hasattr(self, "chat") and self.chat else []
        self._rebuild_chat_with_history(old_history)

    def reset_chat(self):
        """Clears conversation history while keeping the system instruction."""
        self.awaiting_clarification = False
        self._rolling_summary = ""
        self._rebuild_chat_with_history([])

    def load_conversation_turns(self, turns, rolling_summary: str = ""):
        """Restores prior user/assistant conversation turns into Gemini chat history."""
        self._rolling_summary = str(rolling_summary or "").strip()
        gem_hist = []
        for t in (turns or []):
            role = t.get("role")
            content = str(t.get("content", "") or "").strip()
            if role in ("user", "assistant") and content:
                gem_role = "user" if role == "user" else "model"
                if gem_hist and gem_hist[-1]["role"] == gem_role:
                    gem_hist[-1]["parts"][0] = f"{gem_hist[-1]['parts'][0]}\n{content}".strip()
                else:
                    gem_hist.append({"role": gem_role, "parts": [content]})
        # Gemini requires history to end on a 'model' turn before a new user send_message
        if gem_hist and gem_hist[-1]["role"] == "user":
            gem_hist.append({"role": "model", "parts": ["Entendido, Señor."]})
        self._rebuild_chat_with_history(gem_hist)

    def append_assistant_context(self, text: str):
        """Records asynchronous J.A.R.V.I.S. completions (e.g. finished PC tasks) into Gemini chat history."""
        clean = str(text or "").strip()
        if not clean:
            return
        try:
            old_hist = list(self.chat.history) if hasattr(self, "chat") and self.chat else []
            old_hist.append({"role": "model", "parts": [f"[Ejecución autónoma completada en el sistema]: {clean}"]})
            self._rebuild_chat_with_history(old_hist)
        except Exception as ex:
            logger.debug(f"Could not append Gemini context: {ex}")

    def send_message(self, text, image_path=None):
        """Sends a text message (and optional image) and returns the text response."""
        try:
            logger.info(f"Sending message to Gemini: {text} (image: {image_path})")
            was_clarifying = self.awaiting_clarification
            self.awaiting_clarification = False
            self._tool_called_in_turn = False

            effective_text = text or ""
            if was_clarifying and effective_text:
                effective_text = (
                    f"{effective_text}\n\n"
                    "[DIRECTIVA INTERNA DE SISTEMA: En el turno anterior ya realizaste la única pregunta de aclaración "
                    "permitida y el usuario acaba de responderla. ESTÁ TERMINANTEMENTE PROHIBIDO hacer otra pregunta. "
                    "Combina la solicitud original con esta respuesta y ejecuta la acción de inmediato.]"
                )

            if image_path and os.path.exists(image_path):
                from PIL import Image
                img = Image.open(image_path)
                parts = [img]
                if effective_text:
                    parts.append(effective_text)
                else:
                    parts.append("Analiza detalladamente esta imagen de referencia.")
                response = self.chat.send_message(parts)
            else:
                response = self.chat.send_message(effective_text)

            reply = response.text or ""
            if not self._tool_called_in_turn and not was_clarifying and "?" in reply:
                self.awaiting_clarification = True
            return reply
        except Exception as e:
            logger.error(f"Error in send_message: {e}")
            raise e
