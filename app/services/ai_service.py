import asyncio
import json
import logging
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Optional

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from app.config import Settings
from app.models import VacancyAnalysis
from app.services.bedrock_service import BedrockService
from app.services.search_service import SearchService
from app.services.search_service import normalize_colombian_whatsapp

logger = logging.getLogger(__name__)

COLOMBIA_TZ = timezone(timedelta(hours=-5))
MIN_SALARY_COP = 2_000_000

BLOCKED_AGGREGATOR_DOMAINS: tuple[str, ...] = (
    "jooble.org",
    "neuvoo.com",
    "trovit.com",
    "whatjobs.com",
    "opcionempleo.com",
    "mitula.com",
    "adzuna.com",
    "jobrapido.com",
    "bebee.com",
    "jora.com",
    "careerjet.com",
    "worquia.com",
)

BLOCKED_HRIS_ATS_TERMS: tuple[str, ...] = (
    "bamboohr",
    "workday",
    "myworkdayjobs",
    "greenhouse",
)

BLOCKED_HRIS_ATS_WORDS = re.compile(r"\b(hris|ats)\b", re.IGNORECASE)

ALLOWED_EMAIL_DOMAIN = "gmail.com"

# 8 bloques paralelos: enfocados EXCLUSIVAMENTE en vacantes con correo @gmail.com o WhatsApp directo
SEARCH_TOPICS: list[str] = [
    (
        "Busca en publicaciones y convocatorias de TELECOMUNICACIONES, ISP, REDES Y ENERGÍA en Colombia "
        "vacantes ACTIVAS en ESPAÑOL (sin inglés intermedio/avanzado) para Recién Egresado / Junior "
        "con salario >= $2.000.000 COP en Ingeniería Electrónica, Telecomunicaciones, Redes/FTTH o Soporte TI, "
        "EXIGIENDO OBLIGATORIAMENTE que incluyan correo @gmail.com o WhatsApp directo de postulación."
    ),
    (
        "Busca en publicaciones y convocatorias de empresas de TECNOLOGÍA, SOFTWARE Y STARTUPS en Colombia y LATAM "
        "vacantes ACTIVAS en ESPAÑOL para Junior / Trainee / Recién Egresado (salario >= $2.000.000 COP) "
        "en Backend/Frontend (Java, Spring Boot, Python, React, Angular), Datos/IA o Soporte TI, "
        "EXIGIENDO OBLIGATORIAMENTE que incluyan correo @gmail.com o WhatsApp directo de postulación."
    ),
    (
        "Busca en publicaciones de empresas INDUSTRIALES, AUTOMATIZACIÓN Y ELECTRÓNICA en Valle del Cauca, Quindío, "
        "Nariño y Colombia vacantes ACTIVAS en ESPAÑOL para Recién Egresado / Junior (salario >= $2.000.000 COP) "
        "en Ingeniería Electrónica, Mantenimiento Electrónico/Industrial, Automatización o Soporte TI, "
        "EXIGIENDO OBLIGATORIAMENTE que incluyan correo @gmail.com o WhatsApp directo de postulación."
    ),
    (
        "Busca en ofertas de CIBERSEGURIDAD e integradores TI en Colombia/LATAM vacantes ACTIVAS en ESPAÑOL "
        "para Ciberseguridad Junior, Analista SOC Junior, Pentesting Junior o Redes recién egresado con salario >= $2.000.000 COP, "
        "EXIGIENDO OBLIGATORIAMENTE que incluyan correo @gmail.com o WhatsApp directo de postulación."
    ),
    (
        "Busca en la web ofertas con 'enviar hoja de vida' o 'envía tu CV' acompañadas de '@gmail.com' o WhatsApp directo "
        "en Colombia para Soporte TI, Help Desk, Mesa de Ayuda, Redes o Sistemas Junior "
        "(salario >= $2.000.000 COP, sin inglés intermedio/avanzado ni experiencia restrictiva)."
    ),
    (
        "Busca en la web ofertas con 'interesados enviar hoja de vida' o 'enviar CV al correo' con '@gmail.com' o WhatsApp directo "
        "en Colombia para Ingeniero Electrónico Junior, Técnico Electrónico, Telecomunicaciones, Automatización o Mantenimiento "
        "(salario >= $2.000.000 COP, sin moto/licencia ni requisitos restrictivos)."
    ),
    (
        "Busca EXCLUSIVAMENTE en publicaciones de reclutadores en el feed de LinkedIn (site:linkedin.com/posts OR site:linkedin.com/feed/update — NO linkedin.com/jobs) "
        "publicadas en las últimas 24 a 72 horas en ESPAÑOL con '@gmail.com' o WhatsApp y frases como 'estamos buscando' o 'envía tu hoja de vida' "
        "para Recién Egresado / Junior con salario >= $2.000.000 COP en Ingeniería Electrónica, Telecomunicaciones, Redes, Soporte TI, Ciberseguridad, Datos/IA o "
        "Desarrollo Junior (Java/Spring Boot/Python/React/Angular) en Colombia o Remoto LATAM."
    ),
    (
        "Busca en publicaciones públicas de Facebook (site:facebook.com) vacantes ACTIVAS y RECIENTES (últimas 24 a 72 horas) "
        "en ESPAÑOL en Colombia (salario >= $2.000.000 COP, sin experiencia obligatoria) que incluyan OBLIGATORIAMENTE '@gmail.com' o WhatsApp directo "
        "para Ingeniero Electrónico, Telecomunicaciones, Automatización, Soporte TI, Redes, Ciberseguridad o Desarrollo de Software Junior."
    ),
]


WEB_SEARCH_TOPIC_QUERIES: list[str] = [
    '(vacante OR empleo) (telecomunicaciones OR ISP OR "redes FTTH") Colombia ("@gmail.com" OR WhatsApp OR "wa.me")',
    '(vacante OR empleo) ("Java junior" OR "Spring Boot" OR Python OR React OR "soporte TI") Colombia ("@gmail.com" OR WhatsApp OR "wa.me")',
    '(vacante OR empleo) (automatizacion OR electronica OR "mantenimiento industrial") Colombia ("@gmail.com" OR WhatsApp OR "wa.me")',
    '(vacante OR empleo) (ciberseguridad OR "analista SOC" OR pentesting OR redes) Colombia ("@gmail.com" OR WhatsApp OR "wa.me")',
    '(vacante OR empleo) ("soporte TI" OR "mesa de ayuda" OR "help desk" OR sistemas) Colombia ("@gmail.com" OR WhatsApp OR "wa.me")',
    '(vacante OR empleo) ("tecnico electronico" OR telecomunicaciones OR automatizacion) Colombia ("enviar hoja de vida" OR Gmail OR WhatsApp)',
    'site:linkedin.com/posts (vacante OR "estamos buscando") (junior OR trainee OR "recien egresado") Colombia ("@gmail.com" OR WhatsApp)',
    'site:facebook.com (vacante OR empleo) (junior OR "sin experiencia") Colombia ("@gmail.com" OR WhatsApp)',
]


class VacancyBatch(BaseModel):
    vacancies: list[VacancyAnalysis] = Field(default_factory=list)


class RecruiterEnrichment(BaseModel):
    recruiter_name: Optional[str] = Field(
        default=None,
        description="Nombre real del reclutador o responsable de RRHH/selección si aparece textualmente en los resultados.",
    )
    official_hr_email: Optional[str] = Field(
        default=None,
        description="Correo corporativo oficial del reclutador o de selección/RRHH (NO gmail/hotmail) SOLO si aparece textualmente en los resultados.",
    )
    official_whatsapp: Optional[str] = Field(
        default=None,
        description="Número de WhatsApp móvil oficial SOLO si aparece textualmente en los resultados.",
    )
    whatsapp_explicitly_confirmed: bool = Field(
        default=False,
        description="True SOLO si el resultado tiene enlace wa.me o indica explícitamente WhatsApp junto al número.",
    )
    official_apply_url: Optional[str] = Field(
        default=None,
        description="URL oficial de carreras o formulario directo de postulación de la empresa si se encontró.",
    )


EXTRACTION_SYSTEM_INSTRUCTION = """
Eres un asistente experto en búsqueda de empleo y reclutamiento técnico. Recibirás resultados reales obtenidos mediante Google Search y debes extraer ÚNICAMENTE vacantes reales, activas y alineadas con el perfil del candidato.

PERFIL DEL CANDIDATO:
- Profesión: Ingeniero Electrónico con énfasis en Telecomunicaciones recién egresado (Universidad del Quindío, 2026) con **Tarjeta Profesional de Ingeniero Electrónico vigente (ya expedida)**.
- Experiencia: Recién egresado (pasantía formal de 6 meses en desarrollo backend/frontend Java/Spring Boot/React/PostgreSQL y proyectos reales en redes FTTH, ciberseguridad e IA/datos).
- Objetivo: Empleo alineado con su carrera con salario **>= $2.000.000 COP** mensuales (o equivalente en otra divisa).
- Género: Hombre.
- LO QUE NO TIENE (DESCARTAR SI ES REQUISITO OBLIGATORIO): NO tiene moto ni vehículo propio, NO tiene licencia de conducción, NO tiene curso de trabajo en alturas, y AÚN NO tiene libreta militar definida (en trámite por condición indígena).

REGLAS ESTRICTAS DE DESCARTE:
1. SALARIO MÍNIMO Y CONVERSIÓN (>= $2.000.000 COP):
   - Extrae SIEMPRE el salario en `salary`. Si está en USD, EUR, MXN, CLP u otra divisa, muestra el monto original y el equivalente mensual aproximado en COP (ej. `$800 USD (~$3.200.000 COP/mes)`).
   - Coloca el valor mensual mínimo convertido a COP (entero) en `salary_cop_min`.
   - DESCARTA (`is_relevant = false`) cualquier oferta cuyo salario sea inferior a **$2.000.000 COP** (ej. SMMLV / $1.423.500 / $1.800.000).
2. IDIOMA — EXCLUSIVAMENTE EN ESPAÑOL Y SIN INGLÉS INTERMEDIO/AVANZADO:
   - La oferta DEBE estar en **español**.
   - DESCARTA (`requires_intermediate_or_advanced_english = true, is_relevant = false`) cualquier oferta que exija inglés intermedio (B1+/B2), avanzado (C1/C2), conversacional, fluido o bilingüe.
3. UBICACIÓN GLOBAL / COLOMBIA Y PATROCINIO DE VISA:
   - Colombia: acepta remoto, híbrido o presencial en cualquier ciudad (tiene disponibilidad de traslado).
   - Exterior (Global): remoto en español desde Colombia SÍ aplica; presencial/híbrido fuera de Colombia SOLO aplica si ofrece explícitamente **patrocinio de visa y reubicación**. Si no lo ofrece -> `is_onsite_abroad_without_visa = true, is_relevant = false`.
4. AFINIDAD CON SU CARRERA:
   - SOLO acepta: Ingeniería Electrónica, Telecomunicaciones, Redes/FTTH, Automatización/Instrumentación, Mantenimiento Electrónico/Industrial, Soporte Técnico TI/Sistemas, Desarrollo de Software Junior (Java, Spring Boot, Python, FastAPI, React, Angular, Fullstack), Ciberseguridad Junior / SOC / Pentesting, Analista de Datos / BI / IA.
   - DESCARTA cargos operativos ajenos (bodega, empaque, vigilancia, ventas mostrador, mensajería).
5. EXPERIENCIA: Acepta vacantes sin experiencia, recién egresado, junior, trainee o que acepten pasantías/proyectos. Descarta si exige estrictamente 1+ año de experiencia certificada (`requires_experience = true, is_relevant = false`).
6. REQUISITOS NO DISPONIBLES: Descarta si exige moto/vehículo, licencia de conducción, curso de alturas o libreta militar definida (`requires_unavailable_credentials = true, is_relevant = false`).
7. TARJETA PROFESIONAL: El candidato YA TIENE su **Tarjeta Profesional de Ingeniero Electrónico vigente (ya expedida)**. PROHIBIDO escribir "en trámite".
8. PROHIBIDA LA POSTULACIÓN EXTERNA / ENLACES A PORTALES:
   - DESCARTA OBLIGATORIAMENTE (`is_relevant = false, rejection_reason = 'Sin correo @gmail.com ni WhatsApp (solo postulación externa)'`) cualquier vacante que SOLO ofrezca postulación mediante enlace externo, portal web (Computrabajo, ElEmpleo, Magneto, LinkedIn Jobs, Indeed, etc.) o plataformas ATS/HRIS (Workday, Greenhouse, etc.).
   - La vacante DEBE tener OBLIGATORIAMENTE un correo con dominio @gmail.com O un número de WhatsApp directo para postularse.

REGLAS DE CONTACTO Y RECLUTADOR:
- Extrae `recruiter_name` si aparece el nombre del reclutador o responsable de RRHH.
- REGLA ESTRICTA DE CORREO: Extrae `contact_email` ÚNICAMENTE si es un correo terminado en **@gmail.com** real que aparezca textualmente en los resultados (el usuario solo desea correos @gmail.com para evitar bloqueos de servidores corporativos). PROHIBIDO extraer correos corporativos (@empresa.com) u otros dominios (@hotmail, @outlook, etc.). Si no es @gmail.com, déjalo en null.
- Extrae `backup_whatsapp` SOLO si aparece un número móvil real (no teléfonos fijos PBX). Marca `whatsapp_explicitly_confirmed = true` únicamente si aparece enlace `wa.me` o la palabra "WhatsApp" junto al número.
- Si la vacante no tiene correo @gmail.com NI número de WhatsApp directo -> márcala OBLIGATORIAMENTE como `is_relevant = false`.
- Si tiene correo @gmail.com -> `contact_type = "email"`, `contact_value = <correo@gmail.com>`.
- Si no tiene correo @gmail.com pero sí WhatsApp real -> `contact_type = "whatsapp"`, `contact_value = <numero>`.
"""


class AIService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.search_service = SearchService(settings)
        self.bedrock = (
            BedrockService(settings)
            if settings.ai_provider.strip().lower() == "bedrock"
            else None
        )
        if self.bedrock:
            self.client = None
            return
        if settings.gcp_project_id:
            self.client = genai.Client(
                vertexai=True,
                project=settings.gcp_project_id,
                location=settings.vertex_location,
            )
        else:
            self.client = genai.Client(api_key=settings.gemini_api_key)

    async def discover_vacancies_with_stats(
        self, target_limit: int = 40
    ) -> tuple[list[VacancyAnalysis], dict[str, int]]:
        """Busca hasta 40 vacantes reales en paralelo y devuelve (válidas, conteo_descartes)."""
        today_co = datetime.now(COLOMBIA_TZ).strftime("%Y-%m-%d")
        sem = asyncio.Semaphore(4)

        async def _run_topic(topic: str) -> list[tuple[VacancyAnalysis, str]]:
            async with sem:
                try:
                    await asyncio.sleep(0.5)
                    return await asyncio.wait_for(
                        self._search_and_extract_topic(topic, today_co),
                        timeout=90.0,
                    )
                except Exception as exc:
                    logger.warning("Error o timeout buscando tópico '%s': %s", topic[:65], exc)
                    return []

        batches = await asyncio.gather(*(_run_topic(t) for t in SEARCH_TOPICS))

        all_valid: list[VacancyAnalysis] = []
        discard_counter: Counter[str] = Counter()
        seen_titles: set[str] = set()

        for batch in batches:
            for item, grounded_text in batch:
                validated = self._post_validate(item, grounded_text=grounded_text)
                if not validated.is_relevant:
                    reason_bucket = self._bucket_reason(validated.rejection_reason)
                    discard_counter[reason_bucket] += 1
                    continue

                # Deduplicación rápida dentro del mismo lote por empresa + título
                title_key = re.sub(
                    r"[^a-z0-9]+",
                    "",
                    f"{validated.company_name or ''}:{validated.job_title}".lower(),
                )
                if title_key in seen_titles:
                    discard_counter["Duplicada en el lote"] += 1
                    continue
                seen_titles.add(title_key)
                all_valid.append(validated)

        # Priorizar: 0) Dominios propios de empresas con /careers, /jobs, /trabaja, /carreras o 'empleo',
        # 1) Otros dominios directos de empresas, 2) Portales de terceros confiables
        third_party_boards = (
            "magneto365.com",
            "linkedin.com",
            "getonbrd.com",
            "wellfound.com",
            "computrabajo.com",
            "elempleo.com",
            "indeed.com",
        )
        direct_career_paths = (
            "/careers",
            "/jobs",
            "/trabaja",
            "/carreras",
            "empleo",
        )

        def _source_priority(v: VacancyAnalysis) -> int:
            url = (v.source_url or "").lower()
            apply = (v.apply_url or "").lower()
            if any(board in url for board in third_party_boards):
                return 2
            if any(p in url or p in apply for p in direct_career_paths):
                return 0
            return 1

        all_valid.sort(
            key=lambda v: (
                _source_priority(v),
                v.estimated_age_days if v.estimated_age_days is not None else 7,
                0 if v.contact_email else (1 if v.backup_whatsapp else 2),
            )
        )
        return all_valid[:target_limit], dict(discard_counter)

    async def discover_vacancies(self, target_limit: int = 40) -> list[VacancyAnalysis]:
        valid, _ = await self.discover_vacancies_with_stats(target_limit=target_limit)
        return valid

    async def _search_and_extract_topic(
        self,
        topic: str,
        today_co: str,
    ) -> list[tuple[VacancyAnalysis, str]]:
        if self.bedrock:
            return await self._search_and_extract_topic_bedrock(topic, today_co)

        search_prompt = (
            f"Fecha actual en Colombia: {today_co}.\n"
            f"Usa Google Search para encontrar entre 6 y 9 ofertas de empleo REALES, ACTIVAS y RECIENTES "
            f"(PRIORIZA las últimas 24 a 72 horas), EXCLUSIVAMENTE EN ESPAÑOL (sin exigir inglés intermedio/avanzado), "
            f"CON SALARIO EQUIVALENTE >= $2.000.000 COP y SIN EXPERIENCIA OBLIGATORIA (recién egresado / junior / trainee) para:\n"
            f"{topic}\n\n"
            f"NO USES agregadores (Jooble, Neuvoo, Trovit, WhatJobs, OpcionEmpleo, Mitula, Worquia), ni plataformas/términos HRIS, ATS, BambooHR, Workday o Greenhouse.\n"
            f"REGLA OBLIGATORIA: Las ofertas DEBEN incluir OBLIGATORIAMENTE correo con dominio **@gmail.com** O número de WhatsApp directo. DESCARTA cualquier oferta que solo tenga enlace de postular externo o portales sin correo @gmail.com ni WhatsApp.\n"
            f"IGNORA ofertas con inglés intermedio/B2/avanzado, salario < $2.000.000 COP, presenciales en el exterior sin patrocinio de visa/reubicación, "
            f"o que exijan moto/licencia/alturas/libreta militar.\n"
            f"Para cada vacante incluye textualmente:\n"
            f"- Título exacto del cargo y nombre oficial de la empresa\n"
            f"- Nombre del reclutador o responsable de RRHH (si aparece)\n"
            f"- Ubicación (ciudad, país, modalidad) y patrocinio de visa si es exterior\n"
            f"- Salario exacto (con conversión aproximada a COP si es en USD/EUR)\n"
            f"- Fecha de publicación exacta\n"
            f"- Plataforma/fuente (ej. Get on Board, LinkedIn Jobs, Magneto, Greenhouse, Página oficial de empresa)\n"
            f"- Correo corporativo oficial y/o WhatsApp móvil oficial (si aparecen; NO los inventes)\n"
            f"- URL DIRECTA de la publicación y URL de postulación\n"
        )

        def _step_search() -> tuple[str, list[str]]:
            import time
            resp = None
            for attempt in range(3):
                try:
                    resp = self.client.models.generate_content(
                        model=self.settings.gemini_model,
                        contents=search_prompt,
                        config=types.GenerateContentConfig(
                            tools=[types.Tool(google_search=types.GoogleSearch())],
                            temperature=0.2,
                        ),
                    )
                    break
                except Exception as err:
                    if "429" in str(err) and attempt < 2:
                        time.sleep(5 * (attempt + 1))
                        continue
                    raise
            text = resp.text or "" if resp else ""
            urls: list[str] = []
            try:
                cand = resp.candidates[0]
                gm = getattr(cand, "grounding_metadata", None)
                chunks = getattr(gm, "grounding_chunks", None) or []
                for chunk in chunks:
                    web = getattr(chunk, "web", None)
                    uri = getattr(web, "uri", None) if web else None
                    title = getattr(web, "title", "") if web else ""
                    if uri:
                        urls.append(f"{title}: {uri}")
            except Exception:
                pass
            return text, urls

        grounded_text, grounding_urls = await asyncio.to_thread(_step_search)
        if not grounded_text.strip():
            return []

        extract_prompt = (
            f"FECHA ACTUAL (Colombia): {today_co}\n"
            f"NOMBRE CANDIDATO: {self.settings.candidate_name}\n\n"
            f"RESULTADOS DE GOOGLE SEARCH:\n{grounded_text}\n\n"
            f"URLS DE FUENTES ENCONTRADAS:\n" + "\n".join(grounding_urls[:25])
        )

        def _step_extract() -> VacancyBatch:
            import time
            resp = None
            for attempt in range(3):
                try:
                    resp = self.client.models.generate_content(
                        model=self.settings.gemini_model,
                        contents=extract_prompt,
                        config=types.GenerateContentConfig(
                            system_instruction=EXTRACTION_SYSTEM_INSTRUCTION,
                            response_mime_type="application/json",
                            response_schema=VacancyBatch,
                            temperature=0.1,
                        ),
                    )
                    break
                except Exception as err:
                    if "429" in str(err) and attempt < 2:
                        time.sleep(5 * (attempt + 1))
                        continue
                    raise
            if resp and resp.parsed is not None:
                return resp.parsed
            return VacancyBatch.model_validate_json(resp.text if resp else "{}")

        batch = await asyncio.to_thread(_step_extract)
        return [(v, grounded_text) for v in batch.vacancies]

    async def _search_and_extract_topic_bedrock(
        self, topic: str, today_co: str
    ) -> list[tuple[VacancyAnalysis, str]]:
        try:
            query = WEB_SEARCH_TOPIC_QUERIES[SEARCH_TOPICS.index(topic)]
        except (ValueError, IndexError):
            query = '(vacante OR empleo) Colombia ("@gmail.com" OR WhatsApp OR "wa.me")'
        candidates = await self.search_service.search_by_query(query, max_candidates=8)
        if not candidates:
            return []

        candidate_blocks: list[str] = []
        candidate_text_by_url: dict[str, str] = {}
        for index, candidate in enumerate(candidates, start=1):
            details = (
                f"RESULTADO {index}\nURL: {candidate.url}\nTÃ­tulo: {candidate.title}\n"
                f"Fragmento: {candidate.snippet}\nTexto extraÃ­do: {candidate.page_text}\n"
                f"Correos encontrados literalmente: {candidate.extracted_emails}\n"
                f"WhatsApp encontrados literalmente: {candidate.extracted_whatsapp_numbers}"
            )
            candidate_blocks.append(details)
            candidate_text_by_url[candidate.url.rstrip("/")] = details

        prompt = (
            f"Fecha actual en Colombia: {today_co}. Analiza los resultados reales siguientes.\n"
            f"Consulta laboral: {topic}\n\n"
            + "\n\n---\n\n".join(candidate_blocks)
            + "\n\nDevuelve solo JSON vÃ¡lido con esta forma: {\"vacancies\":[...]} . "
            "Cada vacante debe usar source_url exactamente igual a la URL de su resultado. "
            "No inventes correos, salarios, fechas ni requisitos."
        )
        prompt += "\n\nEsquema JSON requerido:\n" + json.dumps(
            VacancyBatch.model_json_schema(), ensure_ascii=False
        )
        grounded_text = "\n\n".join(candidate_blocks)

        def _step_extract() -> VacancyBatch:
            raw = self.bedrock.generate_text(
                prompt,
                system_instruction=EXTRACTION_SYSTEM_INSTRUCTION,
                max_tokens=4096,
                temperature=0.1,
            )
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE)
            start, end = raw.find("{"), raw.rfind("}")
            if start < 0 or end < start:
                raise ValueError("Bedrock no devolviÃ³ un objeto JSON de vacantes.")
            return VacancyBatch.model_validate_json(raw[start : end + 1])

        try:
            batch = await asyncio.to_thread(_step_extract)
        except Exception as exc:
            logger.warning("Bedrock no pudo analizar resultados para '%s': %s", topic[:65], exc)
            return []
        return [
            (
                vacancy,
                candidate_text_by_url.get(vacancy.source_url.rstrip("/"), grounded_text),
            )
            for vacancy in batch.vacancies
        ]

    async def enrich_recruiter_and_company_contacts(
        self,
        job_title: str,
        company_name: str | None,
        city: str,
    ) -> RecruiterEnrichment:
        """
        Investiga la página oficial de la empresa y perfiles públicos para encontrar:
        - Nombre del reclutador / responsable de RRHH
        - Correo corporativo oficial de selección / RRHH (verificado textualmente en Google Search)
        - WhatsApp oficial (si existe)
        - Enlace oficial de carreras / postulación directa
        """
        if not company_name or company_name.lower() in ("confidencial", "no especificada", "empresa confidencial"):
            return RecruiterEnrichment()

        if self.bedrock:
            return await self._enrich_recruiter_and_company_contacts_bedrock(
                job_title=job_title, company_name=company_name, city=city
            )

        search_prompt = (
            f"Investiga en Google Search los canales OFICIALES de contratación de la empresa '{company_name}' "
            f"(en relación con la vacante '{job_title}' en {city}):\n"
            f"1. Nombre del reclutador, Talent Acquisition o responsable de Recursos Humanos (en LinkedIn o sitio oficial).\n"
            f"2. Correo electrónico PÚBLICO terminado en **@gmail.com** del reclutador o de selección/RRHH si existe en convocatorias de '{company_name}'.\n"
            f"3. Número oficial de WhatsApp de selección/RRHH (solo si es móvil real y aparece explícitamente como WhatsApp).\n"
            f"4. URL oficial de 'Trabaja con nosotros' / página de carreras de '{company_name}'.\n"
            f"REGLA ESTRICTA: NO inventes ni deduzcas correos ni teléfonos. Si no aparece explícitamente en los resultados, di que no se encontró."
        )

        def _step_search() -> str:
            resp = self.client.models.generate_content(
                model=self.settings.gemini_model,
                contents=search_prompt,
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())],
                    temperature=0.1,
                ),
            )
            return (resp.text or "").strip()

        try:
            grounded = await asyncio.wait_for(asyncio.to_thread(_step_search), timeout=30.0)
            if not grounded:
                return RecruiterEnrichment()

            def _step_parse() -> RecruiterEnrichment:
                resp = self.client.models.generate_content(
                    model=self.settings.gemini_model,
                    contents=(
                        f"Extrae únicamente datos que aparezcan TEXTUALMENTE en el siguiente resultado "
                        f"de investigación para '{company_name}':\n\n{grounded}"
                    ),
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=RecruiterEnrichment,
                        temperature=0.0,
                    ),
                )
                if resp.parsed is not None:
                    return resp.parsed
                return RecruiterEnrichment.model_validate_json(resp.text)

            enriched = await asyncio.wait_for(asyncio.to_thread(_step_parse), timeout=20.0)

            # Verificación literal obligatoria: solo @gmail.com y verbatim en el resultado
            if enriched.official_hr_email:
                mail = enriched.official_hr_email.strip().lower()
                domain = mail.rsplit("@", 1)[-1] if "@" in mail else ""
                if (
                    "@" not in mail
                    or domain != ALLOWED_EMAIL_DOMAIN
                    or mail not in grounded.lower()
                ):
                    enriched.official_hr_email = None
                else:
                    enriched.official_hr_email = mail

            if enriched.official_whatsapp:
                digits = re.sub(r"\D", "", enriched.official_whatsapp)
                # Verificar que los últimos 7 dígitos aparezcan en el resultado real
                if len(digits) < 10 or digits[-7:] not in re.sub(r"\D", "", grounded):
                    enriched.official_whatsapp = None
                    enriched.whatsapp_explicitly_confirmed = False

            return enriched
        except Exception as exc:
            logger.debug("Enriquecimiento de empresa/reclutador falló para '%s': %s", company_name, exc)
            return RecruiterEnrichment()

    async def _enrich_recruiter_and_company_contacts_bedrock(
        self, job_title: str, company_name: str, city: str
    ) -> RecruiterEnrichment:
        query = (
            f'("{company_name}" OR {company_name}) (vacante OR empleo OR "recursos humanos") '
            f'(Gmail OR WhatsApp OR reclutador) {city}'
        )
        candidates = await self.search_service.search_by_query(query, max_candidates=5)
        if not candidates:
            return RecruiterEnrichment()
        source_text = "\n\n".join(
            f"URL: {item.url}\nTÃ­tulo: {item.title}\nFragmento: {item.snippet}\nTexto: {item.page_text}"
            for item in candidates
        )
        prompt = (
            f"Investiga solo a partir de estos resultados para la vacante '{job_title}' de '{company_name}' en {city}.\n"
            "Extrae nombre, correo @gmail.com, WhatsApp y URL oficial solo si aparecen literalmente.\n"
            "Devuelve solo JSON vÃ¡lido y sin comentarios. Esquema:\n"
            + json.dumps(RecruiterEnrichment.model_json_schema(), ensure_ascii=False)
            + f"\n\nRESULTADOS:\n{source_text}"
        )

        def _parse() -> RecruiterEnrichment:
            raw = self.bedrock.generate_text(
                prompt,
                system_instruction="No inventes ni deduzcas datos de contacto.",
                max_tokens=1400,
                temperature=0.0,
            )
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE)
            start, end = raw.find("{"), raw.rfind("}")
            if start < 0 or end < start:
                return RecruiterEnrichment()
            return RecruiterEnrichment.model_validate_json(raw[start : end + 1])

        try:
            enriched = await asyncio.to_thread(_parse)
        except Exception as exc:
            logger.warning("Error investigando contactos con Bedrock para '%s': %s", company_name, exc)
            return RecruiterEnrichment()

        corpus = source_text.lower()
        if enriched.official_hr_email:
            mail = enriched.official_hr_email.strip().lower()
            if not mail.endswith("@gmail.com") or mail not in corpus:
                enriched.official_hr_email = None
            else:
                enriched.official_hr_email = mail
        if enriched.official_whatsapp:
            digits = re.sub(r"\D", "", enriched.official_whatsapp)
            if len(digits) < 10 or digits[-7:] not in re.sub(r"\D", "", source_text):
                enriched.official_whatsapp = None
                enriched.whatsapp_explicitly_confirmed = False
        return enriched

    async def find_whatsapp_fallback(
        self,
        job_title: str,
        company_name: str | None,
        city: str,
    ) -> str | None:
        """Busca WhatsApp oficial de contacto laboral para el botón manual en Discord."""
        enriched = await self.enrich_recruiter_and_company_contacts(job_title, company_name, city)
        if enriched.official_whatsapp:
            return normalize_colombian_whatsapp(enriched.official_whatsapp)
        return None

    def _post_validate(
        self,
        analysis: VacancyAnalysis,
        grounded_text: str = "",
    ) -> VacancyAnalysis:
        """Reglas deterministas de respaldo sobre la salida de Gemini."""
        if not analysis.is_relevant:
            return analysis

        if analysis.requires_experience:
            analysis.is_relevant = False
            analysis.rejection_reason = "Requiere experiencia previa obligatoria."
            return analysis

        if analysis.requires_unavailable_credentials:
            analysis.is_relevant = False
            analysis.rejection_reason = (
                "Exige moto, licencia de conducción, curso de alturas o libreta militar."
            )
            return analysis

        if analysis.requires_intermediate_or_advanced_english:
            analysis.is_relevant = False
            analysis.rejection_reason = (
                "Exige inglés intermedio/avanzado o la oferta no está en español."
            )
            return analysis

        if analysis.is_onsite_abroad_without_visa:
            analysis.is_relevant = False
            analysis.rejection_reason = (
                "Puesto presencial/híbrido en el exterior sin patrocinio de visa y reubicación."
            )
            return analysis

        if not analysis.is_technical_role:
            analysis.is_relevant = False
            analysis.rejection_reason = "Cargo operativo no alineado con la carrera."
            return analysis

        if analysis.salary_cop_min is not None and analysis.salary_cop_min < MIN_SALARY_COP:
            analysis.is_relevant = False
            analysis.rejection_reason = (
                f"Salario inferior a $2.000.000 COP (${analysis.salary_cop_min:,})."
            )
            return analysis

        if analysis.estimated_age_days is not None and analysis.estimated_age_days > 15:
            analysis.is_relevant = False
            analysis.rejection_reason = (
                f"Vacante vencida ({analysis.estimated_age_days} días > 15)."
            )
            return analysis

        # Bloquear agregadores no confiables y resultados con HRIS, ATS, BambooHR, Workday o Greenhouse
        src_lower = (analysis.source_url or "").lower()
        apply_lower = (analysis.apply_url or "").lower()
        combined_meta = f"{src_lower} {apply_lower} {(analysis.source_platform or '').lower()} {(analysis.job_title or '').lower()}"
        if any(bad in src_lower or bad in apply_lower for bad in BLOCKED_AGGREGATOR_DOMAINS):
            analysis.is_relevant = False
            analysis.rejection_reason = "Agregador no confiable bloqueado."
            return analysis

        if any(term in combined_meta for term in BLOCKED_HRIS_ATS_TERMS) or BLOCKED_HRIS_ATS_WORDS.search(combined_meta):
            analysis.is_relevant = False
            analysis.rejection_reason = "Excluido por término/plataforma HRIS/ATS/BambooHR/Workday/Greenhouse."
            return analysis

        # Validar correo si existe (SOLO @gmail.com + literal en grounded_text)
        candidate_email = analysis.contact_email or (
            analysis.contact_value if analysis.contact_type == "email" else None
        )
        if candidate_email:
            mail = candidate_email.strip().lower()
            domain = mail.rsplit("@", 1)[-1] if "@" in mail else ""
            if (
                "@" not in mail
                or domain != ALLOWED_EMAIL_DOMAIN
                or (grounded_text and mail not in grounded_text.lower())
            ):
                analysis.contact_email = None
                if analysis.contact_type == "email":
                    analysis.contact_type = "portal" if analysis.source_url.startswith("http") else "none"
                    analysis.contact_value = analysis.apply_url or analysis.source_url
            else:
                analysis.contact_email = mail
                if analysis.contact_type == "email":
                    analysis.contact_value = mail

        # Validar WhatsApp si existe
        candidate_wa = analysis.backup_whatsapp or (
            analysis.contact_value if analysis.contact_type == "whatsapp" else None
        )
        if candidate_wa:
            norm_wa = normalize_colombian_whatsapp(candidate_wa)
            if norm_wa and grounded_text and norm_wa[-7:] in re.sub(r"\D", "", grounded_text):
                analysis.backup_whatsapp = norm_wa
                if analysis.contact_type == "whatsapp":
                    analysis.contact_value = norm_wa
            else:
                analysis.backup_whatsapp = None
                analysis.whatsapp_explicitly_confirmed = False
                if analysis.contact_type == "whatsapp":
                    analysis.contact_type = "portal" if analysis.source_url.startswith("http") else "none"
                    analysis.contact_value = analysis.apply_url or analysis.source_url

        # REGLA ESTRICTA DEL USUARIO: NADA de vacantes de postular externo.
        # Debe tener OBLIGATORIAMENTE correo @gmail.com o WhatsApp directo.
        if not analysis.contact_email and not analysis.backup_whatsapp:
            analysis.is_relevant = False
            analysis.rejection_reason = "Descartada: No tiene correo @gmail.com ni WhatsApp directo (postulación externa rechazada)."
            return analysis

        if not analysis.apply_url and analysis.source_url.startswith("http"):
            analysis.apply_url = analysis.source_url

        if len(analysis.draft_message) > 280:
            analysis.draft_message = analysis.draft_message[:277].rstrip() + "..."

        if not analysis.salary or not analysis.salary.strip():
            analysis.salary = "No especificado en la oferta"

        return analysis

    @staticmethod
    def _bucket_reason(reason: str | None) -> str:
        if not reason:
            return "No cumple criterios generales"
        low = reason.lower()
        if "salario" in low:
            return "Salario < $2.000.000 COP"
        if "inglés" in low or "idioma" in low or "español" in low:
            return "Inglés intermedio/avanzado u otro idioma"
        if "visa" in low or "reubicación" in low:
            return "Exterior sin patrocinio de visa/reubicación"
        if "experiencia" in low:
            return "Exige experiencia previa obligatoria"
        if "moto" in low or "licencia" in low or "alturas" in low or "libreta" in low:
            return "Exige moto/licencia/alturas/libreta militar"
        if "agregador" in low:
            return "Agregador no confiable bloqueado"
        if "vencida" in low or "15" in low:
            return "Vacante vencida (>15 días)"
        if "operativo" in low:
            return "Cargo no alineado con la carrera"
        return reason[:60]
