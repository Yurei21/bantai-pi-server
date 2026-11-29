import hmac
import os

from fastapi import HTTPException, Request


async def require_cloudflare_access(request: Request) -> None:
    expected_client_id = os.getenv("CF_ACCESS_CLIENT_ID", "").strip()
    expected_client_secret = os.getenv("CF_ACCESS_CLIENT_SECRET", "").strip()
    if not expected_client_id or not expected_client_secret:
        raise HTTPException(
            status_code=503,
            detail="Cloudflare Access service-token credentials are not configured",
        )

    client_id = request.headers.get("CF-Access-Client-Id", "")
    client_secret = request.headers.get("CF-Access-Client-Secret", "")
    client_id_matches = hmac.compare_digest(client_id, expected_client_id)
    client_secret_matches = hmac.compare_digest(client_secret, expected_client_secret)
    if not client_id_matches or not client_secret_matches:
        raise HTTPException(status_code=401, detail="Invalid Cloudflare Access service token")
