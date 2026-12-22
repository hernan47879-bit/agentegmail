"""Configuración central y persistencia local del Agente de Ventas Gmail."""

import json
import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

CA_BUNDLE_FILE = BASE_DIR / "ca_bundle.pem"
if CA_BUNDLE_FILE.exists():
    os.environ.setdefault("SSL_CERT_FILE", str(CA_BUNDLE_FILE))
    os.environ.setdefault("REQUESTS_CA_BUNDLE", str(CA_BUNDLE_FILE))

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

CREDENTIALS_FILE = BASE_DIR / "credentials.json"
TOKEN_FILE = BASE_DIR / "token.json"
STATE_FILE = BASE_DIR / "agent_state.json"
STYLE_FILE = BASE_DIR / "mi_estilo.md"

# Soporte para despliegue en Railway mediante variables de entorno (sin subir secretos a GitHub)
_creds_env = os.getenv("GOOGLE_CREDENTIALS_JSON", "").strip()
if _creds_env and not CREDENTIALS_FILE.exists():
    CREDENTIALS_FILE.write_text(_creds_env, encoding="utf-8")

_token_env = os.getenv("GOOGLE_TOKEN_JSON", "").strip()
if _token_env and not TOKEN_FILE.exists():
    TOKEN_FILE.write_text(_token_env, encoding="utf-8")

# Permisos mínimos necesarios: leer, etiquetar (sin borrar), crear/enviar solo al autorizar.
GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
]

DEFAULT_KEYWORDS = {
    "cotizar": [
        "cotizar",
        "cotizacion",
        "cotización",
        "presupuesto",
        "presupuestar",
        "pedido de precios",
        "consulta de precios",
        "rfq",
        "licitacion",
        "licitación",
    ],
    "venta_cerrada": [
        "pago aprobado",
        "ha realizado la compra",
        "confirmamos compra",
        "comprobante",
        "transferencia",
        "aceptamos",
        "venta cerrada",
    ],
    "compras": [
        "orden de compra",
        "proceso de compras",
        "oc-",
        "compras",
    ],
}

DEFAULT_STATE = {
    "label_mapping": {
        "cotizar": "",
        "venta_cerrada": "",
        "compras": "",
    },
    "keywords": DEFAULT_KEYWORDS,
    "items": [],
    "logs": [],
}


def load_state() -> dict:
    """Carga el estado persistido (mapeo de etiquetas, correos filtrados y logs)."""
    if not STATE_FILE.exists():
        return json.loads(json.dumps(DEFAULT_STATE))
    try:
        with STATE_FILE.open("r", encoding="utf-8") as f:
            data = json.load(f)
        for key, val in DEFAULT_STATE.items():
            data.setdefault(key, val)
        return data
    except Exception:
        return json.loads(json.dumps(DEFAULT_STATE))


def save_state(state: dict) -> None:
    """Guarda el estado en disco."""
    with STATE_FILE.open("w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
