import asyncio
import hashlib
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlparse, urlunparse

import boto3

from app.config import Settings
from app.models import VacancyRecord, VacancyStatus


def normalize_url(url: str) -> str:
    parsed = urlparse(url.strip())
    return urlunparse(parsed._replace(fragment="")).rstrip("/")


def hash_url(url: str) -> str:
    return hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()


class DynamoDBService:
    """DynamoDB implementation of the persistence operations used by the app."""

    def __init__(self, settings: Settings) -> None:
        resource = boto3.resource("dynamodb", region_name=settings.aws_region)
        self.vacancies = resource.Table(settings.vacancies_table)
        self.seen_urls = resource.Table(settings.seen_urls_table)

    async def is_url_seen(self, url: str) -> bool:
        return await asyncio.to_thread(self._is_url_seen, url)

    def _is_url_seen(self, url: str) -> bool:
        response = self.seen_urls.get_item(Key={"url_hash": hash_url(url)}, ConsistentRead=True)
        return "Item" in response

    async def mark_url_seen(
        self,
        url: str,
        relevant: bool,
        reason: Optional[str] = None,
    ) -> None:
        item = {
            "url_hash": hash_url(url),
            "url": normalize_url(url),
            "relevant": relevant,
            "reason": reason,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
        await asyncio.to_thread(self.seen_urls.put_item, Item=item)

    async def save_vacancy(self, record: VacancyRecord) -> None:
        item = record.model_dump(mode="json")
        await asyncio.to_thread(self.vacancies.put_item, Item=item)

    async def get_vacancy(self, vacancy_id: str) -> Optional[VacancyRecord]:
        response = await asyncio.to_thread(
            self.vacancies.get_item,
            Key={"vacancy_id": vacancy_id},
            ConsistentRead=True,
        )
        item = response.get("Item")
        return VacancyRecord.model_validate(item) if item else None

    async def update_vacancy_status(
        self,
        vacancy_id: str,
        status: VacancyStatus,
        discord_message_id: Optional[str] = None,
        error_detail: Optional[str] = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        names = {"#status": "status", "#updated": "updated_at"}
        values: dict[str, object] = {":status": status, ":updated": now}
        update = "SET #status = :status, #updated = :updated"
        if discord_message_id is not None:
            names["#message"] = "discord_message_id"
            values[":message"] = discord_message_id
            update += ", #message = :message"
        if error_detail is not None:
            names["#error"] = "error_detail"
            values[":error"] = error_detail
            update += ", #error = :error"
        await asyncio.to_thread(
            self.vacancies.update_item,
            Key={"vacancy_id": vacancy_id},
            UpdateExpression=update,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
