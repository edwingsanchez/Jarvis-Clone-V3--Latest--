"""
Bóveda Encriptada de Pagos Stark (Stark Pay Vault) + Analizador de Especificidad de Compras
==========================================================================================
- Almacena localmente los datos de la tarjeta del usuario encriptados con Windows DPAPI
  (CryptProtectData vinculado exclusivamente a la cuenta de Windows del usuario actual).
- Jamás expone el número completo de tarjeta ni el CVV en prompts generales ni en logs.
- Evalúa si una orden de compra es ambigua (ej. 'compra una pizza' -> preguntar primero sin
  mover el ratón) o específica (ej. 'pide una pizza de peperoni' -> actuar de inmediato y
  pausar únicamente en el resumen del carrito para confirmar el cobro).
"""

import os
import re
import json
import base64
import ctypes
import logging
from ctypes import wintypes
from typing import Dict, Optional, Tuple

logger = logging.getLogger("payment_vault")

VAULT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "payment_vault.bin")


# ==============================================================================
# 1. ENCRIPTACIÓN NATIVA WINDOWS DPAPI (CryptProtectData / CryptUnprotectData)
# ==============================================================================
if os.name == "nt":
    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _CRYPTPROTECT_UI_FORBIDDEN = 0x01

    def _dpapi_encrypt(raw_bytes: bytes) -> bytes:
        buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
        blob_in = _DATA_BLOB(len(raw_bytes), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _DATA_BLOB()
        ok = _crypt32.CryptProtectData(
            ctypes.byref(blob_in),
            "StarkPayVault",
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        )
        if not ok:
            raise OSError("No se pudo encriptar la bóveda de pago con Windows DPAPI.")
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            _kernel32.LocalFree(blob_out.pbData)

    def _dpapi_decrypt(enc_bytes: bytes) -> bytes:
        buf = ctypes.create_string_buffer(enc_bytes, len(enc_bytes))
        blob_in = _DATA_BLOB(len(enc_bytes), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _DATA_BLOB()
        ok = _crypt32.CryptUnprotectData(
            ctypes.byref(blob_in),
            None,
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        )
        if not ok:
            raise OSError("No se pudo desencriptar la bóveda de pago con Windows DPAPI.")
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            _kernel32.LocalFree(blob_out.pbData)
else:
    def _dpapi_encrypt(raw_bytes: bytes) -> bytes:
        return base64.b64encode(raw_bytes)

    def _dpapi_decrypt(enc_bytes: bytes) -> bytes:
        return base64.b64decode(enc_bytes)


# ==============================================================================
# 2. BÓVEDA DE TARJETA Y DIRECCIÓN DE ENTREGA (StarkPaymentVault)
# ==============================================================================
class StarkPaymentVault:
    def __init__(self, vault_path: Optional[str] = None):
        self.vault_path = vault_path or VAULT_FILE

    @staticmethod
    def detect_card_brand(digits: str) -> str:
        d = re.sub(r"\D", "", digits or "")
        if not d:
            return "Tarjeta"
        if d.startswith("4"):
            return "Visa"
        if re.match(r"^(5[1-5]|2[2-7])", d):
            return "Mastercard"
        if re.match(r"^3[47]", d):
            return "American Express"
        if re.match(r"^6(?:011|5)", d):
            return "Discover"
        return "Tarjeta"

    @staticmethod
    def normalize_expiry(expiry_raw: str) -> str:
        s = re.sub(r"[^\d/]", "", str(expiry_raw or "").strip())
        if "/" in s:
            parts = [p for p in s.split("/") if p]
            if len(parts) >= 2:
                mm = parts[0].zfill(2)[:2]
                yy = parts[1][-2:].zfill(2)
                return f"{mm}/{yy}"
        digits = re.sub(r"\D", "", s)
        if len(digits) == 4:
            return f"{digits[:2]}/{digits[2:]}"
        if len(digits) == 6:
            return f"{digits[:2]}/{digits[4:]}"
        return s

    def save_card(
        self,
        cardholder_name: str,
        card_number: str,
        expiry_mm_yy: str,
        cvv: str,
        delivery_address: str = "",
        contact_phone: str = "",
    ) -> Dict[str, str]:
        digits = re.sub(r"\D", "", str(card_number or ""))
        cvv_digits = re.sub(r"\D", "", str(cvv or ""))
        norm_exp = self.normalize_expiry(expiry_mm_yy)
        holder = str(cardholder_name or "").strip()

        if len(digits) < 12 or len(digits) > 19:
            raise ValueError("El número de tarjeta debe contener entre 12 y 19 dígitos.")
        if not re.match(r"^(0[1-9]|1[0-2])/\d{2}$", norm_exp):
            raise ValueError("La fecha de vencimiento debe tener formato MM/AA (ej. 08/29).")
        if len(cvv_digits) not in (3, 4):
            raise ValueError("El código CVV/CVC debe tener 3 o 4 dígitos.")
        if not holder:
            raise ValueError("Ingresa el nombre del titular como aparece en la tarjeta.")

        payload = {
            "cardholder_name": holder,
            "card_number": digits,
            "expiry_mm_yy": norm_exp,
            "cvv": cvv_digits,
            "brand": self.detect_card_brand(digits),
            "delivery_address": str(delivery_address or "").strip(),
            "contact_phone": str(contact_phone or "").strip(),
        }
        raw_json = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        enc = _dpapi_encrypt(raw_json)
        with open(self.vault_path, "wb") as f:
            f.write(enc)
        return self.get_masked_summary()

    def load_card(self) -> Dict[str, str]:
        if not os.path.exists(self.vault_path):
            return {}
        try:
            with open(self.vault_path, "rb") as f:
                enc = f.read()
            if not enc:
                return {}
            dec = _dpapi_decrypt(enc)
            data = json.loads(dec.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception as ex:
            logger.error(f"Error leyendo bóveda encriptada StarkPay: {ex}")
            return {}

    def clear_card(self) -> bool:
        try:
            if os.path.exists(self.vault_path):
                os.remove(self.vault_path)
            return True
        except Exception as ex:
            logger.error(f"No se pudo borrar bóveda de pago: {ex}")
            return False

    def has_saved_card(self) -> bool:
        d = self.load_card()
        return bool(
            d.get("card_number")
            and len(str(d.get("card_number"))) >= 12
            and d.get("expiry_mm_yy")
            and d.get("cvv")
        )

    def get_masked_summary(self) -> Dict[str, str]:
        d = self.load_card()
        digits = str(d.get("card_number") or "")
        if len(digits) < 4:
            return {
                "has_card": False,
                "brand": "",
                "last4": "",
                "masked_number": "",
                "cardholder_name": "",
                "expiry_mm_yy": "",
                "delivery_address": str(d.get("delivery_address") or ""),
                "contact_phone": str(d.get("contact_phone") or ""),
                "display_label": "Sin método de pago registrado",
            }
        brand = d.get("brand") or self.detect_card_brand(digits)
        last4 = digits[-4:]
        holder = d.get("cardholder_name", "")
        exp = d.get("expiry_mm_yy", "")
        return {
            "has_card": True,
            "brand": brand,
            "last4": last4,
            "masked_number": f"•••• •••• •••• {last4}",
            "cardholder_name": holder,
            "expiry_mm_yy": exp,
            "delivery_address": str(d.get("delivery_address") or ""),
            "contact_phone": str(d.get("contact_phone") or ""),
            "display_label": f"{brand} terminada en •••• {last4} ({holder})",
        }

    def get_secret_field_for_checkout(self, field_name: str) -> Tuple[str, str]:
        """
        Devuelve (valor_real_a_teclear, etiqueta_redactada_para_log).
        ÚNICAMENTE debe invocarse cuando el usuario ya confirmó explícitamente el pago.
        """
        d = self.load_card()
        if not d or not d.get("card_number"):
            raise RuntimeError("No hay tarjeta guardada en Configuración -> Método de Pago.")

        f = str(field_name or "").strip().lower()
        digits = str(d.get("card_number", ""))
        last4 = digits[-4:]
        exp = str(d.get("expiry_mm_yy", ""))
        mm = exp.split("/")[0] if "/" in exp else exp[:2]
        yy = exp.split("/")[1] if "/" in exp else exp[-2:]

        if f in ("card_number", "number", "numero", "pan"):
            return digits, f"número de tarjeta (•••• {last4})"
        if f in ("cardholder_name", "holder", "name", "titular", "nombre_titular"):
            val = str(d.get("cardholder_name", ""))
            return val, f"titular ({val})"
        if f in ("expiry", "expiry_mm_yy", "vencimiento", "exp"):
            return exp, f"vencimiento ({exp})"
        if f in ("expiry_digits", "expiry_mmyy"):
            return f"{mm}{yy}", f"vencimiento ({mm}{yy})"
        if f in ("expiry_month", "month", "mes"):
            return mm, f"mes vencimiento ({mm})"
        if f in ("expiry_year", "year", "anio", "año"):
            return yy, f"año vencimiento ({yy})"
        if f in ("expiry_year_4", "year4"):
            return f"20{yy}", f"año vencimiento (20{yy})"
        if f in ("cvv", "cvc", "security_code", "codigo_seguridad"):
            return str(d.get("cvv", "")), "código CVV (•••)"
        if f in ("address", "delivery_address", "direccion", "dirección"):
            addr = str(d.get("delivery_address", ""))
            return addr, "dirección de entrega"
        if f in ("phone", "contact_phone", "telefono", "teléfono"):
            ph = str(d.get("contact_phone", ""))
            return ph, "teléfono de contacto"

        raise ValueError(f"Campo de pago desconocido: '{field_name}'")


# ==============================================================================
# 3. ANALIZADOR DE ESPECIFICIDAD DE PEDIDOS / COMPRAS
# ==============================================================================
class PurchaseSpecificityAnalyzer:
    """
    Distingue entre:
      - Orden genérica/ambigua ('compra una pizza', 'pide una hamburguesa', 'compra unos audífonos')
        -> J.A.R.V.I.S. NO debe mover un solo dedo todavía; pregunta primero por chat qué opción quiere.
      - Orden específica ('pide una pizza de peperoni', 'compra una pizza hawaiana grande',
        'compra un cable USB-C de 2 metros') -> J.A.R.V.I.S. actúa de inmediato sin preguntas previas,
        arma el carrito y pide confirmación de pago en el chat con el resumen del carrito.
    """

    GENERIC_CATEGORIES = {
        "pizza": "¿De qué especialidad o ingredientes desea la pizza (por ejemplo, pepperoni, hawaiana, mexicana o cuatro quesos) y de qué tamaño?",
        "pizzas": "¿De qué especialidad e ingredientes desea las pizzas y cuántas/de qué tamaño?",
        "hamburguesa": "¿Qué tipo de hamburguesa desea (por ejemplo, clásica con queso, doble carne, tocino o pollo) y de algún restaurante en particular?",
        "hamburguesas": "¿Qué tipo de hamburguesas desea pedir?",
        "comida": "¿Qué platillo o tipo de comida se le antoja pedir hoy, Señor?",
        "cena": "¿Qué desea pedir para cenar exactamente?",
        "desayuno": "¿Qué desea pedir de desayunar exactamente?",
        "almuerzo": "¿Qué desea pedir de almorzar exactamente?",
        "tacos": "¿De qué tipo y cuántos tacos desea pedir (ej. pastor, bistec, suadero)?",
        "sushi": "¿Qué rollo o paquete de sushi desea pedir?",
        "cafe": "¿Qué tipo de café desea (ej. americano, latte, capuchino, frío o caliente) y de qué tamaño?",
        "café": "¿Qué tipo de café desea (ej. americano, latte, capuchino, frío o caliente) y de qué tamaño?",
        "bebida": "¿Qué bebida específica desea pedir?",
        "postre": "¿Qué postre específico desea pedir?",
        "audifonos": "¿Qué modelo, marca o tipo de audífonos busca (ej. in-ear Bluetooth, diadema con cancelación de ruido) y rango de precio?",
        "audífonos": "¿Qué modelo, marca o tipo de audífonos busca (ej. in-ear Bluetooth, diadema con cancelación de ruido) y rango de precio?",
        "tenis": "¿Qué marca, modelo y talla de tenis desea comprar?",
        "zapatos": "¿Qué estilo, marca y talla de zapatos desea comprar?",
        "ropa": "¿Qué prenda específica, talla y color desea comprar?",
        "camisa": "¿Qué estilo, color y talla de camisa desea comprar?",
        "playera": "¿Qué diseño, color y talla de playera desea comprar?",
        "celular": "¿Qué marca y modelo exacto de celular desea comprar?",
        "laptop": "¿Qué marca, modelo o especificaciones de laptop desea comprar?",
        "libro": "¿Qué título o autor de libro desea comprar?",
        "regalo": "¿Qué artículo específico le gustaría comprar como regalo?",
        "algo": "¿Qué artículo o producto específico desea que compre, Señor?",
    }

    PURCHASE_VERB_RE = re.compile(
        r"\b(?:compra|comprar|c[oó]mprame|pide|pedir|p[ií]deme|ordena|ordenar|ord[eé]name|encarga|encargar|enc[aá]rgame)\b",
        flags=re.IGNORECASE,
    )

    @classmethod
    def is_purchase_intent(cls, text: str) -> bool:
        return bool(cls.PURCHASE_VERB_RE.search(str(text or "")))

    @classmethod
    def check_ambiguous_purchase(cls, user_text: str, memory_text: str = "") -> Tuple[bool, str, str]:
        """
        Retorna (es_ambigua, categoria_detectada, pregunta_sugerida).
        - 'compra una pizza' -> (True, 'pizza', '¿De qué especialidad...')
        - 'Jarvis pide una pizza de peperoni' -> (False, '', '')
        """
        raw = str(user_text or "").strip()
        if not raw or not cls.is_purchase_intent(raw):
            return False, "", ""

        low = raw.lower()
        # Si dice "mi X favorita/favorito/de siempre" y ese dato YA existe en memoria, es específico
        if re.search(r"\b(?:mi|mis)\s+\w+\s+(?:favorit[oa]s?|habitual|de\s+siempre)\b", low):
            if memory_text and any(k in memory_text.lower() for k in ("pizza", "comida", "favorit")):
                return False, "", ""

        # Limpiar saludo, vocativo "Jarvis", cortesías y frase previa al verbo de compra
        m_verb = cls.PURCHASE_VERB_RE.search(low)
        if not m_verb:
            return False, "", ""

        after_verb = low[m_verb.end():].strip(" .,;¡!¿?-")
        # Quitar pronombres indirectos iniciales ("me ", "nos ")
        after_verb = re.sub(r"^(?:me|nos)\s+", "", after_verb)
        # Quitar complementos genéricos de lugar/plataforma ("en línea", "por internet", "a domicilio", "en chrome", "en amazon", "en uber eats", "en rappi", "en didi")
        after_verb = re.sub(
            r"\s+(?:por\s+favor|porfa|ahorita|ahora\s+mismo|a\s+domicilio|por\s+internet|en\s+l[ií]nea|online|"
            r"en\s+(?:chrome|google|amazon|mercado\s*libre|uber\s*eats|rappi|didi(?:\s*food)?|domino'?s|pizza\s*hut|little\s*caesars))+\s*$",
            "",
            after_verb,
            flags=re.IGNORECASE,
        ).strip(" .,;¡!¿?-")

        # Quitar artículos indefinidos/definidos o cuantificadores simples al inicio ("una ", "un ", "unos ", "unas ", "1 ", "algún ")
        noun_phrase = re.sub(
            r"^(?:una|un|unos|unas|el|la|los|las|algun[oa]?s?|algo\s+de|\d+)\s+",
            "",
            after_verb,
            flags=re.IGNORECASE,
        ).strip(" .,;¡!¿?-")

        # Quitar "por favor" residual
        noun_phrase = re.sub(r"\b(?:por\s+favor|porfa|jarvis|señor)\b", "", noun_phrase).strip(" .,;¡!¿?-")

        # Si lo único que queda tras quitar verbo + artículo + tienda es exactamente un sustantivo genérico sin variedad/detalle -> ¡AMBIGUA!
        if noun_phrase in cls.GENERIC_CATEGORIES:
            return True, noun_phrase, cls.GENERIC_CATEGORIES[noun_phrase]

        return False, "", ""
