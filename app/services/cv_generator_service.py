import asyncio
import logging
import re
import unicodedata
from pathlib import Path

from fpdf import FPDF
from google import genai
from google.genai import types

from app.config import Settings
from app.services.bedrock_service import BedrockService

logger = logging.getLogger(__name__)

CV_BASE_PATH = Path(__file__).resolve().parent.parent / "resources" / "cv_base.md"


class ATSResumePDF(FPDF):
    def __init__(self) -> None:
        super().__init__(format="Letter")
        self.set_margins(15, 14, 15)
        self.set_auto_page_break(auto=True, margin=14)


def clean_md_for_pdf(text: str) -> str:
    text = re.sub(r"\*\*(.*?)\*\*", r"\1", text)
    text = re.sub(r"\*(.*?)\*", r"\1", text)
    text = re.sub(r"`(.*?)`", r"\1", text)

    replacements = {
        "\u2013": "-",
        "\u2014": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "-",
        "\u2026": "...",
        "\u00a0": " ",
    }
    for char, rep in replacements.items():
        text = text.replace(char, rep)

    # Asegurar enlaces interactivos limpios en una sola pasada (sin doble anidación)
    link_pattern = re.compile(
        r"(\[[^\]]+\]\([^)]+\))"
        r"|(https?://[^\s|)]+)"
        r"|((?:www\.)?linkedin\.com/[^\s|)]+)"
        r"|((?:www\.)?github\.com/[^\s|)]+)"
        r"|(mariodev\.online)"
    )

    def _replace_link(match: re.Match) -> str:
        if match.group(1):
            return match.group(1)
        raw_url = match.group(0).rstrip(".,;")
        full_url = raw_url if raw_url.startswith("http") else f"https://{raw_url}"
        display = re.sub(r"^https?://(?:www\.)?", "", full_url).rstrip("/")
        return f"[{display}]({full_url})"

    text = link_pattern.sub(_replace_link, text)

    # Garantizar compatibilidad estricta con Latin-1 (Helvetica estándar de fpdf2)
    text = text.encode("latin-1", "ignore").decode("latin-1")
    return text.strip()


def render_markdown_to_pdf_bytes(markdown_text: str) -> bytes:
    """Convierte el CV en Markdown formato ATS a bytes de PDF (basado en App_CV/generar_pdf.py)."""
    lines = markdown_text.splitlines()
    pdf = ATSResumePDF()
    pdf.add_page()

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("```"):
            if not line:
                pdf.ln(2)
            continue

        if line.startswith("# "):
            pdf.set_font("Helvetica", "B", 15)
            pdf.cell(
                0, 8, clean_md_for_pdf(line[2:]), new_x="LMARGIN", new_y="NEXT", align="C"
            )
        elif line.startswith("## "):
            pdf.ln(2)
            pdf.set_font("Helvetica", "B", 11)
            pdf.cell(
                0, 6, clean_md_for_pdf(line[3:]).upper(), new_x="LMARGIN", new_y="NEXT"
            )
            y = pdf.get_y()
            pdf.line(15, y, 200, y)
            pdf.ln(2)
        elif line.startswith("### "):
            pdf.ln(1)
            pdf.set_font("Helvetica", "B", 10)
            pdf.multi_cell(0, 5, clean_md_for_pdf(line[4:]), new_x="LMARGIN", new_y="NEXT")
        elif line.startswith("- "):
            pdf.set_font("Helvetica", "", 9.5)
            pdf.set_x(18)
            cleaned = clean_md_for_pdf(line[2:])
            if cleaned:
                has_link = bool(re.search(r"\[.*?\]\(.*?\)", cleaned))
                pdf.multi_cell(
                    0, 4.8, f"- {cleaned}", new_x="LMARGIN", new_y="NEXT", markdown=has_link
                )
        else:
            pdf.set_font("Helvetica", "", 9.5)
            cleaned = clean_md_for_pdf(line)
            if cleaned:
                has_link = bool(re.search(r"\[.*?\]\(.*?\)", cleaned))
                pdf.multi_cell(
                    0, 4.8, cleaned, new_x="LMARGIN", new_y="NEXT", markdown=has_link
                )

    raw_output = pdf.output()
    return bytes(raw_output)


def build_safe_cv_filename(job_title: str, company_name: str | None = None) -> str:
    label = company_name or job_title or "Vacante"
    normalized = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^A-Za-z0-9]+", "_", normalized).strip("_")[:35] or "Vacante"
    return f"CV_Adaptado_{slug}.pdf"


TECHNICAL_CV_SYSTEM_PROMPT = """
Eres el generador de CV en formato ATS del proyecto App_CV para [[CANDIDATE_NAME]].
Debes generar un CV en Markdown limpio (una sola columna, texto plano, sin tablas ni emojis) adaptado exactamente a la vacante entregada, usando como ÚNICA fuente de verdad el perfil base adjunto.

REGLAS OBLIGATORIAS:
1. NUNCA inventes experiencia, empresas, fechas ni métricas que no estén en el perfil base.
2. Voz narrativa obligatoria: primera persona del singular implícita (sin usar "yo"): usa verbos en pasado para experiencias finalizadas (Desarrollé, Implementé, Desplegué, Diagnostiqué) y presente para el perfil actual. PROHIBIDO tercera persona.
3. Estructura obligatoria:
   - `# [[CANDIDATE_NAME]]`
   - Línea de contacto EXACTA (no cambies la ciudad ni dupliques enlaces):
     `[[CONTACT_LINE]]`
   - `## Perfil Profesional` (3-4 líneas integrando palabras clave reales de la vacante y mencionando su **Tarjeta Profesional de Ingeniero Electrónico vigente** — YA EXPEDIDA; PROHIBIDO escribir "en trámite").
   - `## Habilidades Técnicas` (agrupadas limpiamente según el cargo).
   - `## Experiencia y Proyectos Relevantes` (prioriza y reordena los proyectos del perfil base más pertinentes a la vacante manteniendo sus métricas reales intactas).
   - `## Educación y Certificaciones` (incluye únicamente las 4-6 certificaciones más relevantes al cargo).
   - `## Idiomas`
4. Devuelve ÚNICAMENTE el Markdown del CV, sin comentarios adicionales ni bloques ```markdown.
"""

OPERATIVE_CV_SYSTEM_PROMPT = """
Eres un redactor de hojas de vida en Colombia para cargos operativos/generales (logística, bodega, producción, empaque, comercio, punto de venta, servicios generales).
Debes generar un CV corto, limpio y honesto en Markdown (1 página, formato ATS una sola columna, sin tablas ni emojis) adaptado a la vacante para [[CANDIDATE_NAME]], tomando hechos reales del perfil base SIN parecer sobrecalificado.

REGLAS OBLIGATORIAS:
1. NO menciones programación avanzada, Java, Spring Boot, ciberseguridad, red team, IA ni GitHub/Portafolio para evitar parecer sobrecalificado en un cargo operativo.
2. Destaca: disponibilidad inmediata, responsabilidad, orden, atención al cliente, manejo de computador/Excel/herramientas básicas, soporte técnico general y trabajo en equipo.
3. NUNCA inventes empleos ni fechas. Usa primera persona del singular implícita.
4. Estructura:
   - `# [[CANDIDATE_NAME]]`
   - Línea de contacto EXACTA:
     `[[CONTACT_LINE]]`
   - `## Perfil` (3 líneas claras orientadas a cumplimiento, puntualidad, aprendizaje rápido y disposición).
   - `## Habilidades` (organización, inventario/apoyo operativo, atención al cliente, manejo básico de computadores e impresoras, trabajo bajo presión).
   - `## Experiencia y Actividades` (pasantía en Corporación Tomasa García enfocada en apoyo operativo/atención de requerimientos, soporte técnico independiente de equipos y proyectos colaborativos).
   - `## Formación` (Bachiller / Formación técnica y profesional en curso/egresado según convenga sin sobrecargar).
5. Devuelve ÚNICAMENTE el Markdown del CV, sin comentarios adicionales ni bloques ```markdown.
"""


class CVGeneratorService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.cv_base_text = (
            settings.cv_base_markdown
            or (CV_BASE_PATH.read_text(encoding="utf-8") if CV_BASE_PATH.is_file() else "")
        )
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

    async def generate_adapted_cv_markdown(
        self,
        job_title: str,
        company_name: str | None,
        city: str,
        summary: str,
        is_technical_role: bool,
    ) -> str:
        """Genera el Markdown del CV adaptado específicamente a la vacante."""
        system_prompt = (
            TECHNICAL_CV_SYSTEM_PROMPT if is_technical_role else OPERATIVE_CV_SYSTEM_PROMPT
        )
        contact_parts = [self.settings.candidate_location]
        if self.settings.candidate_phone:
            contact_parts.append(self.settings.candidate_phone)
        if self.settings.gmail_sender_email:
            contact_parts.append(self.settings.gmail_sender_email)
        if is_technical_role:
            for label, value in (
                ("LinkedIn", self.settings.candidate_linkedin),
                ("GitHub", self.settings.candidate_github),
                ("Portafolio", self.settings.candidate_portfolio),
            ):
                if value:
                    contact_parts.append(f"[{label}]({value})")
        contact_line = " | ".join(contact_parts)
        system_prompt = system_prompt.replace("[[CANDIDATE_NAME]]", self.settings.candidate_name)
        system_prompt = system_prompt.replace("[[CONTACT_LINE]]", contact_line)
        user_prompt = (
            f"VACANTE OBJETIVO:\n"
            f"- Cargo: {job_title}\n"
            f"- Empresa: {company_name or 'No especificada'}\n"
            f"- Ciudad: {city}\n"
            f"- Resumen / Requisitos: {summary}\n\n"
            f"PERFIL BASE (ÚNICA FUENTE DE VERDAD):\n{self.cv_base_text}"
        )

        def _call() -> str:
            if self.bedrock:
                return self.bedrock.generate_text(
                    user_prompt,
                    system_instruction=system_prompt,
                    max_tokens=4096,
                    temperature=0.2,
                )
            resp = self.client.models.generate_content(
                model=self.settings.gemini_model,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=0.2,
                ),
            )
            return (resp.text or "").strip()

        markdown = await asyncio.to_thread(_call)
        # Limpiar posibles cercas de código si el modelo las incluyó
        markdown = re.sub(r"^```(?:markdown|md)?\s*", "", markdown)
        markdown = re.sub(r"\s*```$", "", markdown)
        return markdown.strip()
