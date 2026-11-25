"""Serve a staff download of an original already recorded on this order."""
from hashlib import sha256
from pathlib import PurePosixPath
from urllib.parse import urlsplit
import re

import httpx
from fastapi import HTTPException
from starlette.background import BackgroundTask
from starlette.responses import StreamingResponse

from .ingestion import obj

CDN_HOSTS = {'cdn.teeinblue.com', 'cdn.shopify.com', 'v5.airtableusercontent.com'}
EXTENSIONS = {'image/png': '.png', 'image/jpeg': '.jpg', 'image/webp': '.webp',
              'image/tiff': '.tiff', 'image/gif': '.gif', 'application/pdf': '.pdf'}


def download_key(url):
    if not isinstance(url, str):
        return ''
    try:
        parsed = urlsplit(url)
        upload = parsed.hostname == 'cdnx.teeinblue.com' and re.fullmatch(
            r'/r2/customers/uploads/[A-Za-z0-9_-]+\.(?:jpe?g|png|webp)', parsed.path, re.I)
        if (parsed.scheme == 'https' and (parsed.hostname in CDN_HOSTS or upload) and parsed.port in (443, None)
                and not parsed.username and not parsed.password and '\\' not in url):
            return sha256(url.encode()).hexdigest()
    except ValueError:
        pass
    return ''


def find_source(order, key):
    def files():
        for item in order.items:
            yield from obj(item.designs_json, [])
        if order.teeinblue_fulfillment:
            for line in obj(order.teeinblue_fulfillment.lines_json, {}).values():
                yield from line.get('unassigned_files', [])
    for file in files():
        if isinstance(file, dict) and download_key(file.get('url')) == key and key:
            return file
    raise HTTPException(404, 'The requested file was not found in this order.')


def attachment(filename, suffix):
    stem = re.sub(r'[^a-zA-Z0-9_-]+', '-', filename).strip('-')[:140] or 'artwork'
    return f'attachment; filename="{stem}{suffix}"'


async def stream_original(file, order_name):
    client = httpx.AsyncClient(timeout=httpx.Timeout(40, connect=8), follow_redirects=False)
    try:
        req = client.build_request('GET', file['url'], headers={'Accept-Encoding': 'identity'})
        remote = await client.send(req, stream=True)
        remote.raise_for_status()
        mime = remote.headers.get('content-type', '').split(';')[0].strip().lower()
        if mime not in EXTENSIONS and mime not in ('application/octet-stream', 'binary/octet-stream'):
            raise HTTPException(502, 'The source has not returned the print file yet.')
    except (httpx.HTTPError, HTTPException) as exc:
        await client.aclose()
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(502, 'Could not download the file from the artwork source.') from exc

    suffix = EXTENSIONS.get(mime)
    if not suffix:
        ext = PurePosixPath(urlsplit(file['url']).path).suffix.lower()
        suffix = ext if ext in {*EXTENSIONS.values(), '.jpeg', '.tif'} else '.bin'
    filename = f"{order_name}-{file.get('key') or 'artwork'}-{download_key(file['url'])[:8]}"
    headers = {'Content-Disposition': attachment(filename, suffix)}
    return StreamingResponse(remote.aiter_bytes(), media_type=mime, headers=headers,
                             background=BackgroundTask(client.aclose))
