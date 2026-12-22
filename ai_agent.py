"""Módulo de IA (Gemini) para analizar tu estilo en Enviados, clasificar mails y redactar borradores."""

import json
from typing import Any

from google import genai
from google.genai import types

from config import GEMINI_API_KEY, GEMINI_MODEL, STYLE_FILE


def _get_client() -> genai.Client:
    if not GEMINI_API_KEY:
        raise ValueError("Falta GEMINI_API_KEY en el archivo .env")
    return genai.Client(api_key=GEMINI_API_KEY)


FALLBACK_MODELS = [
    GEMINI_MODEL,
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-3-flash-preview",
]


def _generate_with_fallback(contents: str, config: types.GenerateContentConfig | None = None):
    """Llama a Gemini probando modelos de respaldo si alguno tiene alta demanda (503) o 404."""
    client = _get_client()
    last_err = None
    seen = []
    for model_name in FALLBACK_MODELS:
        if model_name in seen:
            continue
        seen.append(model_name)
        try:
            return client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
        except Exception as exc:
            last_err = exc
            msg = str(exc)
            if "503" in msg or "404" in msg or "429" in msg or "UNAVAILABLE" in msg:
                continue
            raise
    raise last_err


def load_style_guide() -> str:
    """Lee el perfil de estilo guardado si existe."""
    if STYLE_FILE.exists():
        return STYLE_FILE.read_text(encoding="utf-8")
    return (
        "Tono comercial cordial, profesional y cercano en español rioplatense (uso de 'vos'). "
        "Respuestas claras, directas y enfocadas en resolver rápido la consulta."
    )


def analyze_writing_style(sent_messages: list[dict[str, Any]]) -> str:
    """Analiza correos enviados por el usuario y genera mi_estilo.md."""
    if not sent_messages:
        raise ValueError("No se encontraron correos enviados para analizar.")

    samples = []
    for idx, msg in enumerate(sent_messages[:25], start=1):
        samples.append(
            f"--- EJEMPLO {idx} ---\n"
            f"Asunto: {msg.get('subject', '')}\n"
            f"Cuerpo:\n{(msg.get('body_text') or msg.get('body', ''))[:900]}"
        )
    joined = "\n\n".join(samples)

    prompt = (
        "Analizá estos correos ENVIADOS reales de una cuenta comercial y armá una guía práctica "
        "en Markdown para imitar exactamente la forma de escribir del usuario.\n\n"
        "Incluí:\n"
        "1. Saludo habitual y forma de dirigirse al cliente (vos/usted, cercanía).\n"
        "2. Tono y vocabulario frecuente (frases típicas).\n"
        "3. Estructura de respuesta para cotizaciones/presupuestos, ventas cerradas y compras.\n"
        "4. Cierre y firma habitual.\n"
        "5. 3 ejemplos cortos reales representativos.\n\n"
        f"CORREOS ENVIADOS:\n{joined}"
    )

    response = _generate_with_fallback(prompt)
    style_text = (response.text or "").strip()
    STYLE_FILE.write_text(style_text, encoding="utf-8")
    return style_text


def classify_by_keywords(
    email: dict[str, Any], keywords: dict[str, list[str]]
) -> dict[str, Any]:
    """Clasificación instantánea por palabras clave (prioriza COTIZAR primero)."""
    haystack = (
        f"{email.get('subject', '')}\n{email.get('snippet', '')}\n{email.get('body_text') or email.get('body', '')}"
    ).lower()

    checks = [
        ("COTIZAR", 1, keywords.get("cotizar", [])),
        ("VENTA_CERRADA", 2, keywords.get("venta_cerrada", [])),
        ("COMPRAS", 3, keywords.get("compras", [])),
    ]
    for category, priority, kw_list in checks:
        for kw in kw_list:
            kw_clean = kw.strip().lower()
            if kw_clean and kw_clean in haystack:
                return {
                    "category": category,
                    "priority": priority,
                    "matched_keyword": kw_clean,
                    "reason": f"Coincidencia por palabra clave '{kw_clean}' → Prioridad {priority}.",
                }
    return {
        "category": "IGNORAR",
        "priority": 9,
        "matched_keyword": "",
        "reason": "Sin coincidencia con tus palabras clave.",
    }


def draft_reply_only(email: dict[str, Any], category: str, style_guide: str) -> str:
    """Redacta un borrador imitando tu estilo; si la IA falla, devuelve una plantilla base."""
    prompt = (
        "Sos el asistente comercial de una casilla de Gmail.\n"
        f"Categoría del correo: {category}.\n"
        "Redactá ÚNICAMENTE el texto de respuesta (sin asunto, sin explicaciones) "
        "imitando EXACTAMENTE el estilo del usuario.\n\n"
        f"PERFIL DE ESTILO DEL USUARIO:\n{style_guide}\n\n"
        "CORREO RECIBIDO:\n"
        f"De: {email.get('from_name', '')}\n"
        f"Asunto: {email.get('subject', '')}\n"
        f"Mensaje:\n{(email.get('body_text') or email.get('body', ''))[:2000]}"
    )
    try:
        response = _generate_with_fallback(prompt)
        text = (response.text or "").strip()
        if text:
            return text
    except Exception:
        pass

    name = (email.get("from_name", "") or "").split(" ")[0]
    saludo = f"Hola {name}," if name else "Hola,"
    if category == "COTIZAR":
        return f"{saludo}\n\nMuchas gracias por tu consulta. Ya recibimos tu pedido de cotización y lo estamos preparando para enviarte el presupuesto a la brevedad.\n\nSaludos,"
    if category == "VENTA_CERRADA":
        return f"{saludo}\n\n¡Muchas gracias! Recibimos tu confirmación y ya estamos procesando el pedido.\n\nSaludos,"
    return f"{saludo}\n\nMuchas gracias por tu mensaje. Ya lo estamos revisando y te respondemos a la brevedad.\n\nSaludos,"


def classify_and_draft(email: dict[str, Any], style_guide: str) -> dict[str, Any]:
    """Clasifica un correo entrante y redacta un borrador si es importante."""
    prompt = (
        "Sos el asistente comercial de una casilla de Gmail que funciona como canal de ventas.\n"
        "Tu tarea es clasificar el correo y, si es importante, redactar un borrador de respuesta "
        "imitando EXACTAMENTE el estilo del usuario.\n\n"
        "Categorías válidas:\n"
        "- COTIZAR: solicitud de presupuesto, cotización, precios o disponibilidad (PRIORIDAD 1).\n"
        "- VENTA_CERRADA: cliente que confirma compra, aprueba presupuesto o envía comprobante de pago (PRIORIDAD 2).\n"
        "- COMPRAS: órdenes de compra, proveedores o abastecimiento interno (PRIORIDAD 3).\n"
        "- IGNORAR: newsletters, promociones, notificaciones automáticas, spam o mails que no requieren acción comercial.\n\n"
        f"PERFIL DE ESTILO DEL USUARIO:\n{style_guide}\n\n"
        "CORREO A ANALIZAR:\n"
        f"De: {email.get('from_name', '')} <{email.get('from_email', '')}>\n"
        f"Asunto: {email.get('subject', '')}\n"
        f"Mensaje:\n{email.get('body', '')[:2500]}\n\n"
        "Devolvé ÚNICAMENTE un JSON válido con estas claves:\n"
        '{"category": "COTIZAR|VENTA_CERRADA|COMPRAS|IGNORAR", '
        '"priority": 1, '
        '"reason": "explicación breve de 1 oración", '
        '"draft_reply": "texto del borrador listo para enviar (vacío si es IGNORAR)"}'
    )

    response = _generate_with_fallback(
        prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
        ),
    )

    raw = (response.text or "{}").strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = {
            "category": "IGNORAR",
            "priority": 9,
            "reason": "No se pudo interpretar la respuesta de IA.",
            "draft_reply": "",
        }

    category = data.get("category", "IGNORAR")
    if category not in {"COTIZAR", "VENTA_CERRADA", "COMPRAS", "IGNORAR"}:
        category = "IGNORAR"

    priority_map = {"COTIZAR": 1, "VENTA_CERRADA": 2, "COMPRAS": 3, "IGNORAR": 9}
    return {
        "category": category,
        "priority": priority_map[category],
        "reason": data.get("reason", ""),
        "draft_reply": data.get("draft_reply", ""),
    }
