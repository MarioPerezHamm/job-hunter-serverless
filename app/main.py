import asyncio
import logging
import re
import secrets
import uuid
from collections import Counter
from datetime import datetime, timezone

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse

from pydantic import BaseModel

from app.config import Settings, get_settings
from app.models import VacancyAnalysis, VacancyRecord
from app.services.ai_service import AIService
from app.services.contact_verifier import (
    verify_application_url,
    verify_email_address,
    verify_whatsapp_number,
)
from app.services.cv_generator_service import (
    CVGeneratorService,
    build_safe_cv_filename,
    render_markdown_to_pdf_bytes,
)
from app.services.discord_service import (
    DiscordService,
    build_vacancy_components,
    build_vacancy_embed,
    verify_discord_signature,
)
from app.services.email_service import EmailService
from app.services.storage_factory import get_storage_service

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

app = FastAPI(
    title="Job Hunter Serverless",
    version="3.0.0",
)


def _dedup_key(analysis: VacancyAnalysis) -> str:
    """Clave estable para evitar duplicados en Firestore por empresa + cargo."""
    company_slug = re.sub(r"[^a-z0-9]+", "", (analysis.company_name or "empresa").lower())[:25]
    title_slug = re.sub(r"[^a-z0-9]+", "", analysis.job_title.lower())[:40]
    return f"vacancy://{company_slug}/{title_slug}"


def verify_scheduler_token(
    x_scheduler_token: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> None:
    """Protege POST /run-search con un token secreto compartido."""
    if not settings.scheduler_secret_token:
        return
    if not x_scheduler_token or not secrets.compare_digest(
        x_scheduler_token, settings.scheduler_secret_token
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token de Scheduler inválido o ausente.",
        )


@app.get("/health")
async def health_check() -> dict:
    return {"status": "ok"}


class ManualVacancyInput(BaseModel):
    job_title: str
    company_name: str
    city: str
    salary: str = "No especificado en la oferta"
    summary_3_lines: str
    published_date_label: str = "Reciente"
    source_platform: str = "LinkedIn / Facebook"
    url: str
    apply_url: str | None = None
    recruiter_name: str | None = None
    contact_email: str | None = None
    whatsapp_number: str | None = None
    whatsapp_confirmed: bool = False
    email_subject: str | None = None
    draft_message: str = ""


@app.post("/publish-manual", dependencies=[Depends(verify_scheduler_token)])
async def publish_manual_vacancies(
    items: list[ManualVacancyInput],
    settings: Settings = Depends(get_settings),
) -> dict:
    """Genera CVs adaptados con App_CV, guarda en Firestore y publica tarjetas en Discord para vacantes extraídas manualmente (LinkedIn/Facebook)."""
    cv_service = CVGeneratorService(settings)
    firestore_service = get_storage_service(settings)
    discord_service = DiscordService(settings)

    sem = asyncio.Semaphore(8)

    async def _build(item: ManualVacancyInput):
        async with sem:
            try:
                md = await asyncio.wait_for(
                    cv_service.generate_adapted_cv_markdown(
                        job_title=item.job_title,
                        company_name=item.company_name,
                        city=item.city,
                        summary=item.summary_3_lines,
                        is_technical_role=True,
                    ),
                    timeout=35.0,
                )
                filename = build_safe_cv_filename(item.job_title, item.company_name)
                pdf_bytes = await asyncio.to_thread(render_markdown_to_pdf_bytes, md)
                return md, filename, pdf_bytes
            except Exception as exc:
                logger.warning("Fallback CV base para '%s': %s", item.job_title, exc)
                return None, None, None

    cv_results = await asyncio.gather(*(_build(it) for it in items))

    published = 0
    errors = 0
    for item, (cv_md, cv_filename, pdf_bytes) in zip(items, cv_results):
        try:
            wa_digits, wa_url, wa_status, wa_detail = verify_whatsapp_number(
                raw_number=item.whatsapp_number,
                explicitly_confirmed_wa=item.whatsapp_confirmed,
                draft_message=item.draft_message,
            )
            email_clean = item.contact_email.strip().lower() if item.contact_email else None
            if email_clean and not email_clean.endswith("@gmail.com"):
                email_clean = None

            email_status = "no_disponible"
            email_detail = "Sin correo"
            if email_clean:
                ok_email, email_status, email_detail = await verify_email_address(
                    email_clean,
                    sender_probe=settings.gmail_sender_email,
                    verifalia_username=settings.verifalia_username,
                    verifalia_password=settings.verifalia_password,
                )
                if not ok_email or email_status != "verificado_tecnicamente":
                    email_clean = None
                    email_detail = "El buzÃ³n no quedÃ³ confirmado por Verifalia."

            # REGLA ESTRICTA: Solo @gmail.com o WhatsApp. NADA de postular externo.
            if not email_clean and not wa_digits:
                logger.info(
                    "Descartando vacante manual '%s': sin correo @gmail.com ni WhatsApp.",
                    item.job_title,
                )
                continue

            if email_clean:
                primary_type = "email"
                primary_value = email_clean
            else:
                primary_type = "whatsapp"
                primary_value = wa_digits

            now = datetime.now(timezone.utc)
            record = VacancyRecord(
                vacancy_id=uuid.uuid4().hex[:12],
                url=item.url,
                apply_url=item.apply_url or item.url,
                source_platform=item.source_platform,
                job_title=item.job_title,
                company_name=item.company_name,
                recruiter_name=item.recruiter_name,
                city=item.city,
                salary=item.salary,
                summary_3_lines=item.summary_3_lines,
                published_date_label=item.published_date_label,
                vacancy_status_label="🟢 Vigente (extraída de tu feed)",
                is_technical_role=True,
                contact_type=primary_type,
                contact_value=primary_value,
                contact_email=email_clean,
                email_verification_status=email_status,
                email_verification_detail=email_detail,
                whatsapp_number=wa_digits,
                whatsapp_url=wa_url,
                whatsapp_verification_status=wa_status,
                whatsapp_verification_detail=wa_detail,
                url_verification_status="accesible_activa",
                url_verification_detail="Verificada en sesión de navegador",
                selected_cv="CV_Tecnico_Ingenieria.pdf",
                adapted_cv_filename=cv_filename,
                adapted_cv_markdown=cv_md,
                email_subject=item.email_subject or f"Postulación {item.job_title} - {settings.candidate_name}",
                draft_message=item.draft_message
                or f"Buenos días, me interesa la vacante de {item.job_title}. Soy Ingeniero Electrónico recién egresado con Tarjeta Profesional vigente y disponibilidad inmediata.",
                status="pending",
                created_at=now,
                updated_at=now,
            )
            await firestore_service.save_vacancy(record)
            msg_id = await discord_service.send_vacancy_card(
                record, pdf_bytes=pdf_bytes, pdf_filename=cv_filename
            )
            await firestore_service.update_vacancy_status(
                record.vacancy_id, status="pending", discord_message_id=msg_id
            )
            published += 1
        except Exception as exc:
            errors += 1
            logger.exception("Error publicando manual '%s': %s", item.job_title, exc)

    return {"requested": len(items), "published_to_discord": published, "errors": errors}


@app.post("/run-search", dependencies=[Depends(verify_scheduler_token)])
async def run_daily_search(settings: Settings = Depends(get_settings)) -> dict:
    """
    Pipeline integral (hasta 40 vacantes diarias):
    1. Búsqueda en 8 fuentes de alta reputación + páginas oficiales de empresas.
    2. Investigación de reclutador y contactos oficiales (RRHH / selección) de la empresa.
    3. Verificación técnica de correos (MX/SMTP), WhatsApp (móvil/confirmado) y URLs (HTTP + vigencia).
    4. Generación paralela de CV adaptado con App_CV y publicación en Discord con los 14 campos.
    """
    ai_service = AIService(settings)
    cv_service = CVGeneratorService(settings)
    firestore_service = get_storage_service(settings)
    discord_service = DiscordService(settings)

    limit = settings.daily_vacancy_limit
    # Recopilar un margen mayor (hasta 2x) para que tras descartar enlaces caídos/duplicados se publiquen hasta `limit` vacantes activas
    discovered, ai_discard_reasons = await ai_service.discover_vacancies_with_stats(
        target_limit=min(limit * 2, 40)
    )

    discard_reasons: Counter[str] = Counter(ai_discard_reasons)
    skipped_seen_count = 0

    # Contadores para el informe final
    emails_verified_tech = 0
    emails_mx_valid = 0
    wa_confirmed_count = 0
    wa_mobile_unconfirmed_count = 0
    functional_urls_count = 0
    recruiters_found_count = 0

    verify_sem = asyncio.Semaphore(10)

    async def _enrich_and_verify(
        analysis: VacancyAnalysis,
    ) -> tuple[str, VacancyRecord | None, str | None, str | None]:
        async with verify_sem:
            dedup_key = _dedup_key(analysis)
            if await firestore_service.is_url_seen(dedup_key):
                return "seen", None, None, None

            # 1. Enriquecer con reclutador / correo oficial RRHH / carreras de la empresa si falta
            if analysis.company_name and (not analysis.contact_email or not analysis.recruiter_name):
                enriched = await ai_service.enrich_recruiter_and_company_contacts(
                    job_title=analysis.job_title,
                    company_name=analysis.company_name,
                    city=analysis.city,
                )
                if enriched.recruiter_name and not analysis.recruiter_name:
                    analysis.recruiter_name = enriched.recruiter_name
                if enriched.official_hr_email and not analysis.contact_email:
                    analysis.contact_email = enriched.official_hr_email
                if enriched.official_whatsapp and not analysis.backup_whatsapp:
                    analysis.backup_whatsapp = enriched.official_whatsapp
                    analysis.whatsapp_explicitly_confirmed = enriched.whatsapp_explicitly_confirmed
                if enriched.official_apply_url and (
                    not analysis.apply_url or analysis.apply_url == analysis.source_url
                ):
                    analysis.apply_url = enriched.official_apply_url

            # 2. Verificar correo @gmail.com (si existe)
            valid_email: str | None = None
            email_status = "no_disponible"
            email_detail = "Sin correo registrado"
            if analysis.contact_email:
                raw_mail = analysis.contact_email.strip().lower()
                domain = raw_mail.rsplit("@", 1)[-1] if "@" in raw_mail else ""
                if domain == "gmail.com":
                    ok_mail, email_status, email_detail = await verify_email_address(
                        raw_mail,
                        sender_probe=settings.gmail_sender_email,
                        verifalia_username=settings.verifalia_username,
                        verifalia_password=settings.verifalia_password,
                    )
                    if ok_mail and email_status == "verificado_tecnicamente":
                        valid_email = raw_mail
                else:
                    email_status = "invalido"
                    email_detail = f"Dominio descartado (@{domain}); solo se acepta @gmail.com."

            # 3. Verificar número de WhatsApp (móvil válido vs WhatsApp confirmado)
            wa_digits, wa_url, wa_status, wa_detail = verify_whatsapp_number(
                raw_number=analysis.backup_whatsapp,
                explicitly_confirmed_wa=analysis.whatsapp_explicitly_confirmed,
                draft_message=analysis.draft_message,
            )

            # REGLA ESTRICTA DEL USUARIO: NADA de vacantes de postular externo.
            # ÚNICAMENTE se aceptan vacantes con correo @gmail.com o WhatsApp directo.
            if not valid_email and not wa_digits:
                return (
                    "discard",
                    None,
                    None,
                    "Sin correo @gmail.com ni WhatsApp directo (postulación externa rechazada)",
                )

            if valid_email:
                primary_type = "email"
                primary_value = valid_email
            else:
                primary_type = "whatsapp"
                primary_value = wa_digits

            # 4. Verificar URL de la vacante (si existe)
            final_source_url = analysis.source_url or ""
            final_apply_url = analysis.apply_url or analysis.source_url or ""
            if final_apply_url and final_apply_url.startswith("http"):
                final_apply_url, url_status, url_detail = await verify_application_url(final_apply_url)
            else:
                url_status = "no_disponible"
                url_detail = "Sin URL externa (contacto directo)"

            if url_status == "accesible_activa":
                vigencia = "🟢 Vigente (enlace verificado)"
            elif url_status == "accesible_requiere_login":
                vigencia = "🟡 Vigente (portal requiere sesión)"
            else:
                vigencia = "🟡 Vigente (contacto directo)"

            now = datetime.now(timezone.utc)
            record = VacancyRecord(
                vacancy_id=uuid.uuid4().hex[:12],
                url=final_source_url,
                apply_url=final_apply_url,
                source_platform=analysis.source_platform or "Portal oficial",
                job_title=analysis.job_title,
                company_name=analysis.company_name,
                recruiter_name=analysis.recruiter_name,
                city=analysis.city,
                salary=analysis.salary,
                summary_3_lines=analysis.summary_3_lines,
                published_date_label=analysis.published_date_label,
                vacancy_status_label=vigencia,
                estimated_age_days=analysis.estimated_age_days,
                is_technical_role=analysis.is_technical_role,
                contact_type=primary_type,
                contact_value=primary_value,
                contact_email=valid_email,
                email_verification_status=email_status,
                email_verification_detail=email_detail,
                whatsapp_number=wa_digits,
                whatsapp_url=wa_url,
                whatsapp_verification_status=wa_status,
                whatsapp_verification_detail=wa_detail,
                url_verification_status=url_status,
                url_verification_detail=url_detail,
                selected_cv=analysis.selected_cv,
                email_subject=analysis.email_subject,
                draft_message=analysis.draft_message,
                status="pending",
                created_at=now,
                updated_at=now,
            )
            return "ok", record, dedup_key, None

    verified_results = await asyncio.gather(*(_enrich_and_verify(a) for a in discovered))
    ready_records: list[tuple[VacancyRecord, str]] = []

    for tag, record, dedup_key, disc_reason in verified_results:
        if tag == "seen":
            skipped_seen_count += 1
        elif tag == "discard":
            discard_reasons[disc_reason or "Contacto/enlace inválido"] += 1
        elif tag == "ok" and record and dedup_key and len(ready_records) < limit:
            ready_records.append((record, dedup_key))
            if record.email_verification_status == "verificado_tecnicamente":
                emails_verified_tech += 1
            elif record.email_verification_status == "mx_valido_buzon_sin_confirmar":
                emails_mx_valid += 1
            if record.whatsapp_verification_status == "whatsapp_confirmado":
                wa_confirmed_count += 1
            elif record.whatsapp_verification_status == "numero_movil_valido_sin_confirmar_wa":
                wa_mobile_unconfirmed_count += 1
            if record.url_verification_status in ("accesible_activa", "accesible_requiere_login"):
                functional_urls_count += 1
            if record.recruiter_name:
                recruiters_found_count += 1

    # Generar CVs adaptados en paralelo (concurrencia 10)
    cv_sem = asyncio.Semaphore(10)

    async def _build_cv(record: VacancyRecord) -> tuple[str | None, str | None, bytes | None]:
        async with cv_sem:
            try:
                md = await asyncio.wait_for(
                    cv_service.generate_adapted_cv_markdown(
                        job_title=record.job_title,
                        company_name=record.company_name,
                        city=record.city,
                        summary=record.summary_3_lines,
                        is_technical_role=record.is_technical_role,
                    ),
                    timeout=35.0,
                )
                if not md:
                    return None, None, None
                filename = build_safe_cv_filename(record.job_title, record.company_name)
                pdf_bytes = await asyncio.to_thread(render_markdown_to_pdf_bytes, md)
                return md, filename, pdf_bytes
            except Exception as exc:
                logger.warning("Fallback a CV base para '%s': %s", record.job_title, exc)
                return None, None, None

    cv_results = await asyncio.gather(*(_build_cv(item[0]) for item in ready_records))

    published_count = 0
    errors_count = 0

    for (record, dedup_key), (cv_md, cv_filename, pdf_bytes) in zip(ready_records, cv_results):
        try:
            record.adapted_cv_markdown = cv_md
            record.adapted_cv_filename = cv_filename
            await firestore_service.save_vacancy(record)
            discord_msg_id = await discord_service.send_vacancy_card(
                record,
                pdf_bytes=pdf_bytes,
                pdf_filename=cv_filename,
            )
            await firestore_service.update_vacancy_status(
                record.vacancy_id,
                status="pending",
                discord_message_id=discord_msg_id,
            )
            await firestore_service.mark_url_seen(dedup_key, relevant=True)
            published_count += 1
        except Exception as exc:
            errors_count += 1
            logger.exception("Error publicando vacante '%s': %s", record.job_title, exc)

    summary = {
        "target_limit": limit,
        "total_discovered_valid_initial": len(discovered),
        "total_active_and_verified": len(ready_records),
        "published_to_discord": published_count,
        "skipped_already_seen": skipped_seen_count,
        "recruiters_identified": recruiters_found_count,
        "emails_validated_total": emails_verified_tech + emails_mx_valid,
        "emails_verified_technically_smtp": emails_verified_tech,
        "emails_mx_valid_unconfirmed_mailbox": emails_mx_valid,
        "whatsapp_valid_total": wa_confirmed_count + wa_mobile_unconfirmed_count,
        "whatsapp_confirmed": wa_confirmed_count,
        "whatsapp_mobile_valid_unconfirmed": wa_mobile_unconfirmed_count,
        "functional_apply_urls": functional_urls_count,
        "discarded_total": sum(discard_reasons.values()),
        "discard_reasons": dict(discard_reasons),
        "errors": errors_count,
    }
    logger.info("Resumen búsqueda diaria (v2): %s", summary)
    return summary


@app.post("/discord-interactions")
async def discord_interactions(
    request: Request,
    background_tasks: BackgroundTasks,
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    """Endpoint HTTP Interactions de Discord (sin WebSockets 24/7)."""
    raw_body = await request.body()
    signature = request.headers.get("X-Signature-Ed25519", "")
    timestamp = request.headers.get("X-Signature-Timestamp", "")

    if not verify_discord_signature(
        public_key_hex=settings.discord_public_key,
        signature_hex=signature,
        timestamp=timestamp,
        raw_body=raw_body,
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Firma de Discord inválida.",
        )

    payload = await request.json()
    interaction_type = payload.get("type")

    if interaction_type == 1:
        return JSONResponse(content={"type": 1})

    if interaction_type == 3:
        custom_id: str = payload.get("data", {}).get("custom_id", "")
        if ":" not in custom_id:
            return JSONResponse(
                content={"type": 4, "data": {"content": "Acción no reconocida.", "flags": 64}}
            )

        action, vacancy_id = custom_id.split(":", 1)
        firestore_service = get_storage_service(settings)
        vacancy = await firestore_service.get_vacancy(vacancy_id)

        if not vacancy:
            return JSONResponse(
                content={
                    "type": 4,
                    "data": {
                        "content": f"⚠️ No se encontró la vacante `{vacancy_id}` en Firestore.",
                        "flags": 64,
                    },
                }
            )

        if action == "send_email":
            target_email = vacancy.contact_email or (
                vacancy.contact_value if "@" in vacancy.contact_value else None
            )
            if not target_email:
                return JSONResponse(
                    content={
                        "type": 4,
                        "data": {"content": "⚠️ Esta vacante no tiene correo corporativo válido.", "flags": 64},
                    }
                )
            if vacancy.email_verification_status != "verificado_tecnicamente":
                return JSONResponse(
                    content={
                        "type": 4,
                        "data": {
                            "content": (
                                "\u26a0\ufe0f No se envi\u00f3 el correo porque el buz\u00f3n no est\u00e1 confirmado. "
                                "Usa WhatsApp o revisa manualmente la direcci\u00f3n antes de volver a publicarla."
                            ),
                            "flags": 64,
                        },
                    }
                )
            if vacancy.status == "sent":
                return _update_message_response(
                    vacancy, "ℹ️ Este correo ya había sido enviado previamente."
                )

            email_service = EmailService(settings)
            try:
                pdf_bytes: bytes | None = None
                if vacancy.adapted_cv_markdown:
                    pdf_bytes = await asyncio.to_thread(
                        render_markdown_to_pdf_bytes, vacancy.adapted_cv_markdown
                    )

                sent_filename = await email_service.send_application_email(
                    to_email=target_email,
                    subject=vacancy.email_subject,
                    body=vacancy.draft_message,
                    cv_filename=vacancy.selected_cv,
                    pdf_bytes=pdf_bytes,
                    attachment_filename=vacancy.adapted_cv_filename,
                )
                vacancy.status = "sent"
                await firestore_service.update_vacancy_status(vacancy_id, status="sent")
                return _update_message_response(
                    vacancy,
                    f"✅ Correo enviado a `{target_email}` con `{sent_filename}`.",
                )
            except Exception as exc:
                logger.exception("Error enviando correo para %s: %s", vacancy_id, exc)
                vacancy.status = "error"
                await firestore_service.update_vacancy_status(
                    vacancy_id, status="error", error_detail=str(exc)
                )
                return JSONResponse(
                    content={
                        "type": 7,
                        "data": {
                            "embeds": [
                                build_vacancy_embed(
                                    vacancy,
                                    status_banner=f"❌ Error enviando correo: `{str(exc)[:180]}`",
                                )
                            ],
                            "components": build_vacancy_components(vacancy, disabled=False),
                        },
                    }
                )

        if action == "find_wa":
            app_id = payload.get("application_id", "")
            interaction_token = payload.get("token", "")
            background_tasks.add_task(
                _resolve_whatsapp_and_update_card,
                settings=settings,
                vacancy_id=vacancy_id,
                application_id=app_id,
                interaction_token=interaction_token,
            )
            return JSONResponse(content={"type": 6})

        if action == "mark_sent":
            vacancy.status = "sent"
            await firestore_service.update_vacancy_status(vacancy_id, status="sent")
            cv_used = vacancy.adapted_cv_filename or vacancy.selected_cv
            return _update_message_response(
                vacancy,
                f"✔️ Marcada como postulada con `{cv_used}`.",
            )

        if action == "discard":
            vacancy.status = "discarded"
            await firestore_service.update_vacancy_status(vacancy_id, status="discarded")
            return _update_message_response(
                vacancy, "❌ Vacante descartada.", allow_wa_fallback=False
            )

    return JSONResponse(
        content={"type": 4, "data": {"content": "Tipo de interacción no soportado.", "flags": 64}}
    )


def _update_message_response(
    vacancy: VacancyRecord,
    banner: str,
    allow_wa_fallback: bool = True,
) -> JSONResponse:
    return JSONResponse(
        content={
            "type": 7,
            "data": {
                "embeds": [build_vacancy_embed(vacancy, status_banner=banner)],
                "components": build_vacancy_components(
                    vacancy, disabled=True, allow_wa_fallback=allow_wa_fallback
                ),
            },
        }
    )


async def _resolve_whatsapp_and_update_card(
    settings: Settings,
    vacancy_id: str,
    application_id: str,
    interaction_token: str,
) -> None:
    firestore_service = get_storage_service(settings)
    ai_service = AIService(settings)
    vacancy = await firestore_service.get_vacancy(vacancy_id)
    if not vacancy:
        return

    enriched = await ai_service.enrich_recruiter_and_company_contacts(
        job_title=vacancy.job_title,
        company_name=vacancy.company_name,
        city=vacancy.city,
    )
    wa_digits, wa_url, wa_status, wa_detail = verify_whatsapp_number(
        raw_number=enriched.official_whatsapp,
        explicitly_confirmed_wa=enriched.whatsapp_explicitly_confirmed,
        draft_message=vacancy.draft_message,
    )

    if wa_digits:
        vacancy.whatsapp_number = wa_digits
        vacancy.whatsapp_url = wa_url
        vacancy.whatsapp_verification_status = wa_status
        vacancy.whatsapp_verification_detail = wa_detail
        if enriched.recruiter_name and not vacancy.recruiter_name:
            vacancy.recruiter_name = enriched.recruiter_name
        await firestore_service.save_vacancy(vacancy)
        banner = f"📱 WhatsApp encontrado: `+{wa_digits}` ({wa_detail})."
        components = build_vacancy_components(vacancy, disabled=(vacancy.status == "sent"))
    else:
        banner = "⚠️ No se encontró un número móvil/WhatsApp oficial público para esta empresa."
        components = build_vacancy_components(
            vacancy,
            disabled=(vacancy.status in ("sent", "discarded")),
            allow_wa_fallback=False,
        )

    webhook_url = (
        f"https://discord.com/api/v10/webhooks/{application_id}/{interaction_token}/messages/@original"
    )
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.patch(
            webhook_url,
            json={
                "embeds": [build_vacancy_embed(vacancy, status_banner=banner)],
                "components": components,
            },
        )
        if resp.status_code >= 400:
            logger.warning("Error actualizando tarjeta tras find_wa (%s): %s", resp.status_code, resp.text)
