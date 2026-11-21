from __future__ import annotations
import os
from dataclasses import dataclass

@dataclass(frozen=True)
class Settings:
    environment: str = os.getenv('ENVIRONMENT','development')
    database_url: str = os.getenv('DATABASE_URL','sqlite:///./warmistry.db')
    secret_key: str = os.getenv('SESSION_SECRET','')
    admin_email: str = os.getenv('ADMIN_EMAIL','')
    admin_password_hash: str = os.getenv('ADMIN_PASSWORD_HASH','')
    public_url: str = os.getenv('PUBLIC_URL','http://localhost:8000').rstrip('/')
    shop_domain: str = os.getenv('SHOPIFY_SHOP_DOMAIN','')
    shopify_client_id: str = os.getenv('SHOPIFY_CLIENT_ID','')
    shopify_client_secret: str = os.getenv('SHOPIFY_CLIENT_SECRET','')
    shopify_api_version: str = os.getenv('SHOPIFY_API_VERSION','2026-10')
    shopify_webhook_secret: str = os.getenv('SHOPIFY_WEBHOOK_SECRET','')
    teeinblue_api_key: str = os.getenv('TEEINBLUE_API_KEY','')
    # Merchant read-API path is not assumed; only call a vendor-confirmed URL.
    teeinblue_order_url_template: str = os.getenv('TEEINBLUE_ORDER_URL_TEMPLATE','')
    printify_token: str = os.getenv('PRINTIFY_API_TOKEN','')
    printify_shop_id: str = os.getenv('PRINTIFY_SHOP_ID','')
    printway_token: str = os.getenv('PRINTWAY_ACCESS_TOKEN','')
    printway_refresh_token: str = os.getenv('PRINTWAY_REFRESH_TOKEN','')
    dreamship_token: str = os.getenv('DREAMSHIP_API_KEY','')
    dreamship_webhook_secret: str = os.getenv('DREAMSHIP_WEBHOOK_SECRET','')
    scheduler_key: str = os.getenv('SCHEDULER_KEY','')
    provider_test_mode: bool = os.getenv('PROVIDER_TEST_MODE','true').lower() == 'true'
    shopify_write_tracking: bool = os.getenv('SHOPIFY_WRITE_TRACKING','false').lower() == 'true'

settings = Settings()

def check_production() -> None:
    if settings.environment == 'production':
        if not settings.secret_key or len(settings.secret_key)<48:
            raise RuntimeError('SESSION_SECRET >= 48 random characters is required in production')
        if not settings.admin_email or not settings.admin_password_hash:
            raise RuntimeError('ADMIN_EMAIL and ADMIN_PASSWORD_HASH are required in production')
        if not settings.public_url.startswith('https://'):
            raise RuntimeError('PUBLIC_URL must use HTTPS in production')
