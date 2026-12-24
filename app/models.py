from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, Field

ContactType = Literal["email", "whatsapp", "portal", "none"]
CVChoice = Literal["CV_Tecnico_Ingenieria.pdf", "CV_Operativo_General.pdf"]
VacancyStatus = Literal["pending", "sent", "discarded", "error"]


class RawSearchCandidate(BaseModel):
    url: str
    title: str
    snippet: str
    page_text: str = ""
    extracted_emails: list[str] = Field(default_factory=list)
    extracted_whatsapp_numbers: list[str] = Field(default_factory=list)


class VacancyAnalysis(BaseModel):
    source_url: str = Field(
        default="",
        description="URL directa a la publicación original de la oferta.",
    )
    apply_url: Optional[str] = Field(
        default=None,
        description="URL directa de postulación (ATS oficial, formulario de la empresa o portal) si es distinta a source_url.",
    )
    source_platform: str = Field(
        default="Portal oficial",
        description="Fuente de donde se obtuvo la vacante (ej. 'Get on Board', 'LinkedIn Jobs', 'Magneto', 'Wellfound', 'Greenhouse ATS', 'Página oficial de empresa').",
    )
    is_relevant: bool = Field(
        description="True solo si la vacante cumple perfil técnico, idioma español sin inglés intermedio/avanzado, salario >= $2M COP, vigencia y ubicación/visa."
    )
    rejection_reason: Optional[str] = Field(
        default=None,
        description="Motivo breve si is_relevant es False.",
    )
    is_technical_role: bool = Field(
        description="True si es cargo de ingeniería, telecomunicaciones, TI, soporte técnico, mantenimiento, automatización, software, ciberseguridad o datos."
    )
    requires_experience: bool = Field(
        default=False,
        description="True si exige experiencia previa obligatoria (1 año o más, o 6+ meses estrictamente obligatorios).",
    )
    requires_unavailable_credentials: bool = Field(
        default=False,
        description="True si exige moto/vehículo propio, licencia de conducción, curso de alturas o libreta militar definida obligatoria.",
    )
    requires_intermediate_or_advanced_english: bool = Field(
        default=False,
        description="True si la oferta NO está en español o exige inglés intermedio (B1+/B2), avanzado (C1/C2), conversacional, fluido o bilingüe.",
    )
    is_onsite_abroad_without_visa: bool = Field(
        default=False,
        description="True si es presencial o híbrido fuera de Colombia y NO ofrece patrocinio de visa y reubicación.",
    )
    estimated_age_days: Optional[int] = Field(
        default=None,
        description="Antigüedad estimada en días desde la publicación según el texto. Null si no aparece fecha.",
    )
    published_date_label: str = Field(
        default="Reciente",
        description="Fecha de publicación o antigüedad legible (ej. 'Hace 1 día', '2026-12-15', 'Últimas 48h').",
    )
    job_title: str = Field(description="Nombre claro del cargo.")
    company_name: Optional[str] = Field(
        default=None,
        description="Nombre oficial de la empresa contratante.",
    )
    recruiter_name: Optional[str] = Field(
        default=None,
        description="Nombre del reclutador, encargado de selección o responsable de RRHH si aparece en la publicación.",
    )
    city: str = Field(description="Ubicación (ciudad, país y modalidad: Remoto/Híbrido/Presencial).")
    salary: str = Field(
        default="No especificado en la oferta",
        description="Salario exacto (con conversión aproximada a COP si viene en USD/EUR u otra divisa).",
    )
    salary_cop_min: Optional[int] = Field(
        default=None,
        description="Salario mensual mínimo convertido a pesos colombianos (entero, ej. 2500000). Null si no se indica cifra.",
    )
    summary_3_lines: str = Field(
        description="Descripción breve del puesto (máximo 3 líneas) incluyendo salario, funciones clave y requisitos."
    )
    contact_type: ContactType = Field(
        description="'email' si hay correo corporativo, 'whatsapp' si hay WhatsApp real, 'portal' si se postula por enlace oficial directo sin correo/WA en la oferta, 'none' si no hay ningún canal."
    )
    contact_value: str = Field(
        default="",
        description="Correo corporativo limpio, número de WhatsApp internacional o URL de postulación según contact_type.",
    )
    contact_email: Optional[str] = Field(
        default=None,
        description="Correo corporativo del reclutador o de selección/RRHH si aparece textualmente en la oferta.",
    )
    backup_whatsapp: Optional[str] = Field(
        default=None,
        description="Número de WhatsApp móvil con código de país (ej. 573001234567) SOLO si aparece explícitamente como WhatsApp o móvil de contacto.",
    )
    whatsapp_explicitly_confirmed: bool = Field(
        default=False,
        description="True SOLO si la publicación incluye un enlace wa.me / api.whatsapp.com o indica explícitamente 'WhatsApp' junto al número.",
    )
    selected_cv: CVChoice = Field(
        default="CV_Tecnico_Ingenieria.pdf",
        description="CV_Tecnico_Ingenieria.pdf para cargos de ingeniería/TI/telecomunicaciones.",
    )
    email_subject: str = Field(
        default="Postulación a vacante",
        description="Asunto corto y natural para el correo electrónico.",
    )
    draft_message: str = Field(
        default="",
        description="Mensaje muy corto, natural y humanizado (máximo 260 caracteres) listo para enviar.",
    )


class VacancyRecord(BaseModel):
    vacancy_id: str
    url: str
    apply_url: Optional[str] = None
    source_platform: str = "Portal oficial"
    job_title: str
    company_name: Optional[str] = None
    recruiter_name: Optional[str] = None
    city: str
    salary: str = "No especificado en la oferta"
    summary_3_lines: str
    published_date_label: str
    vacancy_status_label: str = "Vigente"
    estimated_age_days: Optional[int] = None
    is_technical_role: bool = True
    contact_type: ContactType
    contact_value: str
    contact_email: Optional[str] = None
    email_verification_status: str = "no_disponible"
    email_verification_detail: str = "Sin correo registrado"
    whatsapp_number: Optional[str] = None
    whatsapp_url: Optional[str] = None
    whatsapp_verification_status: str = "no_disponible"
    whatsapp_verification_detail: str = "Sin WhatsApp registrado"
    url_verification_status: str = "no_verificado"
    url_verification_detail: str = "Sin verificar"
    selected_cv: CVChoice = "CV_Tecnico_Ingenieria.pdf"
    adapted_cv_filename: Optional[str] = None
    adapted_cv_markdown: Optional[str] = None
    email_subject: str
    draft_message: str
    status: VacancyStatus = "pending"
    discord_message_id: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    error_detail: Optional[str] = None
