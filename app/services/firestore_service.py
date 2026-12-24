import hashlib
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlparse, urlunparse

from google.cloud import firestore

from app.config import Settings
from app.models import VacancyRecord, VacancyStatus


def normalize_url(url: str) -> str:
    parsed = urlparse(url.strip())
    clean = parsed._replace(fragment="")
    return urlunparse(clean).rstrip("/")


def hash_url(url: str) -> str:
    return hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()


class FirestoreService:
    def __init__(self, settings: Settings) -> None:
        self.db = firestore.AsyncClient(
            project=settings.gcp_project_id or None,
            database=settings.firestore_database,
        )
        self.seen_collection = self.db.collection("seen_urls")
        self.vacancies_collection = self.db.collection("vacancies")

    async def is_url_seen(self, url: str) -> bool:
        doc_ref = self.seen_collection.document(hash_url(url))
        snap = await doc_ref.get()
        return snap.exists

    async def mark_url_seen(
        self,
        url: str,
        relevant: bool,
        reason: Optional[str] = None,
    ) -> None:
        doc_ref = self.seen_collection.document(hash_url(url))
        await doc_ref.set(
            {
                "url": normalize_url(url),
                "relevant": relevant,
                "reason": reason,
                "checked_at": datetime.now(timezone.utc),
            }
        )

    async def save_vacancy(self, record: VacancyRecord) -> None:
        doc_ref = self.vacancies_collection.document(record.vacancy_id)
        await doc_ref.set(record.model_dump())

    async def get_vacancy(self, vacancy_id: str) -> Optional[VacancyRecord]:
        doc_ref = self.vacancies_collection.document(vacancy_id)
        snap = await doc_ref.get()
        if not snap.exists:
            return None
        return VacancyRecord.model_validate(snap.to_dict())

    async def update_vacancy_status(
        self,
        vacancy_id: str,
        status: VacancyStatus,
        discord_message_id: Optional[str] = None,
        error_detail: Optional[str] = None,
    ) -> None:
        doc_ref = self.vacancies_collection.document(vacancy_id)
        update_data: dict = {
            "status": status,
            "updated_at": datetime.now(timezone.utc),
        }
        if discord_message_id is not None:
            update_data["discord_message_id"] = discord_message_id
        if error_detail is not None:
            update_data["error_detail"] = error_detail
        await doc_ref.update(update_data)
