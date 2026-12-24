import asyncio
import json
import logging
from urllib.parse import quote

import httpx
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

from app.config import Settings
from app.models import VacancyRecord

logger = logging.getLogger(__name__)

DISCORD_API_BASE = "https://discord.com/api/v10"
MAX_DISCORD_BUTTON_URL_LEN = 512

COLOR_PENDING_EMAIL = 0x3498DB
COLOR_PENDING_WHATSAPP = 0x25D366
COLOR_PENDING_PORTAL = 0x9B59B6
COLOR_SENT = 0x2ECC71
COLOR_DISCARDED = 0x95A5A6
COLOR_ERROR = 0xE74C3C


def verify_discord_signature(
    public_key_hex: str,
    signature_hex: str,
    timestamp: str,
    raw_body: bytes,
) -> bool:
    """Verifica la firma Ed25519 enviada por Discord en X-Signature-Ed25519."""
    if not public_key_hex or not signature_hex or not timestamp:
        return False
    try:
        verify_key = VerifyKey(bytes.fromhex(public_key_hex))
        verify_key.verify(timestamp.encode("utf-8") + raw_body, bytes.fromhex(signature_hex))
        return True
    except (BadSignatureError, ValueError):
        return False


def build_whatsapp_url(phone_digits: str, message: str) -> str:
    """Construye enlace wa.me respetando el límite de 512 caracteres de botones Link en Discord."""
    base = f"https://wa.me/{phone_digits}?text="
    text = (message or "Hola, me interesa la vacante publicada.").strip()
    encoded = quote(text, safe="")
    while len(base) + len(encoded) > MAX_DISCORD_BUTTON_URL_LEN and len(text) > 10:
        text = text[:-15].rstrip() + "..."
        encoded = quote(text, safe="")
    return base + encoded


def _email_badge(status: str) -> str:
    return {
        "verificado_tecnicamente": "🟢 Verificado técnicamente (MX + SMTP)",
        "mx_valido_buzon_sin_confirmar": "🟡 MX válido (buzón sin confirmar)",
        "invalido": "🔴 Inválido",
        "no_disponible": "⚪ No disponible",
    }.get(status, status)


def _wa_badge(status: str) -> str:
    return {
        "whatsapp_confirmado": "🟢 WhatsApp confirmado",
        "numero_movil_valido_sin_confirmar_wa": "🟡 Móvil válido (WA sin confirmar)",
        "invalido": "🔴 Inválido",
        "no_disponible": "⚪ No disponible",
    }.get(status, status)


def _url_badge(status: str) -> str:
    return {
        "accesible_activa": "🟢 Activa (HTTP 200)",
        "accesible_requiere_login": "🟡 Portal requiere sesión",
        "caido_o_cerrada": "🔴 Caído o cerrada",
        "no_verificado": "⚪ Sin verificar",
    }.get(status, status)


def build_vacancy_embed(
    vacancy: VacancyRecord,
    status_banner: str | None = None,
) -> dict:
    if vacancy.status == "sent":
        color = COLOR_SENT
    elif vacancy.status == "discarded":
        color = COLOR_DISCARDED
    elif vacancy.status == "error":
        color = COLOR_ERROR
    elif vacancy.contact_email:
        color = COLOR_PENDING_EMAIL
    elif vacancy.whatsapp_number:
        color = COLOR_PENDING_WHATSAPP
    else:
        color = COLOR_PENDING_PORTAL

    title_prefix = ""
    if vacancy.status == "sent":
        title_prefix = "[ENVIADA] "
    elif vacancy.status == "discarded":
        title_prefix = "[DESCARTADA] "
    elif vacancy.status == "error":
        title_prefix = "[ERROR] "

    company_label = vacancy.company_name or "Empresa verificada"
    embed_title = f"{title_prefix}{vacancy.job_title} — {company_label}"[:256]

    salary_text = vacancy.salary or "No especificado en la oferta"
    summary_text = vacancy.summary_3_lines
    if "salario" not in summary_text.lower() and "$" not in summary_text:
        summary_text = f"**Salario:** {salary_text}\n{summary_text}"

    recruiter_text = vacancy.recruiter_name or "No especificado en la oferta"

    if vacancy.contact_email:
        email_text = f"`{vacancy.contact_email}`\n{_email_badge(vacancy.email_verification_status)}"
    else:
        email_text = "No disponible (usar portal oficial o WhatsApp)"

    if vacancy.whatsapp_number:
        wa_link = vacancy.whatsapp_url or build_whatsapp_url(
            vacancy.whatsapp_number, vacancy.draft_message
        )
        wa_text = (
            f"`+{vacancy.whatsapp_number}` ([Abrir chat]({wa_link}))\n"
            f"{_wa_badge(vacancy.whatsapp_verification_status)}"
        )
    else:
        wa_text = "No disponible"

    links_lines = [f"• [Publicación original]({vacancy.url})"]
    if vacancy.apply_url and vacancy.apply_url != vacancy.url:
        links_lines.append(f"• [Postulación directa]({vacancy.apply_url})")
    links_lines.append(f"• Estado enlace: {_url_badge(vacancy.url_verification_status)}")

    cv_label = (
        f"`{vacancy.adapted_cv_filename}` (adaptado con App_CV)"
        if vacancy.adapted_cv_filename
        else f"`{vacancy.selected_cv}`"
    )

    draft_block = vacancy.draft_message
    if vacancy.contact_email:
        draft_block = f"**Asunto:** {vacancy.email_subject}\n{vacancy.draft_message}"

    fields = [
        {"name": "🏢 Empresa", "value": company_label[:1024], "inline": True},
        {"name": "📍 Ubicación", "value": vacancy.city[:1024], "inline": True},
        {"name": "💰 Salario", "value": salary_text[:1024], "inline": True},
        {"name": "📅 Publicación", "value": vacancy.published_date_label[:1024], "inline": True},
        {"name": "📌 Vigencia", "value": vacancy.vacancy_status_label[:1024], "inline": True},
        {"name": "🌐 Fuente", "value": vacancy.source_platform[:1024], "inline": True},
        {"name": "👤 Reclutador / RRHH", "value": recruiter_text[:1024], "inline": False},
        {"name": "📧 Correo electrónico", "value": email_text[:1024], "inline": True},
        {"name": "📱 WhatsApp", "value": wa_text[:1024], "inline": True},
        {"name": "🔗 Enlaces y verificación", "value": "\n".join(links_lines)[:1024], "inline": False},
        {"name": "📄 CV adaptado", "value": cv_label[:1024], "inline": False},
        {"name": "📝 Descripción breve", "value": summary_text[:1024], "inline": False},
        {"name": "✉️ Borrador del mensaje", "value": draft_block[:1024], "inline": False},
    ]

    if status_banner:
        fields.append(
            {"name": "✅ Estado de postulación", "value": status_banner[:1024], "inline": False}
        )

    return {
        "title": embed_title,
        "url": vacancy.url if vacancy.url.startswith("http") else None,
        "color": color,
        "fields": fields,
        "footer": {"text": f"ID: {vacancy.vacancy_id} | Fuente: {vacancy.source_platform}"},
    }


def build_vacancy_components(
    vacancy: VacancyRecord,
    disabled: bool = False,
    allow_wa_fallback: bool = True,
) -> list[dict]:
    """Construye hasta 5 botones accionables por tarjeta (respetando límite de Discord)."""
    buttons: list[dict] = []

    if vacancy.contact_email and vacancy.email_verification_status == "verificado_tecnicamente":
        buttons.append(
            {
                "type": 2,
                "style": 3,
                "label": "✅ Enviar Correo",
                "custom_id": f"send_email:{vacancy.vacancy_id}",
                "disabled": disabled,
            }
        )

    if vacancy.whatsapp_number and vacancy.whatsapp_verification_status != "invalido":
        wa_url = vacancy.whatsapp_url or build_whatsapp_url(
            vacancy.whatsapp_number, vacancy.draft_message
        )
        if len(wa_url) <= MAX_DISCORD_BUTTON_URL_LEN:
            buttons.append(
                {
                    "type": 2,
                    "style": 5,
                    "label": "💬 WhatsApp",
                    "url": wa_url,
                    "disabled": False,
                }
            )


    if not vacancy.whatsapp_number and allow_wa_fallback and len(buttons) < 3:
        buttons.append(
            {
                "type": 2,
                "style": 1,
                "label": "📱 Buscar WA",
                "custom_id": f"find_wa:{vacancy.vacancy_id}",
                "disabled": False,
            }
        )

    if len(buttons) < 4:
        buttons.append(
            {
                "type": 2,
                "style": 2,
                "label": "✔️ Enviado",
                "custom_id": f"mark_sent:{vacancy.vacancy_id}",
                "disabled": disabled,
            }
        )

    if len(buttons) < 5:
        buttons.append(
            {
                "type": 2,
                "style": 4,
                "label": "❌ Descartar",
                "custom_id": f"discard:{vacancy.vacancy_id}",
                "disabled": disabled,
            }
        )

    return [{"type": 1, "components": buttons[:5]}]


class DiscordService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def send_vacancy_card(
        self,
        vacancy: VacancyRecord,
        pdf_bytes: bytes | None = None,
        pdf_filename: str | None = None,
    ) -> str:
        """Envía el Embed con los 14 campos, botones interactivos y el PDF adaptado adjunto."""
        url = f"{DISCORD_API_BASE}/channels/{self.settings.discord_channel_id}/messages"
        headers = {"Authorization": f"Bot {self.settings.discord_bot_token}"}
        payload = {
            "embeds": [build_vacancy_embed(vacancy)],
            "components": build_vacancy_components(vacancy, disabled=False),
        }

        async with httpx.AsyncClient(timeout=20.0) as client:
            for _ in range(4):
                if pdf_bytes and pdf_filename:
                    resp = await client.post(
                        url,
                        headers=headers,
                        data={"payload_json": json.dumps(payload)},
                        files={"files[0]": (pdf_filename, pdf_bytes, "application/pdf")},
                    )
                else:
                    resp = await client.post(
                        url,
                        headers={**headers, "Content-Type": "application/json"},
                        json=payload,
                    )

                if resp.status_code == 429:
                    retry_after = float(resp.json().get("retry_after", 1.5))
                    await asyncio.sleep(min(retry_after + 0.3, 10.0))
                    continue

                resp.raise_for_status()
                data = resp.json()
                await asyncio.sleep(0.8)
                return data["id"]

            resp.raise_for_status()
            return ""
