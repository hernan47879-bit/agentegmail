"""Cliente completo para Gmail API: sincronización sin exclusiones, paginación total y refresh OAuth."""

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parseaddr
from email.message import EmailMessage
import logging
from typing import Any

import httplib2
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_httplib2 import AuthorizedHttp
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from config import CA_BUNDLE_FILE, CREDENTIALS_FILE, GMAIL_SCOPES, TOKEN_FILE

logger = logging.getLogger("gmail_agent")

_pending_flows: dict[str, InstalledAppFlow] = {}

CATEGORY_MAP = {
    "CATEGORY_PERSONAL": "Primary",
    "CATEGORY_SOCIAL": "Social",
    "CATEGORY_PROMOTIONS": "Promotions",
    "CATEGORY_UPDATES": "Updates",
    "CATEGORY_FORUMS": "Forums",
}


def get_credentials(interactive: bool = False) -> Credentials | None:
    """Obtiene credenciales OAuth válidas y renueva automáticamente con refresh_token al expirar."""
    creds = None
    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), GMAIL_SCOPES)

    if creds and creds.valid:
        return creds

    if creds and creds.expired:
        if not creds.refresh_token:
            raise RuntimeError(
                "El access_token expiró y no hay refresh_token. Reconectá la cuenta Gmail."
            )
        logger.info("[OAUTH] access_token expirado; renovando automáticamente con refresh_token...")
        creds.refresh(Request())
        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
        logger.info("[OAUTH] Token renovado correctamente.")
        return creds

    if not interactive:
        return None

    if not CREDENTIALS_FILE.exists():
        raise FileNotFoundError(
            "Falta el archivo credentials.json en la carpeta del proyecto."
        )

    flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), GMAIL_SCOPES)
    creds = flow.run_local_server(port=0)
    TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    return creds


def create_auth_url(redirect_uri: str) -> tuple[str, str]:
    """Genera la URL de autorización OAuth para redirigir dentro del mismo navegador."""
    if not CREDENTIALS_FILE.exists():
        raise FileNotFoundError(
            "Falta el archivo credentials.json en la carpeta del proyecto."
        )
    flow = InstalledAppFlow.from_client_secrets_file(
        str(CREDENTIALS_FILE), GMAIL_SCOPES, redirect_uri=redirect_uri
    )
    auth_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="select_account consent",
    )
    _pending_flows[state] = flow
    return auth_url, state


def finish_oauth_callback(code: str, redirect_uri: str, state: str = "") -> str:
    """Intercambia el código OAuth por token.json y devuelve el email conectado."""
    flow = _pending_flows.pop(state, None)
    if flow is None:
        flow = InstalledAppFlow.from_client_secrets_file(
            str(CREDENTIALS_FILE), GMAIL_SCOPES, redirect_uri=redirect_uri
        )
    flow.fetch_token(code=code)
    creds = flow.credentials
    TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    service = _build_service_from_creds(creds)
    profile = service.users().getProfile(userId="me").execute()
    return profile.get("emailAddress", "")


def _build_service_from_creds(creds: Credentials):
    if CA_BUNDLE_FILE.exists():
        http_client = AuthorizedHttp(creds, http=httplib2.Http(ca_certs=str(CA_BUNDLE_FILE)))
        return build("gmail", "v1", http=http_client, cache_discovery=False)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def build_service(interactive: bool = False):
    """Construye el cliente de Gmail API si hay credenciales válidas."""
    creds = get_credentials(interactive=interactive)
    if not creds:
        return None
    return _build_service_from_creds(creds)


def get_connection_status() -> dict[str, Any]:
    """Verifica el estado del token OAuth y perfil conectado."""
    has_credentials_file = CREDENTIALS_FILE.exists()
    service = None
    connected_email = ""
    error = ""
    token_valid = False

    if has_credentials_file:
        try:
            service = build_service(interactive=False)
            if service:
                profile = service.users().getProfile(userId="me").execute()
                connected_email = profile.get("emailAddress", "")
                token_valid = bool(connected_email)
        except Exception as exc:
            error = str(exc)
            logger.error("[OAUTH] Error verificando estado de token: %s", exc)

    return {
        "has_credentials_file": has_credentials_file,
        "connected": bool(service and connected_email),
        "token_valid": token_valid,
        "connected_email": connected_email,
        "error": error,
    }


def list_all_labels(service) -> list[dict[str, str]]:
    """Lista todas las etiquetas (sistema y usuario) de Gmail."""
    resp = service.users().labels().list(userId="me").execute()
    return resp.get("labels", [])


def list_user_labels(service) -> list[dict[str, str]]:
    """Lista las etiquetas creadas por el usuario en Gmail."""
    labels = list_all_labels(service)
    user_labels = [
        {"id": lbl["id"], "name": lbl["name"]}
        for lbl in labels
        if lbl.get("type") == "user"
    ]
    return sorted(user_labels, key=lambda x: x["name"].lower())


def _decode_base64url(data: str) -> str:
    if not data:
        return ""
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


def _extract_parts_and_attachments(
    payload: dict[str, Any],
    text_parts: list[str],
    html_parts: list[str],
    attachments: list[dict[str, Any]],
) -> None:
    """Recorre recursivamente multipart/alternative, multipart/mixed, etc."""
    if not payload:
        return

    mime_type = (payload.get("mimeType") or "").lower()
    filename = payload.get("filename") or ""
    body = payload.get("body") or {}
    data = body.get("data")

    if filename:
        attachments.append(
            {
                "filename": filename,
                "mimeType": mime_type or "application/octet-stream",
                "size": int(body.get("size") or 0),
            }
        )
    elif data:
        decoded = _decode_base64url(data).strip()
        if mime_type == "text/plain" and decoded:
            text_parts.append(decoded)
        elif mime_type == "text/html" and decoded:
            html_parts.append(decoded)
        elif not mime_type.startswith("multipart/") and decoded and not text_parts:
            text_parts.append(decoded)

    for part in payload.get("parts") or []:
        _extract_parts_and_attachments(part, text_parts, html_parts, attachments)


def _headers_map(headers: list[dict[str, str]]) -> dict[str, str]:
    return {h["name"].lower(): h["value"] for h in headers}


def _detect_category(label_ids: list[str]) -> str:
    for lid in label_ids:
        if lid in CATEGORY_MAP:
            return CATEGORY_MAP[lid]
    return ""


def _internal_date_to_iso(internal_date_raw: Any) -> tuple[str, int]:
    try:
        ms = int(internal_date_raw or 0)
        if ms > 0:
            iso = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat()
            return iso, ms
    except Exception:
        pass
    return "", 0


def _parse_gmail_message(
    msg: dict[str, Any], label_name_by_id: dict[str, str]
) -> dict[str, Any]:
    """Extrae todos los campos de un mensaje Gmail con fallback seguro ante errores."""
    msg_id = msg.get("id", "")
    thread_id = msg.get("threadId", "")
    label_ids = msg.get("labelIds", []) or []
    payload = msg.get("payload") or {}
    headers = _headers_map(payload.get("headers") or [])

    from_raw = headers.get("from", "")
    from_name, from_email = parseaddr(from_raw)
    to_raw = headers.get("to", "")
    subject = headers.get("subject", "(Sin asunto)") or "(Sin asunto)"
    snippet = msg.get("snippet", "")
    date_iso, internal_ms = _internal_date_to_iso(msg.get("internalDate"))
    if not date_iso:
        date_iso = headers.get("date", "")

    is_read = "UNREAD" not in label_ids
    category = _detect_category(label_ids)
    labels_human = [label_name_by_id.get(lid, lid) for lid in label_ids]

    body_text = ""
    body_html = ""
    attachments: list[dict[str, Any]] = []
    parse_error = ""

    try:
        text_parts: list[str] = []
        html_parts: list[str] = []
        _extract_parts_and_attachments(payload, text_parts, html_parts, attachments)
        body_text = "\n\n".join(text_parts).strip() or snippet
        body_html = "\n".join(html_parts).strip()
    except Exception as exc:
        parse_error = str(exc)
        body_text = snippet
        logger.warning("[GMAIL_PARSE_ERROR] id=%s subject=%r err=%s", msg_id, subject, exc)

    return {
        "id": msg_id,
        "threadId": thread_id,
        "from": from_raw,
        "from_name": from_name or from_email or from_raw,
        "from_email": from_email,
        "to": to_raw,
        "subject": subject,
        "snippet": snippet,
        "body_text": body_text,
        "body_html": body_html,
        "date": date_iso,
        "internal_date_ms": internal_ms,
        "is_read": is_read,
        "label_ids": label_ids,
        "labels": labels_human,
        "category": category,
        "attachments": attachments,
        "message_id_header": headers.get("message-id", ""),
        "parse_error": parse_error,
    }


def _fetch_single_message_safe(
    creds: Credentials, msg_id: str, label_name_by_id: dict[str, str]
) -> tuple[dict[str, Any] | None, bool]:
    """Descarga y parsea un mensaje individual con fallback a metadata si format='full' falla."""
    svc = _build_service_from_creds(creds)
    try:
        msg = svc.users().messages().get(userId="me", id=msg_id, format="full").execute()
        parsed = _parse_gmail_message(msg, label_name_by_id)
        return parsed, bool(parsed.get("parse_error"))
    except Exception as full_exc:
        logger.error("[GMAIL_FETCH_ERROR] id=%s full_err=%s — intentando metadata", msg_id, full_exc)
        try:
            msg_meta = (
                svc.users()
                .messages()
                .get(
                    userId="me",
                    id=msg_id,
                    format="metadata",
                    metadataHeaders=["From", "To", "Subject", "Date", "Message-ID"],
                )
                .execute()
            )
            parsed = _parse_gmail_message(msg_meta, label_name_by_id)
            parsed["parse_error"] = str(full_exc)
            return parsed, True
        except Exception as meta_exc:
            logger.error("[GMAIL_FATAL_MSG] id=%s meta_err=%s", msg_id, meta_exc)
            return None, True


def fetch_all_inbox_messages(
    service,
    max_total: int | None = None,
    include_spam_trash: bool = False,
) -> dict[str, Any]:
    """
    Sincroniza TODA la Bandeja de Entrada sin exclusiones:
    - q='in:inbox' y labelIds=['INBOX']
    - Incluye leídos, no leídos y todas las pestañas (Primary, Social, Promotions, Updates, Forums)
    - Paginación completa con nextPageToken y maxResults=100
    """
    creds = get_credentials(interactive=False)
    if not creds:
        raise RuntimeError("No hay credenciales válidas de Gmail.")

    all_labels = list_all_labels(service)
    label_name_by_id = {lbl["id"]: lbl["name"] for lbl in all_labels}

    msg_refs: list[dict[str, str]] = []
    page_token: str | None = None
    page_num = 0

    while True:
        page_num += 1
        page_size = 100
        if max_total is not None and max_total > 0:
            remaining = max_total - len(msg_refs)
            if remaining <= 0:
                break
            page_size = min(100, remaining)

        kwargs: dict[str, Any] = {
            "userId": "me",
            "q": "in:inbox",
            "labelIds": ["INBOX"],
            "maxResults": page_size,
            "includeSpamTrash": include_spam_trash,
        }
        if page_token:
            kwargs["pageToken"] = page_token

        resp = service.users().messages().list(**kwargs).execute()
        batch = resp.get("messages", []) or []
        msg_refs.extend(batch)
        logger.info(
            "[GMAIL_LIST] Página %d: %d mensajes (acumulado: %d)",
            page_num,
            len(batch),
            len(msg_refs),
        )

        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    if max_total is not None and max_total > 0:
        msg_refs = msg_refs[:max_total]

    if not msg_refs:
        return {"total_en_inbox": 0, "messages": [], "errores": 0}

    messages: list[dict[str, Any]] = []
    errors = 0

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(
                lambda r: _fetch_single_message_safe(creds, r["id"], label_name_by_id),
                msg_refs,
            )
        )

    for parsed, had_error in results:
        if had_error:
            errors += 1
        if parsed is not None:
            messages.append(parsed)

    return {
        "total_en_inbox": len(msg_refs),
        "messages": messages,
        "errores": errors,
    }


def fetch_messages(service, query: str, max_results: int = 25) -> list[dict[str, Any]]:
    """Lee mensajes según búsqueda puntual (ej. in:sent para analizar estilo)."""
    creds = get_credentials(interactive=False)
    if not creds:
        return []
    label_name_by_id = {lbl["id"]: lbl["name"] for lbl in list_all_labels(service)}
    resp = (
        service.users()
        .messages()
        .list(userId="me", q=query, maxResults=min(100, max_results))
        .execute()
    )
    msg_refs = resp.get("messages", []) or []
    if not msg_refs:
        return []

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(
            pool.map(
                lambda r: _fetch_single_message_safe(creds, r["id"], label_name_by_id),
                msg_refs,
            )
        )
    return [parsed for parsed, _ in results if parsed is not None]


def apply_label(service, message_id: str, label_id: str) -> None:
    """Agrega una etiqueta existente sin quitar INBOX ni UNREAD y sin borrar nada."""
    if not label_id:
        return
    service.users().messages().modify(
        userId="me",
        id=message_id,
        body={"addLabelIds": [label_id]},
    ).execute()


def send_reply(
    service,
    to_email: str,
    subject: str,
    body_text: str,
    thread_id: str = "",
    in_reply_to: str = "",
) -> dict[str, Any]:
    """Envía una respuesta en el mismo hilo SOLO cuando el usuario lo autoriza."""
    msg = EmailMessage()
    msg["To"] = to_email
    msg["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(body_text)

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
    payload: dict[str, Any] = {"raw": raw}
    if thread_id:
        payload["threadId"] = thread_id

    return service.users().messages().send(userId="me", body=payload).execute()
