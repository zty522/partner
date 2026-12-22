"""Controlled web evidence for the existing active-learning retrieval event."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from partner.runtime.action_execution import write_json
from partner.runtime.source_evidence import TextParser


def safe_web_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return bool(parsed.scheme == 'https' and parsed.hostname and parsed.username is None
                    and parsed.password is None and parsed.port in (443, None))
    except ValueError:
        return False


def fetch_web_source(row: dict[str, Any], directory: Path, workspace: str) -> dict[str, Any]:
    """Freeze the exact response and extracted text for read_verified, never a search snippet."""
    from partner.evolution.review_external_fetch import web_fetch

    url = row['url']
    if not safe_web_url(url):
        raise ValueError('invalid public web URL')
    result = web_fetch(url, workspace=workspace, include_raw=True)
    raw = result['raw']
    text = result['text']
    if 'html' in result['content_type']:
        parser = TextParser()
        parser.feed(text)
        parser.close()
        text = '\n'.join(parser.parts)
    if not text.strip():
        raise ValueError('no readable web content')
    folder = directory / hashlib.sha256(url.encode()).hexdigest()[:20]
    folder.mkdir(parents=True, exist_ok=True)
    payload = text.encode('utf-8')
    raw_path, text_path = folder / 'source.bin', folder / 'source.txt'
    raw_path.write_bytes(raw)
    text_path.write_bytes(payload)
    receipt = {
        'url': url, 'final_url': result['final_url'], 'content_type': result['content_type'],
        'bytes': len(raw), 'text_chars': len(text), 'untrusted': True,
        'raw_path': str(raw_path), 'text_path': str(text_path),
        'sha256': hashlib.sha256(raw).hexdigest(), 'text_sha256': hashlib.sha256(payload).hexdigest(),
        'source_kind': row['source_kind'], 'provider': row.get('provider') or 'web_fetch',
        'title': str(result.get('title') or row.get('title') or result.get('host') or '')[:240],
        'user_requested': bool(row.get('user_requested')),
    }
    if 'score' in row:
        receipt['score'] = row['score']
    write_json(folder / 'receipt.json', receipt)
    return receipt
