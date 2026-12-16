"""Run with python -m simulator.main; stop with Ctrl+C."""

import asyncio
import logging
import signal

import httpx

from simulator import config
from simulator.api_client import APIClient

logger = logging.getLogger(__name__)


class Simulator:
    def __init__(self, api):
        self.api = api
        self.tasks = {}

    async def process_order(self, snapshot):
        order_id = snapshot["id"]
        try:
            current = await self.api.order(order_id)
            status = current["status"]
            courier_id = current["courier_id"]
            if status not in ("assigned", "in_transit") or courier_id is None:
                return
            action = "pickup" if status == "assigned" else "deliver"
            delay = (
                config.PICKUP_DELAY
                if status == "assigned"
                else config.DELIVERY_DELAY
            )
            await asyncio.sleep(delay)
            current = await self.api.order(order_id)
            if (
                current["status"] != status
                or current["courier_id"] != courier_id
            ):
                logger.info("Order %s changed during delay; skip", order_id)
                return
            try:
                await self.api.transition(order_id, action, courier_id)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 409:
                    raise
                current = await self.api.order(order_id)
                logger.info(
                    "Order %s after conflict: status=%s courier_id=%s",
                    order_id,
                    current["status"],
                    current["courier_id"],
                )
                return
            logger.info(
                "Order %s: %s by courier %s", order_id, action, courier_id
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                logger.info("Order %s no longer exists; skip", order_id)
            else:
                logger.warning("Order %s: %s", order_id, exc)
        except Exception:
            # A lost POST response is ambiguous. Next poll starts with GET,
            # never with an unconditional retry of the previous transition.
            logger.exception("Order %s failed; retry on next poll", order_id)

    async def poll_once(self):
        for status in ("assigned", "in_transit"):
            try:
                async for order in self.api.orders(status):
                    order_id = order["id"]
                    if order_id not in self.tasks:
                        self.tasks[order_id] = asyncio.create_task(
                            self.process_order(order)
                        )
            except Exception:
                logger.exception("Cannot poll %s orders; will retry", status)

    async def run(self):
        try:
            while True:
                # Keep completed IDs until next scan to prevent duplicates
                # within one changing paginated list.
                self.tasks = {
                    key: task
                    for key, task in self.tasks.items()
                    if not task.done()
                }
                await self.poll_once()
                await asyncio.sleep(config.POLL_INTERVAL)
        finally:
            for task in self.tasks.values():
                task.cancel()
            await asyncio.gather(*self.tasks.values(), return_exceptions=True)


async def run_simulator():
    async with httpx.AsyncClient(
        base_url=config.API_BASE_URL,
        timeout=config.REQUEST_TIMEOUT,
    ) as client:
        runner = asyncio.create_task(Simulator(APIClient(client)).run())
        loop = asyncio.get_running_loop()
        try:
            loop.add_signal_handler(signal.SIGTERM, runner.cancel)
        except NotImplementedError:
            pass  # Windows uses Ctrl+C; Linux containers also handle SIGTERM.
        try:
            await runner
        except asyncio.CancelledError:
            pass


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        config.validate_config()
    except ValueError as exc:
        raise SystemExit(f"Invalid simulator configuration: {exc}") from exc
    try:
        asyncio.run(run_simulator())
    except KeyboardInterrupt:
        logger.info("Simulator stopped")


if __name__ == "__main__":
    main()
