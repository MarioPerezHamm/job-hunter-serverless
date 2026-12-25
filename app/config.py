from functools import lru_cache
import json

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Seguridad y configuración general
    scheduler_secret_token: str = ""
    cv_dir: str = "/cv"
    daily_vacancy_limit: int = 20

    # Google Cloud / Firestore
    gcp_project_id: str = ""
    firestore_database: str = "(default)"

    # AWS runtime
    storage_backend: str = "firestore"
    ai_provider: str = "gemini"
    aws_region: str = "us-east-2"
    aws_secrets_arn: str = ""
    vacancies_table: str = "job-hunter-vacancies"
    seen_urls_table: str = "job-hunter-seen-urls"
    bedrock_model_id: str = "amazon.nova-lite-v1:0"
    search_provider: str = "google_cse"

    # Google Custom Search JSON API
    google_cse_api_key: str = ""
    google_cse_cx: str = ""

    # Gemini AI (google-genai / Vertex AI)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3-flash-preview"
    vertex_location: str = "global"

    # Discord Bot & HTTP Interactions
    discord_bot_token: str = ""
    discord_public_key: str = ""
    discord_channel_id: str = ""

    # Gmail SMTP (Contraseña de Aplicación)
    gmail_sender_email: str = ""
    gmail_app_password: str = ""
    candidate_name: str = "Candidato"
    candidate_phone: str = ""
    candidate_location: str = "Colombia"
    candidate_linkedin: str = ""
    candidate_github: str = ""
    candidate_portfolio: str = ""

    # Verifalia REST API (Autenticación Básica — 25 verificaciones gratis/día)
    verifalia_username: str = ""
    verifalia_password: str = ""

    # La versión AWS obtiene el perfil base privado desde Secrets Manager.
    cv_base_markdown: str = ""


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    if not settings.aws_secrets_arn:
        return settings

    # La identidad de ejecución de Lambda obtiene la configuración privada; no se
    # guardan secretos ni el perfil personal en variables de entorno del despliegue.
    import boto3

    response = boto3.client(
        "secretsmanager", region_name=settings.aws_region
    ).get_secret_value(SecretId=settings.aws_secrets_arn)
    secret_values = json.loads(response["SecretString"])
    values = settings.model_dump()
    for key, value in secret_values.items():
        normalized_key = key.lower()
        if normalized_key in values:
            values[normalized_key] = value
    return Settings(**values)
