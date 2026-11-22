"""Opt-in, read-only Shopify diagnostic for Render staging.

Checks actual GraphQL data shape without logging names, addresses, product names,
URLs, tokens, order numbers, or any personal data. Does not write to the database.
"""
from __future__ import annotations
import json
import logging

from .config import settings
from .shopify import Shopify
from .ingestion import extract_designs

log = logging.getLogger("warmistry.shopify.preflight")
PREFIX = "SHOPIFY_PREFLIGHT"
REQUIRED = ("SHOPIFY_SHOP_DOMAIN", "SHOPIFY_CLIENT_ID", "SHOPIFY_CLIENT_SECRET")

def classify_error(exc: Exception) -> str:
    message = str(exc).lower()
    if "configure " in message or "missing " in message:
        return "missing_configuration"
    if "client credentials rejected" in message or "401" in message or "unauthorized" in message:
        return "authentication_rejected"
    if "403" in message or "access denied" in message:
        return "access_denied"
    if "graphql error" in message:
        return "graphql_access_or_schema_error"
    if "transport" in message or "timeout" in message:
        return "network_error"
    return "other_error"

def collect_shopify_preflight(shopify=None):
    # Never return sensitive raw objects; callers may log this dictionary.
    result = {
        "configured": False,
        "auth_mode": "unset",
        "authenticated": False,
        "shop_matches": False,
        "orders_read": False,
        "order_detail_read": None,
        "sample_order_count": 0,
        "sample_line_count": None,
        "sample_teeinblue_design_links": None,
        "sample_shipping_fields_present": None,
        "sample_customer_fields_present": None,
        "customers_read": False,
        "products_read": False,
        "errors": {}
    }
    if not (settings.shop_domain and (settings.shopify_admin_api_access_token or (settings.shopify_client_id and settings.shopify_client_secret))):
        result["errors"]["configuration"] = "missing_configuration"
        return result
    result["configured"] = True
    result["auth_mode"] = "legacy_admin_api_token" if settings.shopify_admin_api_access_token else "client_credentials"
    s = shopify or Shopify()
    try:
        try:
            shop = s.graph('query { shop { myshopifyDomain } }').get('shop') or {}
            result["authenticated"] = True
            result["shop_matches"] = shop.get("myshopifyDomain", "").lower() == settings.shop_domain.lower()
            if not result["shop_matches"]:
                result["errors"]["shop"] = "shop_domain_mismatch"
                return result
        except Exception as exc:
            result["errors"]["authentication"] = classify_error(exc)
            status = getattr(exc, "http_status", None)
            code = getattr(exc, "oauth_code", None)
            if isinstance(status,int):
                result["errors"]["oauth_http_status"] = status
            if code in ("shop_not_permitted","app_not_installed","invalid_client","invalid_grant",
                        "invalid_request","unsupported_grant_type","access_denied","unclassified"):
                result["errors"]["oauth_code"] = code
            return result

        try:
            ids, _ = s.list_order_ids()
            result["orders_read"] = True
            result["sample_order_count"] = len(ids)
        except Exception as exc:
            result["errors"]["orders"] = classify_error(exc)
            ids = []

        if ids:
            try:
                order = s.order(ids[0])
                if order:
                    result["order_detail_read"] = True
                    nodes = (order.get("lineItems") or {}).get("nodes", [])
                    result["sample_line_count"] = len(nodes)
                    result["sample_teeinblue_design_links"] = sum(
                        len(extract_designs(node.get("customAttributes") or [], order.get("customAttributes") or []))
                        for node in nodes
                    )
                    addr = order.get("shippingAddress") or {}
                    customer = order.get("customer") or {}
                    result["sample_shipping_fields_present"] = bool(addr.get("address1") and addr.get("city"))
                    result["sample_customer_fields_present"] = bool(customer.get("id") and (customer.get("displayName") or customer.get("defaultEmailAddress")))
                else:
                    result["order_detail_read"] = False
                    result["errors"]["order_detail"] = "not_found"
            except Exception as exc:
                result["order_detail_read"] = False
                result["errors"]["order_detail"] = classify_error(exc)

        try:
            s.graph("query { customers(first:1) { nodes { id displayName defaultEmailAddress { emailAddress } defaultPhoneNumber { phoneNumber } } } }")
            result["customers_read"] = True
        except Exception as exc:
            result["errors"]["customers"] = classify_error(exc)

        try:
            s.graph("query { products(first:1) { nodes { id } } }")
            result["products_read"] = True
        except Exception as exc:
            result["errors"]["products"] = classify_error(exc)
    finally:
        if shopify is None:
            s.http.close()
    return result

def run_shopify_preflight():
    try:
        summary = collect_shopify_preflight()
        log.warning("%s %s", PREFIX, json.dumps(summary, sort_keys=True))
    except Exception as exc:
        log.warning("%s %s", PREFIX, json.dumps({"unexpected_error": classify_error(exc)}))
