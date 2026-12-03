"""Read a supplier's variant feed over verified public HTTPS or from an uploaded file."""
import base64
import csv
import hashlib
import hmac
import io
import ipaddress
import json
import re
import socket
from urllib.parse import urlsplit

import urllib3
from cryptography.fernet import Fernet, InvalidToken

from .config import settings
from .catalog_display import presentation

LIMIT = 2_000_000
COLUMNS = ('product_id', 'product_name', 'variant_id', 'sku', 'print_areas')
SAMPLE = 'product_id,product_name,variant_id,sku,print_areas,category,image_url\r\nMUG,White mug 11oz,MUG-W11,WHITE-11,front,Drinkware,\r\n'


def feed_schema(list_path='', aliases=None):
    values = [list_path, *(aliases or COLUMNS)]
    if any(len(v) > 150 or (v and not re.fullmatch(r'[\w -]+(?:\.[\w -]+)*', v)) for v in values):
        raise ValueError('Use field names or dot-separated paths in the catalog field settings.')
    if aliases and not all(aliases):
        raise ValueError('Enter the supplier field name for each catalog column.')
    return {'list': list_path, 'fields': dict(zip(COLUMNS, aliases or COLUMNS, strict=True))}


def field_at(row, path):
    if not path:
        return row
    for key in path.split('.'):
        if not isinstance(row, dict) or key not in row:
            raise ValueError('Catalog field was not found: ' + path)
        row = row[key]
    return row


def parse_catalog(raw, schema=None):
    if not raw or len(raw) > LIMIT:
        raise ValueError('Provide a nonempty catalog of up to 2 MB.')
    schema = schema or feed_schema()
    try:
        text = raw.decode('utf-8-sig').strip()
        if text.startswith(('[', '{')):
            rows = json.loads(text)
            if schema['list']:
                rows = field_at(rows, schema['list'])
            elif isinstance(rows, dict):
                rows = rows.get('variants')
            if not isinstance(rows, list):
                raise ValueError('Expected a JSON array of variants or an object with a variants array.')
        else:
            rows = csv.DictReader(io.StringIO(text, newline=''), strict=True)
        result = {}
        for i, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                raise ValueError(f'Expected a variant object on row {i}.')
            visual = presentation(row, '')
            row = {key:field_at(row, path) for key, path in schema['fields'].items()}
            if i > 10000:
                raise ValueError('The catalog exceeds 10,000 variants.')
            record = {}
            for k in COLUMNS[:-1]:
                val = row[k]
                if type(val) not in (str, int) or not str(val).strip() or len(str(val)) > 150:
                    raise ValueError(f'Check {k} on variant {i}.')
                record[k] = str(val).strip()
            areas = row['print_areas']
            if isinstance(areas, str):
                areas = [a.strip() for a in areas.split(',')]
            if (not isinstance(areas, list) or not 1 <= len(areas) <= 16 or
                    not all(isinstance(a, str) and re.fullmatch('[a-zA-Z0-9_-]{1,50}', a) for a in areas)
                    or len(set(areas)) != len(areas)):
                raise ValueError(f'Check print_areas on variant {i}.')
            record['print_areas'] = areas
            if visual['categories']:
                record['categories'] = visual['categories']
            if visual['image']:
                record['image_url'] = visual['image']
            key = (record['product_id'], record['variant_id'])
            if key in result:
                raise ValueError(f'Duplicate product and variant on row {i}.')
            result[key] = record
    except (UnicodeError, csv.Error, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError('The catalog must be valid UTF-8 CSV or JSON.') from exc
    if not result:
        raise ValueError('The catalog has no product variants.')
    return list(result.values())


def cipher():
    if len(settings.secret_key) < 32:
        raise ValueError('The application encryption secret is unavailable.')
    key = hmac.digest(settings.secret_key.encode(), b'Warmistry catalog feed credentials v1', hashlib.sha256)
    return Fernet(base64.urlsafe_b64encode(key))


def seal(config):
    return cipher().encrypt(json.dumps(config).encode()).decode()


def unseal(value):
    try:
        return json.loads(cipher().decrypt(value.encode()))
    except InvalidToken as exc:
        raise ValueError('Reconnect the catalog with its current credentials.') from exc


def fetch_catalog(url, auth, token, schema=None):
    if auth not in ('none', 'bearer', 'api-key') or (auth == 'none') != (not token):
        raise ValueError('Choose the authentication type and supply its matching key.')
    if len(token) > 4096 or (token and not re.fullmatch(r'[!-~]+', token)):
        raise ValueError('The access key contains invalid characters.')
    parts = urlsplit(url)
    host = parts.hostname or ''
    if (parts.scheme != 'https' or not re.fullmatch(r'(?:[a-z0-9-]+\.)+[a-z0-9-]+', host)
            or parts.port not in (None, 443) or parts.username is not None or parts.password is not None
            or parts.fragment or len(url) > 2048 or not re.fullmatch(r'[!-~]+', url) or chr(92) in url):
        raise ValueError('Enter a public HTTPS catalog URL on port 443.')
    headers = {'Host': host, 'Accept-Encoding': 'identity', 'Accept': 'application/json, text/csv'}
    if auth == 'bearer':
        headers['Authorization'] = 'Bearer ' + token
    elif auth == 'api-key':
        headers['X-API-Key'] = token
    try:
        addresses = [ipaddress.ip_address(r[4][0]) for r in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
        if not addresses or any(not a.is_global or a.is_multicast or (
                a.version == 6 and (a.ipv4_mapped or a.sixtofour or a.teredo or
                                    a in ipaddress.ip_network('64:ff9b::/96'))) for a in addresses):
            raise ValueError('The catalog host must resolve to a public address.')
        # Connect to the validated address and verify the certificate for the original hostname.
        with urllib3.HTTPSConnectionPool(str(addresses[0]), port=443, server_hostname=host,
                assert_hostname=host, cert_reqs='CERT_REQUIRED',
                timeout=urllib3.Timeout(connect=5, read=10)) as pool:
            path = (parts.path or '/') + ('?' + parts.query if parts.query else '')
            with pool.urlopen('GET', path, headers=headers, redirect=False, retries=False,
                              preload_content=False, decode_content=False) as response:
                if response.status != 200:
                    raise ValueError(f'Catalog returned HTTP {response.status}. Check the endpoint and access key.')
                raw = response.read(LIMIT + 1, decode_content=False)
    except (OSError, urllib3.exceptions.HTTPError) as exc:
        raise ValueError('The catalog host could not be reached over HTTPS.') from exc
    return parse_catalog(raw, schema)
