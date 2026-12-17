"""HTTP operations; status changes are always validated by the server."""

import logging

import httpx

logger = logging.getLogger(__name__)


class APIClient:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def request(self, method, path, **kwargs):
        response = await self.client.request(method, path, **kwargs)
        if response.is_error:
            try:
                error = response.json().get("error", {})
                code = error.get("code")
                message = error.get("message")
            except (ValueError, AttributeError):
                code = message = None
            logger.warning(
                "%s %s: HTTP %s code=%s message=%s",
                method,
                path,
                response.status_code,
                code,
                message,
            )
        response.raise_for_status()
        return response.json()

    async def orders(self, status):
        # Each scan starts at zero: the filtered list changes between polls.
        offset = 0
        while True:
            page = await self.request(
                "GET",
                "/orders",
                params={
                    "status": status,
                    "limit": 100,
                    "offset": offset,
                    "sort_by": "id",
                    "sort_order": "asc",
                },
            )
            items = page["items"]
            for order in items:
                yield order
            offset += len(items)
            if not items or offset >= page["total"]:
                return

    async def order(self, order_id):
        return await self.request("GET", f"/orders/{order_id}")

    async def transition(self, order_id, action, courier_id):
        return await self.request(
            "POST",
            f"/orders/{order_id}/{action}",
            json={"courier_id": courier_id},
        )
