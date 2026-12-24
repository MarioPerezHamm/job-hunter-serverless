from app.config import Settings


def get_storage_service(settings: Settings):
    """Select the configured persistence adapter without changing the GCP default."""
    if settings.storage_backend.strip().lower() == "dynamodb":
        from app.services.dynamodb_service import DynamoDBService

        return DynamoDBService(settings)
    if settings.storage_backend.strip().lower() == "firestore":
        from app.services.firestore_service import FirestoreService

        return FirestoreService(settings)
    raise ValueError(f"Almacenamiento no soportado: {settings.storage_backend}")
