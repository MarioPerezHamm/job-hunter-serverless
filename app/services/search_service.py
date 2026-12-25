import asyncio
import logging
import re
from urllib.parse import urlparse

import boto3
import httpx
from botocore.config import Config
from bs4 import BeautifulSoup

from app.config import Settings
from app.models import RawSearchCandidate

logger = logging.getLogger(__name__)

GOOGLE_CSE_ENDPOINT = "https://www.googleapis.com/customsearch/v1"

SEARCH_QUERIES: list[str] = [
    '(vacante OR empleo) (Colombia OR Remoto) ("soporte técnico" OR telecomunicaciones OR "ingeniero electronico" OR "desarrollador junior") ("@gmail.com" OR whatsapp OR "wa.me")',
    '(vacante OR empleo) ("enviar hoja de vida" OR "envia tu cv") ("soporte ti" OR "desarrollador" OR redes OR electronica) ("@gmail.com" OR "wa.me")',
    '(vacante OR empleo) (Palmira OR Cali OR Armenia OR Quindío OR Bogotá) ("soporte técnico" OR telecomunicaciones OR mantenimiento OR "sistemas") ("@gmail.com" OR whatsapp OR "wa.me")',
]

EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
WA_LINK_REGEX = re.compile(r"(?:wa\.me/|whatsapp\.com/send\?phone=)\+?(\d{10,13})", re.IGNORECASE)
CO_MOBILE_REGEX = re.compile(r"(?:\+?57[\s\-]?)?(3\d{2}[\s\-]?\d{3}[\s\-]?\d{4})")

IGNORED_EMAIL_DOMAINS = {
    "example.com",
    "sentry.io",
    "wixpress.com",
    "schema.org",
    "w3.org",
}


def normalize_colombian_whatsapp(raw_number: str) -> str | None:
    """Normaliza números de WhatsApp de Colombia (573...) o internacionales con código de país (10-15 dígitos)."""
    digits = re.sub(r"\D", "", raw_number)
    if len(digits) == 10 and digits.startswith("3"):
        return f"57{digits}"
    if len(digits) == 12 and digits.startswith("573"):
        return digits
    # Números internacionales con código de país (ej. España 34..., México 52..., Chile 56..., Perú 51..., Ecuador 593..., EE.UU. 1...)
    if 10 <= len(digits) <= 15 and not digits.startswith("0"):
        return digits
    return None


def extract_contacts_from_text(text: str) -> tuple[list[str], list[str]]:
    emails: list[str] = []
    for match in EMAIL_REGEX.findall(text):
        email = match.lower().strip(".,;:)")
        domain = email.split("@")[-1]
        # REGLA ESTRICTA: Solo correos con dominio @gmail.com
        if domain == "gmail.com" and email not in emails:
            emails.append(email)

    whatsapp_numbers: list[str] = []
    for raw in WA_LINK_REGEX.findall(text) + CO_MOBILE_REGEX.findall(text):
        normalized = normalize_colombian_whatsapp(raw)
        if normalized and normalized not in whatsapp_numbers:
            whatsapp_numbers.append(normalized)

    return emails[:5], whatsapp_numbers[:5]


class SearchService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.agentcore = (
            boto3.client(
                "bedrock-agentcore",
                region_name=settings.aws_region,
                config=Config(retries={"max_attempts": 4, "mode": "adaptive"}),
            )
            if settings.search_provider.strip().lower() == "agentcore"
            else None
        )

    async def search_vacancies(self, max_candidates: int = 35) -> list[RawSearchCandidate]:
        """Busca vacantes con el proveedor configurado y extrae texto/contactos."""
        candidates: list[RawSearchCandidate] = []
        seen_in_batch: set[str] = set()

        async with httpx.AsyncClient(
            timeout=httpx.Timeout(10.0),
            follow_redirects=True,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (compatible; JobSearchBot/1.0; +https://cloud.google.com/run)"
                )
            },
        ) as client:
            for query in SEARCH_QUERIES:
                if len(candidates) >= max_candidates:
                    break

                items = await self._query(client, query)
                for item in items:
                    url = item.get("link", "").strip()
                    if not url or url in seen_in_batch:
                        continue
                    seen_in_batch.add(url)

                    title = item.get("title", "")
                    snippet = item.get("snippet", "")
                    page_text = await self._fetch_page_text(client, url)

                    combined = f"{title}\n{snippet}\n{page_text}"
                    emails, wa_numbers = extract_contacts_from_text(combined)

                    candidates.append(
                        RawSearchCandidate(
                            url=url,
                            title=title,
                            snippet=snippet,
                            page_text=page_text[:1400] if self.agentcore else page_text[:4500],
                            extracted_emails=emails,
                            extracted_whatsapp_numbers=wa_numbers,
                        )
                    )
                    if len(candidates) >= max_candidates:
                        break

        return candidates

    async def search_by_query(
        self, query: str, max_candidates: int = 8
    ) -> list[RawSearchCandidate]:
        """Search one topic query and return snippets plus readable page text."""
        candidates: list[RawSearchCandidate] = []
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(10.0),
            follow_redirects=True,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; JobSearchBot/1.0; +https://aws.amazon.com/lambda/)"
            },
        ) as client:
            items = await self._query(client, query)
            seen: set[str] = set()
            for item in items:
                url = item.get("link", "").strip()
                if not url or url in seen:
                    continue
                seen.add(url)
                title = item.get("title", "")
                snippet = item.get("snippet", "")
                page_text = await self._fetch_page_text(client, url)
                emails, wa_numbers = extract_contacts_from_text(
                    f"{title}\n{snippet}\n{page_text}"
                )
                candidates.append(
                    RawSearchCandidate(
                        url=url,
                        title=title,
                        snippet=snippet,
                        page_text=page_text[:1400] if self.agentcore else page_text[:4500],
                        extracted_emails=emails,
                        extracted_whatsapp_numbers=wa_numbers,
                    )
                )
                if len(candidates) >= max_candidates:
                    break
        return candidates

    async def _query(self, client: httpx.AsyncClient, query: str) -> list[dict]:
        if self.agentcore:
            return await asyncio.to_thread(self._query_agentcore, query)
        return await self._query_cse(client, query)

    def _query_agentcore(self, query: str) -> list[dict]:
        normalized_query = " ".join(query.split())[:200]
        try:
            response = self.agentcore.invoke_web_search(
                webSearchId="web-search.v1",
                searchQuery=normalized_query,
                maxResults=10,
            )
            return [
                {
                    "link": result.get("url", ""),
                    "title": result.get("title", ""),
                    "snippet": result.get("text", ""),
                }
                for result in response.get("results", [])
            ]
        except Exception as exc:
            logger.warning("Error consultando AgentCore Web Search: %s", exc)
            return []

    async def _query_cse(self, client: httpx.AsyncClient, query: str) -> list[dict]:
        params = {
            "key": self.settings.google_cse_api_key,
            "cx": self.settings.google_cse_cx,
            "q": query,
            "dateRestrict": "w2",  # Últimas 2 semanas (máximo 15 días)
            "lr": "lang_es",
            "gl": "co",
            "num": 10,
        }
        try:
            resp = await client.get(GOOGLE_CSE_ENDPOINT, params=params)
            resp.raise_for_status()
            data = resp.json()
            return data.get("items", [])
        except Exception as exc:
            logger.warning("Error consultando Google CSE para query '%s': %s", query[:60], exc)
            return []

    async def _fetch_page_text(self, client: httpx.AsyncClient, url: str) -> str:
        parsed = urlparse(url)
        if parsed.path.lower().endswith((".pdf", ".jpg", ".jpeg", ".png", ".zip")):
            return ""
        try:
            resp = await client.get(url, timeout=6.0)
            if resp.status_code >= 400:
                return ""
            content_type = resp.headers.get("content-type", "")
            if "text/html" not in content_type and "text/plain" not in content_type:
                return ""

            soup = BeautifulSoup(resp.text, "html.parser")
            for tag in soup(["script", "style", "noscript", "svg", "footer", "nav"]):
                tag.decompose()
            text = soup.get_text(separator="\n", strip=True)
            lines = [line.strip() for line in text.splitlines() if len(line.strip()) > 2]
            return "\n".join(lines)[:5000]
        except Exception:
            return ""
