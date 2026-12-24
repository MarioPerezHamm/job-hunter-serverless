import asyncio
import logging

from mangum import Mangum

from app.config import get_settings
from app.main import app, run_daily_search

logger = logging.getLogger(__name__)
http_handler = Mangum(app, lifespan="off")


def handler(event: dict, context) -> dict:
    """Route API Gateway requests to FastAPI and Scheduler events to the daily job."""
    if event.get("job") == "daily-search":
        logger.info("Ejecutando búsqueda diaria desde EventBridge Scheduler")
        result = asyncio.run(run_daily_search(settings=get_settings()))
        return {"statusCode": 200, "result": result}
    return http_handler(event, context)
