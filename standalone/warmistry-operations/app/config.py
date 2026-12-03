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
    public_url: str = (os.getenv('PUBLIC_URL') or os.getenv('RENDER_EXTERNAL_URL','http://localhost:8000')).rstrip('/')
    order_source: str = os.getenv('ORDER_SOURCE','shopify').lower()
    airtable_base_id: str = os.getenv('AIRTABLE_BASE_ID','')
    airtable_token: str = os.getenv('AIRTABLE_TOKEN','')
    airtable_orders_table: str = os.getenv('AIRTABLE_ORDERS_TABLE','')
    airtable_items_table: str = os.getenv('AIRTABLE_ITEMS_TABLE','')
    airtable_products_table: str = os.getenv('AIRTABLE_PRODUCTS_TABLE','')
    airtable_customers_table: str = os.getenv('AIRTABLE_CUSTOMERS_TABLE','')
    airtable_fields_json: str = os.getenv('AIRTABLE_FIELDS_JSON','{}')
    airtable_sync_interval_minutes: int = int(os.getenv('AIRTABLE_SYNC_INTERVAL_MINUTES','15'))
    shop_domain: str = os.getenv('SHOPIFY_SHOP_DOMAIN','')
    shopify_client_id: str = os.getenv('SHOPIFY_CLIENT_ID','')
    shopify_client_secret: str = os.getenv('SHOPIFY_CLIENT_SECRET','')
    shopify_admin_api_access_token: str = os.getenv('SHOPIFY_ADMIN_API_ACCESS_TOKEN','')
    shopify_api_version: str = os.getenv('SHOPIFY_API_VERSION','2026-10')
    shopify_webhook_secret: str = os.getenv('SHOPIFY_WEBHOOK_SECRET','')
    teeinblue_api_key: str = os.getenv('TEEINBLUE_API_KEY','')
    teeinblue_mcp_token: str = os.getenv('TEEINBLUE_MCP_TOKEN','')
    teeinblue_mcp_url: str = os.getenv('TEEINBLUE_MCP_URL','')
    # Merchant read-API path is not assumed; only call a vendor-confirmed URL.
    teeinblue_order_url_template: str = os.getenv('TEEINBLUE_ORDER_URL_TEMPLATE','')
    printify_token: str = os.getenv('PRINTIFY_API_TOKEN','')
    printify_shop_id: str = os.getenv('PRINTIFY_SHOP_ID','')
    printway_token: str = os.getenv('PRINTWAY_ACCESS_TOKEN','')
    printway_refresh_token: str = os.getenv('PRINTWAY_REFRESH_TOKEN','')
    merchize_token: str = os.getenv('MERCHIZE_ACCESS_TOKEN','')
    merchize_base: str = os.getenv('MERCHIZE_BASE_URL','')
    dreamship_token: str = os.getenv('DREAMSHIP_API_KEY','')
    dreamship_webhook_secret: str = os.getenv('DREAMSHIP_WEBHOOK_SECRET','')
    scheduler_key: str = os.getenv('SCHEDULER_KEY','')
    provider_test_mode: bool = os.getenv('PROVIDER_TEST_MODE','true').lower() == 'true'
    shopify_write_tracking: bool = os.getenv('SHOPIFY_WRITE_TRACKING','false').lower() == 'true'

settings = Settings()

def check_production() -> None:
    if settings.environment == 'production':
        if not settings.secret_key or len(settings.secret_key)<32:
            raise RuntimeError('SESSION_SECRET >= 32 random characters is required in production')
        if not settings.public_url.startswith('https://'):
            raise RuntimeError('PUBLIC_URL must use HTTPS in production')
