import asyncio
import smtplib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

from app.config import Settings
from app.models import CVChoice

ALLOWED_CVS: set[str] = {
    "CV_Tecnico_Ingenieria.pdf",
    "CV_Operativo_General.pdf",
}


class EmailService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def send_application_email(
        self,
        to_email: str,
        subject: str,
        body: str,
        cv_filename: CVChoice,
        pdf_bytes: bytes | None = None,
        attachment_filename: str | None = None,
    ) -> str:
        """Envía correo vía Gmail SMTP adjuntando el PDF adaptado (o el PDF base como respaldo)."""
        if pdf_bytes is not None:
            final_pdf_bytes = pdf_bytes
            final_filename = attachment_filename or cv_filename
        else:
            if cv_filename not in ALLOWED_CVS:
                raise ValueError(f"Archivo de CV no permitido: {cv_filename}")
            cv_path = Path(self.settings.cv_dir) / cv_filename
            if not cv_path.is_file():
                raise FileNotFoundError(
                    f"No se encontró el archivo PDF en el contenedor: {cv_path}"
                )
            final_pdf_bytes = await asyncio.to_thread(cv_path.read_bytes)
            final_filename = cv_filename

        body_clean = body.strip()
        closing_lines = [
            "",
            "Adjunto mi hoja de vida en formato PDF para su revisión. Quedo atento a cualquier inquietud o proceso de entrevista.",
            "",
            "Cordialmente,",
            f"{self.settings.candidate_name}",
        ]
        if self.settings.candidate_phone:
            closing_lines.append(f"Tel/WhatsApp: {self.settings.candidate_phone}")
        if self.settings.candidate_linkedin:
            closing_lines.append(f"LinkedIn: {self.settings.candidate_linkedin}")
        full_body = body_clean + "\n" + "\n".join(closing_lines)

        sender_domain = self.settings.gmail_sender_email.split("@")[-1] or "gmail.com"
        msg = EmailMessage()
        msg["From"] = f"{self.settings.candidate_name} <{self.settings.gmail_sender_email}>"
        msg["To"] = to_email
        msg["Reply-To"] = self.settings.gmail_sender_email
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain=sender_domain)
        msg.set_content(full_body)

        msg.add_attachment(
            final_pdf_bytes,
            maintype="application",
            subtype="pdf",
            filename=final_filename,
        )

        def _send_smtp() -> None:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10) as smtp:
                smtp.login(
                    self.settings.gmail_sender_email,
                    self.settings.gmail_app_password.replace(" ", ""),
                )
                smtp.send_message(msg)

        await asyncio.to_thread(_send_smtp)
        return final_filename
