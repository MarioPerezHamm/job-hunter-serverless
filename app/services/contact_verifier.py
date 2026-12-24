import asyncio
import logging
import re
import smtplib
from urllib.parse import quote, urlparse

import dns.exception
import dns.resolver
import httpx

logger = logging.getLogger(__name__)

EMAIL_STRICT_REGEX = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")

ALLOWED_EMAIL_DOMAINS = {"gmail.com"}

INVALID_DOMAINS = {
    "example.com",
    "example.org",
    "test.com",
    "correo.com",
    "email.com",
    "empresa.com",
    "tudominio.com",
    "dominio.com",
    "tuempresa.com",
    "sentry.io",
    "wixpress.com",
}

INVALID_LOCAL_PREFIXES = (
    "noreply",
    "no-reply",
    "no_reply",
    "donotreply",
    "mailer-daemon",
    "postmaster",
    "example",
    "privacy",
    "privacidad",
    "datos",
    "dpo",
    "legal",
    "soporte",
    "support",
    "ventas",
    "sales",
    "facturacion",
    "billing",
)

CLOSED_JOB_SIGNALS = (
    "no longer accepting applications",
    "this job is no longer available",
    "job has expired",
    "position has been filled",
    "esta oferta ha expirado",
    "esta vacante ya no está disponible",
    "vacante cerrada",
    "oferta cerrada",
    "ya no acepta solicitudes",
    "puesto cubierto",
    "la oferta ha caducado",
    "job not found",
    "404 not found",
)

AUTHWALL_DOMAINS = (
    "linkedin.com",
    "wellfound.com",
    "glassdoor.com",
)


def _sync_verify_email(email: str, sender_probe: str) -> tuple[bool, str, str]:
    """
    Devuelve (is_usable, status_code, detail).
    status_code: 'verificado_tecnicamente' | 'mx_valido_buzon_sin_confirmar' | 'invalido'
    """
    clean = email.strip().lower().strip(".,;:)>")
    if ".." in clean or not EMAIL_STRICT_REGEX.match(clean):
        return False, "invalido", "Error de escritura o formato de correo inválido."

    local_part, domain = clean.rsplit("@", 1)
    if domain not in ALLOWED_EMAIL_DOMAINS:
        return False, "invalido", f"Solo se aceptan correos @gmail.com (recibido: @{domain})."
    if any(local_part.startswith(p) for p in INVALID_LOCAL_PREFIXES):
        return False, "invalido", f"Dirección no relacionada con selección/RRHH ({clean})."

    resolver = dns.resolver.Resolver()
    resolver.timeout = 4.0
    resolver.lifetime = 4.0

    mx_host: str | None = None
    try:
        mx_records = resolver.resolve(domain, "MX")
        sorted_mx = sorted(mx_records, key=lambda r: r.preference)
        mx_host = str(sorted_mx[0].exchange).rstrip(".")
    except (dns.resolver.NXDOMAIN, dns.resolver.NoNameservers):
        return False, "invalido", f"Dominio '{domain}' inexistente (NXDOMAIN)."
    except (dns.resolver.NoAnswer, dns.exception.Timeout):
        try:
            resolver.resolve(domain, "A")
            mx_host = domain
        except Exception:
            return False, "invalido", f"Dominio '{domain}' sin servidor MX/A."
    except Exception as exc:
        logger.debug("Error DNS verificando %s: %s", domain, exc)
        return False, "invalido", f"Error DNS verificando '{domain}'."

    # Sonda SMTP opcional (Cloud Run bloquea puerto 25; si conecta diferencia claramente)
    if mx_host:
        try:
            with smtplib.SMTP(mx_host, 25, timeout=3.0) as server:
                server.ehlo_or_helo_if_needed()
                server.mail(sender_probe or "verify@gmail.com")
                code, resp_msg = server.rcpt(clean)
                if code in (250, 251):
                    return True, "verificado_tecnicamente", f"DNS MX + SMTP 250 ({mx_host})"
                if code in (550, 551, 553, 554):
                    decoded = (
                        resp_msg.decode("utf-8", errors="ignore")
                        if isinstance(resp_msg, bytes)
                        else str(resp_msg)
                    )
                    return False, "invalido", f"Buzón inexistente ({code}: {decoded[:60]})"
        except Exception:
            pass

    return (
        True,
        "mx_valido_buzon_sin_confirmar",
        f"Dominio MX válido ({mx_host}); buzón pendiente de confirmar (puerto 25 restringido en Cloud Run).",
    )


async def _verify_with_verifalia(
    email: str,
    username: str,
    password: str,
) -> tuple[bool, str, str] | None:
    """
    Verifica existencia real del buzón vía Verifalia REST API v2.5 (Basic Auth por HTTPS).
    Devuelve None si hay error de red/cuota agotada para hacer fallback limpio a DNS MX.
    """
    base_url = "https://api.verifalia.com/v2.5/email-validations"
    payload = {
        "entries": [{"inputData": email}],
        "quality": "Standard",
    }
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(28.0),
            auth=(username, password),
        ) as client:
            resp = await client.post(
                f"{base_url}?waitTime=20",
                json=payload,
                headers={"Accept": "application/json"},
            )
            if resp.status_code == 402:
                logger.warning("Cuota diaria de Verifalia agotada (HTTP 402); usando fallback DNS MX.")
                return None
            if resp.status_code == 401:
                logger.warning("Credenciales de Verifalia inválidas (HTTP 401); usando fallback DNS MX.")
                return None

            data = resp.json() if resp.content else {}
            if resp.status_code == 202:
                job_id = data.get("overview", {}).get("id")
                if not job_id:
                    return None
                poll_resp = await client.get(
                    f"{base_url}/{job_id}?waitTime=15",
                    headers={"Accept": "application/json"},
                )
                if poll_resp.status_code != 200:
                    return None
                data = poll_resp.json()
            elif resp.status_code != 200:
                logger.debug("Verifalia respondió HTTP %s para %s", resp.status_code, email)
                return None

            entries = data.get("entries", {}).get("data", [])
            if not entries:
                return None

            entry = entries[0]
            classification = str(entry.get("classification", "Unknown"))
            status_code = str(entry.get("status", ""))

            if classification == "Deliverable":
                return (
                    True,
                    "verificado_tecnicamente",
                    f"Verifalia: Deliverable ({status_code})",
                )
            if classification == "Undeliverable":
                return (
                    False,
                    "invalido",
                    f"Verifalia: Undeliverable ({status_code})",
                )
            if classification == "Risky":
                return (
                    True,
                    "mx_valido_buzon_sin_confirmar",
                    f"Verifalia: Risky/Catch-All ({status_code})",
                )
            return None
    except Exception as exc:
        logger.debug("Error consultando Verifalia para %s: %s", email, exc)
        return None


async def verify_email_address(
    email: str,
    sender_probe: str = "",
    verifalia_username: str = "",
    verifalia_password: str = "",
) -> tuple[bool, str, str]:
    """
    Verifica correo en 2 niveles:
    1. Gratis/local: sintaxis, dominio corporativo y DNS MX (no gasta créditos en correos inválidos).
    2. Verifalia REST API v2.5 por HTTPS (si está configurado) para verificar existencia real del buzón.
    """
    ok_local, status_local, detail_local = await asyncio.to_thread(
        _sync_verify_email, email, sender_probe
    )
    if not ok_local:
        return ok_local, status_local, detail_local

    if (
        verifalia_username
        and verifalia_password
        and not verifalia_username.startswith("PEGA_")
    ):
        vf_result = await _verify_with_verifalia(
            email.strip().lower(), verifalia_username, verifalia_password
        )
        if vf_result is not None:
            return vf_result

    return ok_local, status_local, detail_local


def verify_whatsapp_number(
    raw_number: str | None,
    explicitly_confirmed_wa: bool = False,
    draft_message: str = "",
) -> tuple[str | None, str | None, str, str]:
    """
    Valida formato internacional móvil (descartando fijos PBX/líneas 018000) y diferencia entre:
    - 'whatsapp_confirmado' (enlace wa.me o etiquetado explícitamente como WhatsApp en la oferta)
    - 'numero_movil_valido_sin_confirmar_wa' (formato móvil válido, sin confirmar cuenta WA)
    - 'invalido' / 'no_disponible'
    Devuelve: (normalized_digits, wa_url, status, detail)
    """
    if not raw_number or not raw_number.strip():
        return None, None, "no_disponible", "Sin número de WhatsApp"

    digits = re.sub(r"\D", "", raw_number)

    # Rechazar líneas gratuitas o fijos colombianos (601, 602, 604, 605, 606, 607, 608, 018000)
    if digits.startswith(("01800", "1800", "5760", "601", "602", "604", "605", "606", "607", "608")):
        return None, None, "invalido", f"Teléfono fijo o PBX no apto para WhatsApp ({raw_number})"

    normalized: str | None = None
    if len(digits) == 10 and digits.startswith("3"):
        normalized = f"57{digits}"
    elif len(digits) == 12 and digits.startswith("573"):
        normalized = digits
    elif 10 <= len(digits) <= 15 and not digits.startswith(("0", "57")):
        # Móvil internacional con código de país (España 346/347, México 52..., Chile 569..., Perú 519..., Ecuador 5939..., etc.)
        normalized = digits

    if not normalized:
        return None, None, "invalido", f"Número incompleto o formato inválido ({raw_number})"

    base = f"https://wa.me/{normalized}?text="
    text = (draft_message or "Hola, me interesa la vacante publicada.").strip()
    encoded = quote(text, safe="")
    while len(base) + len(encoded) > 512 and len(text) > 10:
        text = text[:-15].rstrip() + "..."
        encoded = quote(text, safe="")
    wa_url = base + encoded

    if explicitly_confirmed_wa:
        return (
            normalized,
            wa_url,
            "whatsapp_confirmado",
            "Cuenta WhatsApp confirmada en la publicación",
        )
    return (
        normalized,
        wa_url,
        "numero_movil_valido_sin_confirmar_wa",
        "Número móvil válido (cuenta WhatsApp no confirmada explícitamente)",
    )


async def verify_application_url(url: str | None) -> tuple[str | None, str, str]:
    """
    Resuelve redirecciones (incluyendo vertexaisearch grounding redirects), verifica HTTP y
    detecta páginas caídas o vacantes cerradas.
    Devuelve: (resolved_final_url, status, detail)
    status: 'accesible_activa' | 'accesible_requiere_login' | 'caido_o_cerrada' | 'no_verificado'
    """
    if not url or not url.strip().startswith("http"):
        return None, "caido_o_cerrada", "URL ausente o mal formada"

    clean_url = url.strip()
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "es-CO,es;q=0.9,en;q=0.8",
    }

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(8.0),
            follow_redirects=True,
            headers=headers,
        ) as client:
            resp = await client.get(clean_url)
            final_url = str(resp.url)
            host = (urlparse(final_url).hostname or "").lower()

            if resp.status_code in (404, 410):
                return final_url, "caido_o_cerrada", f"Enlace caído (HTTP {resp.status_code})"

            if resp.status_code in (401, 403, 999):
                if any(d in host for d in AUTHWALL_DOMAINS):
                    return (
                        final_url,
                        "accesible_requiere_login",
                        f"Portal requiere sesión (HTTP {resp.status_code})",
                    )
                return final_url, "no_verificado", f"Acceso restringido a bots (HTTP {resp.status_code})"

            if resp.status_code >= 500:
                return final_url, "caido_o_cerrada", f"Error del servidor (HTTP {resp.status_code})"

            body_sample = resp.text[:15000].lower()
            for signal in CLOSED_JOB_SIGNALS:
                if signal in body_sample:
                    return final_url, "caido_o_cerrada", f"Oferta cerrada/vencida ('{signal}')"

            return final_url, "accesible_activa", f"Enlace activo (HTTP {resp.status_code})"
    except httpx.TimeoutException:
        return clean_url, "no_verificado", "Timeout verificando enlace"
    except Exception as exc:
        return clean_url, "caido_o_cerrada", f"No accesible ({type(exc).__name__})"
