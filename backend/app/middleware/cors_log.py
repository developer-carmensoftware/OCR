import logging
from urllib.parse import urlparse

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

logger = logging.getLogger(__name__)


class CORSLogMiddleware(BaseHTTPMiddleware):
    """Logs requests blocked by CORS for better debuggability in production."""

    async def dispatch(self, request: Request, call_next):
        origin = request.headers.get("origin")
        response = await call_next(request)

        # An Origin with no Access-Control-Allow-Origin in the response means CORS blocked
        # it, unless the request is same-origin (a browser never checks CORS then):
        #   - Sec-Fetch-Site is the browser's own verdict; it matters in dev, where the Vite
        #     proxy rewrites Host (changeOrigin) so Origin and Host disagree.
        #   - Origin's host equal to Host, for a client that sends no fetch metadata.
        same_origin = request.headers.get("sec-fetch-site") == "same-origin" or (
            bool(origin) and urlparse(origin).netloc == request.headers.get("host")
        )
        if origin and not same_origin and "access-control-allow-origin" not in response.headers:
            logger.warning(
                "CORS blocked for origin: %s | Method: %s | Path: %s | Status: %s",
                origin,
                request.method,
                request.url.path,
                response.status_code,
            )
        return response
