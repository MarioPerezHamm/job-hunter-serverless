import logging

import boto3
from botocore.config import Config

from app.config import Settings

logger = logging.getLogger(__name__)


class BedrockService:
    """Text generation through the Bedrock Converse API."""

    def __init__(self, settings: Settings) -> None:
        self.model_id = settings.bedrock_model_id
        self.client = boto3.client(
            "bedrock-runtime",
            region_name=settings.aws_region,
            config=Config(retries={"max_attempts": 5, "mode": "adaptive"}),
        )

    def generate_text(
        self,
        contents: str,
        *,
        system_instruction: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> str:
        request: dict = {
            "modelId": self.model_id,
            "messages": [{"role": "user", "content": [{"text": contents}]}],
            "inferenceConfig": {"maxTokens": max_tokens, "temperature": temperature},
        }
        if system_instruction:
            request["system"] = [{"text": system_instruction}]

        response = self.client.converse(**request)
        blocks = response.get("output", {}).get("message", {}).get("content", [])
        text = "".join(block.get("text", "") for block in blocks if "text" in block)
        if not text.strip():
            logger.warning("Bedrock devolvió una respuesta sin texto (stopReason=%s)", response.get("stopReason"))
            raise ValueError("Bedrock devolvió una respuesta vacía.")
        return text.strip()
