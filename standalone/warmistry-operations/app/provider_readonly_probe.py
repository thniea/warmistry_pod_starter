"""One-shot, read-only vendor auth probes. Never display secrets or response bodies.

Runs only on explicit operator opt-in via READONLY_PROVIDER_PROBE_ON_BOOT=yes.
No provider Create, Cancel, Update, or Printify API calls.
"""
import logging
import os
import httpx

logger = logging.getLogger("warmistry.vendor_readonly_probe")

def _probe(client, provider, url, headers, params):
    try:
        response = client.get(url, headers=headers, params=params)
        code = response.status_code
        if code in (401, 403):
            state = "AUTH_REJECTED"
        elif code == 404:
            state = "ENDPOINT_UNVERIFIED"
        elif code == 429:
            state = "RATE_LIMITED"
        elif 200 <= code < 300:
            try:
                body = response.json()
                state = "AUTH_OK_JSON" if isinstance(body, (dict, list)) else "RESPONSE_SHAPE_UNVERIFIED"
            except ValueError:
                state = "RESPONSE_SHAPE_UNVERIFIED"
        else:
            state = "HTTP_ERROR"
        # Never emit response text or headers: they may contain sensitive data.
        logger.warning("PROVIDER_READONLY_PROBE provider=%s state=%s http=%s", provider, state, code)
    except httpx.TimeoutException:
        logger.warning("PROVIDER_READONLY_PROBE provider=%s state=TIMEOUT", provider)
    except httpx.RequestError:
        logger.warning("PROVIDER_READONLY_PROBE provider=%s state=TRANSPORT_ERROR", provider)

def run_readonly_provider_probes():
    if os.getenv("READONLY_PROVIDER_PROBE_ON_BOOT", "").lower() != "yes":
        return
    dreamship = os.getenv("DREAMSHIP_API_KEY", "").strip()
    printway = os.getenv("PRINTWAY_ACCESS_TOKEN", "").strip()
    with httpx.Client(timeout=12, follow_redirects=False, trust_env=True) as client:
        if dreamship:
            _probe(client, "dreamship", "https://api.dreamship.com/v1/shops/",
                   {"Authorization": "Bearer " + dreamship, "Accept": "application/json"},
                   {"limit": 1, "page": 1})
        else:
            logger.warning("PROVIDER_READONLY_PROBE provider=dreamship state=KEY_MISSING")
        if printway:
            # Printway v3 catalog read path from the community v3 SDK;
            # status 2xx verifies token acceptance at this route, not order-write permission.
            _probe(client, "printway", "https://apis.printway.io/v3/products/list",
                   {"pw-access-token": printway, "Accept": "application/json"},
                   {"limit": 1, "page": 1})
        else:
            logger.warning("PROVIDER_READONLY_PROBE provider=printway state=KEY_MISSING")
