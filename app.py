"""Servidor FastAPI con CORS, sincronización completa de Inbox Gmail y Panel Web."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import logging
import os
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import ai_agent
import db
import gmail_client
from config import BASE_DIR, STYLE_FILE, load_state, save_state

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("gmail_agent")

db.init_db()

app = FastAPI(title="Agente de Ventas Gmail")

cors_origins_env = os.getenv("CORS_ORIGINS", "*").strip()
cors_origins = (
    ["*"]
    if cors_origins_env == "*"
    else [o.strip() for o in cors_origins_env.split(",") if o.strip()]
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _now_str() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _add_log(state: dict, text: str) -> None:
    state["logs"].insert(0, {"time": _now_str(), "text": text})
    state["logs"] = state["logs"][:150]


class LabelMappingPayload(BaseModel):
    cotizar: str = ""
    venta_cerrada: str = ""
    compras: str = ""


class KeywordsPayload(BaseModel):
    cotizar: list[str]
    venta_cerrada: list[str]
    compras: list[str]


class AuthorizePayload(BaseModel):
    draft_reply: str


@app.get("/")
def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


# ==============================================================================
# API LIMPIA PARA PANEL DE CONTROL DESACOPLADO (GitHub + Railway)
# ==============================================================================


@app.get("/api/emails/health")
def emails_health():
    """Verifica que el token OAuth de Gmail esté activo y cuándo fue la última sincronización."""
    conn = gmail_client.get_connection_status()
    return {
        "ok": conn["connected"] and conn["token_valid"],
        "has_credentials_file": conn["has_credentials_file"],
        "connected": conn["connected"],
        "token_valid": conn["token_valid"],
        "connected_email": conn["connected_email"],
        "error": conn["error"],
        "last_sync_at": db.get_sync_meta("last_sync_at"),
        "last_sync_summary": db.get_sync_meta("last_sync_summary"),
        "total_en_db": db.count_emails(),
    }


@app.get("/api/emails")
def list_emails(
    search: str = Query(default="", description="Texto a buscar en remitente, asunto o cuerpo"),
    is_read: Optional[bool] = Query(default=None, description="Filtrar por leídos/no leídos"),
    category: str = Query(default="", description="Primary, Social, Promotions, Updates, Forums"),
    sales_category: str = Query(default="", description="COTIZAR, VENTA_CERRADA, COMPRAS"),
    page: Optional[int] = Query(default=None, ge=1),
    limit: Optional[int] = Query(default=None, ge=1, le=500),
):
    """Devuelve TODOS los emails sincronizados ordenados por fecha DESC (con filtros opcionales)."""
    result = db.query_emails(
        search=search,
        is_read=is_read,
        category=category,
        sales_category=sales_category,
        page=page,
        limit=limit,
    )
    return {
        "total": result["total"],
        "page": page,
        "limit": limit,
        "emails": result["emails"],
    }


@app.post("/api/emails/sync")
def sync_inbox(
    max_total: Optional[int] = Query(
        default=None, ge=1, description="Opcional: limitar cantidad máxima; por defecto trae TODO el Inbox"
    ),
    include_spam_trash: bool = Query(default=False),
    auto_draft: bool = Query(default=False, description="Generar borradores IA para los prioritarios"),
):
    """Sincroniza toda la Bandeja de Entrada (q='in:inbox', labelIds=['INBOX']) sin exclusiones."""
    try:
        service = gmail_client.build_service(interactive=False)
    except Exception as exc:
        logger.error("[SYNC_AUTH_ERROR] %s", exc)
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    if not service:
        raise HTTPException(status_code=401, detail="Gmail no conectado todavía.")

    state = load_state()
    mapping = state["label_mapping"]
    keywords = state["keywords"]
    user_labels = {lbl["id"]: lbl["name"] for lbl in gmail_client.list_user_labels(service)}

    sync_res = gmail_client.fetch_all_inbox_messages(
        service,
        max_total=max_total,
        include_spam_trash=include_spam_trash,
    )
    raw_messages = sync_res["messages"]
    total_en_inbox = sync_res["total_en_inbox"]
    errores = sync_res["errores"]

    # Enriquecer con prioridad por palabras clave SIN excluir ningún correo
    for msg in raw_messages:
        kw_res = ai_agent.classify_by_keywords(msg, keywords)
        cat = kw_res["category"]
        if cat != "IGNORAR":
            target_key = {
                "COTIZAR": "cotizar",
                "VENTA_CERRADA": "venta_cerrada",
                "COMPRAS": "compras",
            }[cat]
            label_id = mapping.get(target_key, "")
            label_name = user_labels.get(label_id, cat)
            msg["sales_category"] = cat
            msg["sales_priority"] = kw_res["priority"]
            msg["sales_reason"] = kw_res["reason"]
            msg["sales_label_id"] = label_id
            msg["sales_label_name"] = label_name
            msg["draft_status"] = "pendiente"
            if label_id and label_id not in msg.get("label_ids", []):
                try:
                    gmail_client.apply_label(service, msg["id"], label_id)
                except Exception as lbl_exc:
                    logger.warning("[LABEL_ERROR] id=%s err=%s", msg["id"], lbl_exc)
        else:
            msg["sales_category"] = ""
            msg["sales_priority"] = 9
            msg["sales_reason"] = ""
            msg["sales_label_id"] = ""
            msg["sales_label_name"] = ""
            msg["draft_status"] = "none"

    if auto_draft:
        style_guide = ai_agent.load_style_guide()
        to_draft = [m for m in raw_messages if m["sales_category"] == "COTIZAR"]

        def _draft(m):
            m["draft_reply"] = ai_agent.draft_reply_only(m, m["sales_category"], style_guide)
            return m

        if to_draft:
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(_draft, to_draft))

    upsert_res = db.upsert_emails(raw_messages)
    total_db = db.count_emails()
    summary = {
        "total_en_inbox": total_en_inbox,
        "nuevos_agregados": upsert_res["nuevos_agregados"],
        "actualizados": upsert_res["actualizados"],
        "errores": errores,
    }
    now_iso = datetime.now(timezone.utc).isoformat()
    db.set_sync_meta("last_sync_at", now_iso)
    db.set_sync_meta("last_sync_summary", summary)

    logger.info(
        "[SYNC] Encontrados en Gmail Inbox: %d | Nuevos: %d | Actualizados: %d | Errores: %d | Total en DB: %d",
        total_en_inbox,
        upsert_res["nuevos_agregados"],
        upsert_res["actualizados"],
        errores,
        total_db,
    )
    _add_log(
        state,
        f"Sincronización completa: {total_en_inbox} en Inbox · {upsert_res['nuevos_agregados']} nuevos · {upsert_res['actualizados']} actualizados · {errores} errores.",
    )
    save_state(state)
    return summary


# ==============================================================================
# ENDPOINTS DEL PANEL WEB LOCAL (OAuth, Etiquetas, Estilo, Borradores)
# ==============================================================================


@app.get("/api/status")
def get_status():
    state = load_state()
    conn = gmail_client.get_connection_status()
    all_emails = db.query_emails()["emails"]
    return {
        "connection": conn,
        "has_style_guide": STYLE_FILE.exists(),
        "label_mapping": state["label_mapping"],
        "keywords": state["keywords"],
        "last_sync_at": db.get_sync_meta("last_sync_at"),
        "last_sync_summary": db.get_sync_meta("last_sync_summary"),
        "total_en_db": len(all_emails),
        "items": all_emails,
        "logs": state["logs"],
    }


@app.post("/api/connect")
def connect_gmail(request: Request):
    try:
        redirect_uri = str(request.base_url).rstrip("/") + "/api/oauth/callback"
        auth_url, _ = gmail_client.create_auth_url(redirect_uri=redirect_uri)
        return {"auth_url": auth_url}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error al iniciar OAuth: {exc}") from exc


@app.get("/api/oauth/callback")
def oauth_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if error:
        return RedirectResponse(url=f"/?oauth_error={error}")
    if not code:
        return RedirectResponse(url="/?oauth_error=missing_code")
    try:
        redirect_uri = str(request.base_url).rstrip("/") + "/api/oauth/callback"
        email_addr = gmail_client.finish_oauth_callback(
            code=code, redirect_uri=redirect_uri, state=state
        )
        app_state = load_state()
        _add_log(app_state, f"Conectado a Gmail: {email_addr}")
        save_state(app_state)
        return RedirectResponse(url="/")
    except Exception as exc:
        return RedirectResponse(url=f"/?oauth_error={exc}")


@app.get("/api/labels")
def get_labels():
    service = gmail_client.build_service(interactive=False)
    if not service:
        raise HTTPException(status_code=401, detail="Gmail no conectado todavía.")
    labels = gmail_client.list_user_labels(service)
    return {"labels": labels}


@app.post("/api/labels/mapping")
def save_label_mapping(payload: LabelMappingPayload):
    state = load_state()
    state["label_mapping"] = payload.model_dump()
    _add_log(state, "Configuración de etiquetas existentes guardada.")
    save_state(state)
    return {"ok": True, "label_mapping": state["label_mapping"]}


@app.post("/api/keywords")
def save_keywords(payload: KeywordsPayload):
    state = load_state()
    state["keywords"] = {
        "cotizar": [w.strip().lower() for w in payload.cotizar if w.strip()],
        "venta_cerrada": [w.strip().lower() for w in payload.venta_cerrada if w.strip()],
        "compras": [w.strip().lower() for w in payload.compras if w.strip()],
    }
    _add_log(state, "Palabras clave de filtrado actualizadas.")
    save_state(state)
    return {"ok": True, "keywords": state["keywords"]}


@app.get("/api/style")
def get_style():
    return {
        "exists": STYLE_FILE.exists(),
        "content": ai_agent.load_style_guide(),
    }


@app.post("/api/style/analyze")
def analyze_style():
    service = gmail_client.build_service(interactive=False)
    if not service:
        raise HTTPException(status_code=401, detail="Conectá Gmail primero.")
    sent = gmail_client.fetch_messages(service, query="in:sent", max_results=20)
    if not sent:
        raise HTTPException(status_code=404, detail="No hay correos en Enviados para analizar.")
    style_text = ai_agent.analyze_writing_style(sent)
    state = load_state()
    _add_log(state, f"Estilo analizado sobre {len(sent)} correos de Enviados (mi_estilo.md actualizado).")
    save_state(state)
    return {"ok": True, "analyzed_count": len(sent), "content": style_text}


@app.post("/api/scan")
def scan_compat(max_results: Optional[int] = None):
    """Alias compatible que ejecuta la sincronización completa del Inbox."""
    return sync_inbox(max_total=max_results, auto_draft=False)


@app.post("/api/items/{message_id}/draft")
def generate_draft(message_id: str):
    email = db.get_email_by_id(message_id)
    if not email:
        raise HTTPException(status_code=404, detail="Correo no encontrado.")
    style_guide = ai_agent.load_style_guide()
    cat = email.get("sales_category") or "COTIZAR"
    draft = ai_agent.draft_reply_only(email, cat, style_guide)
    db.update_email_draft(message_id, draft, "pendiente")
    return {"ok": True, "draft_reply": draft}


@app.post("/api/items/{message_id}/authorize")
def authorize_and_send(message_id: str, payload: AuthorizePayload):
    service = gmail_client.build_service(interactive=False)
    if not service:
        raise HTTPException(status_code=401, detail="Gmail no conectado.")

    item = db.get_email_by_id(message_id)
    if not item:
        raise HTTPException(status_code=404, detail="Correo no encontrado en la base de datos.")

    gmail_client.send_reply(
        service=service,
        to_email=item["from_email"],
        subject=item["subject"],
        body_text=payload.draft_reply,
        thread_id=item.get("threadId", ""),
        in_reply_to=item.get("message_id_header", ""),
    )
    db.update_email_draft(message_id, payload.draft_reply, "enviado")
    state = load_state()
    _add_log(
        state,
        f"AUTORIZADO POR USUARIO → Respuesta enviada a {item['from_name']}.",
    )
    save_state(state)
    return {"ok": True}


@app.post("/api/items/{message_id}/discard")
def discard_draft(message_id: str):
    item = db.get_email_by_id(message_id)
    if not item:
        raise HTTPException(status_code=404, detail="Correo no encontrado.")
    db.update_email_draft(message_id, "", "descartado")
    state = load_state()
    _add_log(
        state,
        f"Borrador descartado para {item['from_name']}. Correo conservado en Recibidos.",
    )
    save_state(state)
    return {"ok": True}
