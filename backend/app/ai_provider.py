"""DeepSeek HTTPS transport: one POST, no retries, no redirects, bounded response (R1).

Owner: WorkBuddy. The transport never decides money or state by itself: it returns
``{candidate, actual_micros, block_reason}`` and lets the service settle. It also never keeps the
key, the request body or the provider's error text anywhere except in the single local variable that
builds the header.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any

import httpx

from backend.app.ai_provider_models import load_candidate_object, validate_candidate
from backend.app.ai_quote import (
    ENDPOINT,
    MAX_RESERVE_MICROS,
    MODEL,
    QUOTE_VERSION,
    canonical_bytes,
    conservative_cost,
    usage_cost,
)
from backend.app.errors import AppError

MAX_RESPONSE_BYTES = 128 * 1024
CONNECT_SECONDS = 10.0
READ_SECONDS = 45.0
TOTAL_SECONDS = 60.0
BLOCK_USAGE_INVALID = "USAGE_INVALID"
BLOCK_USAGE_OVER_BOUND = "USAGE_OVER_BOUND"


def _client() -> httpx.Client:
    """A client with the one allowed shape: no redirects, bounded timeouts, no retry hooks."""
    return httpx.Client(
        timeout=httpx.Timeout(TOTAL_SECONDS, connect=CONNECT_SECONDS, read=READ_SECONDS,
                             write=CONNECT_SECONDS, pool=CONNECT_SECONDS),
        follow_redirects=False,
    )


class DeepSeekTransport:
    """Live transport bound to the local credential store."""

    def __init__(
        self,
        credentials,
        *,
        client: httpx.Client | None = None,
        deadline_seconds: float = TOTAL_SECONDS,
    ) -> None:
        self._credentials = credentials
        self._client = client
        self._owns_client = client is None
        # A real wall-clock deadline for the whole exchange: httpx timeouts are per operation.
        self._deadline_seconds = deadline_seconds

    # --- descriptor --------------------------------------------------------

    def describe(self) -> dict:
        # reserve_micros is the protocol-wide ceiling; the per-request quote still governs each
        # reservation, so this value never becomes the amount charged.
        return {
            "mode": "live",
            "provider": "DeepSeek",
            "model": MODEL,
            "currency": "CNY",
            "quote_version": QUOTE_VERSION,
            "reserve_micros": MAX_RESERVE_MICROS,
        }

    def close(self) -> None:
        if self._client is not None and self._owns_client:
            self._client.close()
            self._client = None

    # --- send --------------------------------------------------------------

    def send(self, frozen_request: dict) -> dict:
        body = frozen_request.get("body")
        quote = frozen_request.get("quote")
        generation = frozen_request.get("credential_generation")
        if (
            not isinstance(body, dict)
            or not isinstance(quote, dict)
            or not isinstance(generation, str)
        ):
            raise AppError("AI_PREPARATION_INVALID", "核对内容不完整，请重新准备。", 422)

        # Local read only: the key exists for the duration of this call and never leaves the header.
        key = self._credentials.read(generation)
        payload = canonical_bytes(body)
        client = self._client
        if client is None or isinstance(client, httpx.AsyncClient):
            raw = self._exchange_async(client, payload, key)
        else:
            raw = self._exchange(client, payload, key)
        return self._interpret(raw, frozen_request)

    def _exchange(self, client: httpx.Client, payload: bytes, key: str) -> bytes:
        """One POST: status before any read, a bounded streaming read, and a cancellable deadline.

        A plain ``future.result(timeout=...)`` only stops the waiting thread: the worker would keep
        draining a slow body. The shared state below lets this thread close the live response, which
        aborts the read, and the pool is then reaped before the error is raised.
        """
        state: dict[str, Any] = {"cancelled": False, "response": None}

        def work() -> bytes:
            headers = {
                "Content-Type": "application/json",
                "Authorization": "Bearer " + key,
                "Accept": "application/json",
            }
            with client.stream("POST", ENDPOINT, content=payload, headers=headers) as response:
                state["response"] = response
                if state["cancelled"]:
                    raise AppError(
                        "AI_SEND_UNKNOWN", "发送结果未确认，请以本次用量读数为准。", 503
                    )
                if response.status_code != 200:
                    # Leaving the context closes the stream: an error body is never downloaded.
                    raise AppError(
                        "AI_SEND_UNAVAILABLE", "服务暂时不可用，本次未获得结果。", 503
                    )
                total = 0
                chunks: list[bytes] = []
                for chunk in response.iter_bytes():
                    if state["cancelled"]:
                        raise AppError(
                            "AI_SEND_UNKNOWN", "发送结果未确认，请以本次用量读数为准。", 503
                        )
                    total += len(chunk)
                    if total > MAX_RESPONSE_BYTES:
                        # Stop at the first chunk that crosses the cap, then close.
                        raise AppError(
                            "AI_SEND_UNAVAILABLE", "服务返回内容超限，本次未采用任何结果。", 503
                        )
                    chunks.append(chunk)
                return b"".join(chunks)

        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(work)
        try:
            return future.result(timeout=self._deadline_seconds)
        except FuturesTimeoutError:
            # Cancel the IO itself, then let the pool reap the worker before reporting unknown.
            state["cancelled"] = True
            response = state.get("response")
            if response is not None:
                try:
                    response.close()
                except Exception:  # noqa: BLE001 - the close is best effort, the error is fixed
                    pass
            try:
                client.close()
            except Exception:  # noqa: BLE001 - best effort abort for an injected sync client
                pass
            pool.shutdown(wait=True)
            pool = None  # type: ignore[assignment]
            raise AppError(
                "AI_SEND_UNKNOWN", "发送结果未确认，请以本次用量读数为准。", 503
            ) from None
        except httpx.HTTPError:
            raise AppError(
                "AI_SEND_UNKNOWN", "发送结果未确认，请以本次用量读数为准。", 503
            ) from None
        finally:
            if pool is not None:
                pool.shutdown(wait=True)

    def _exchange_async(self, client: httpx.AsyncClient | None, payload: bytes, key: str) -> bytes:
        """Cancellable exchange: a real task cancel closes the socket instead of awaiting it."""
        loop = asyncio.new_event_loop()
        holder: dict[str, Any] = {"task": None, "loop": loop}

        async def run() -> bytes:
            holder["task"] = asyncio.current_task()
            owned = client is None
            active = client or httpx.AsyncClient(
                timeout=httpx.Timeout(
                    TOTAL_SECONDS, connect=CONNECT_SECONDS, read=READ_SECONDS,
                    write=CONNECT_SECONDS, pool=CONNECT_SECONDS,
                ),
                follow_redirects=False,
            )
            headers = {
                "Content-Type": "application/json",
                "Authorization": "Bearer " + key,
                "Accept": "application/json",
            }
            try:
                async with active.stream(
                    "POST", ENDPOINT, content=payload, headers=headers
                ) as response:
                    if response.status_code != 200:
                        raise AppError(
                            "AI_SEND_UNAVAILABLE", "服务暂时不可用，本次未获得结果。", 503
                        )
                    total = 0
                    chunks: list[bytes] = []
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > MAX_RESPONSE_BYTES:
                            raise AppError(
                                "AI_SEND_UNAVAILABLE",
                                "服务返回内容超限，本次未采用任何结果。",
                                503,
                            )
                        chunks.append(chunk)
                    return b"".join(chunks)
            finally:
                if owned:
                    await active.aclose()

        def runner() -> bytes:
            asyncio.set_event_loop(loop)
            try:
                return loop.run_until_complete(run())
            finally:
                try:
                    loop.close()
                except Exception:  # noqa: BLE001 - closing an already closed loop is harmless
                    pass

        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(runner)
        try:
            return future.result(timeout=self._deadline_seconds)
        except FuturesTimeoutError:
            task = holder.get("task")
            if task is not None:
                try:
                    loop.call_soon_threadsafe(task.cancel)
                except RuntimeError:
                    pass
            pool.shutdown(wait=True)
            pool = None  # type: ignore[assignment]
            raise AppError(
                "AI_SEND_UNKNOWN", "发送结果未确认，请以本次用量读数为准。", 503
            ) from None
        except httpx.HTTPError:
            raise AppError(
                "AI_SEND_UNKNOWN", "发送结果未确认，请以本次用量读数为准。", 503
            ) from None
        finally:
            if pool is not None:
                pool.shutdown(wait=True)

    # --- response ----------------------------------------------------------

    def _interpret(self, raw: bytes, frozen_request: dict) -> dict:
        quote = frozen_request["quote"]
        material = frozen_request["material"]
        purpose = material.get("purpose") if isinstance(material, dict) else None
        try:
            document = httpx.Response(200, content=raw).json()
        except ValueError:
            document = None

        usage = document.get("usage") if isinstance(document, dict) else None
        actual, block_reason = self._settle_usage(usage, quote)

        candidate = None
        if isinstance(document, dict) and document.get("model") == MODEL:
            candidate = self._candidate(document, purpose, material)
        return {"candidate": candidate, "actual_micros": actual, "block_reason": block_reason}

    def _settle_usage(self, usage, quote) -> tuple[int | None, str | None]:
        if usage is None:
            return None, BLOCK_USAGE_INVALID
        try:
            return usage_cost(usage, quote), None
        except AppError as failure:
            if failure.code == "AI_USAGE_OVER_BOUND":
                # Trustworthy but out of bounds: keep the fee, stop the feature.
                return conservative_cost(usage, quote), BLOCK_USAGE_OVER_BOUND
            return None, BLOCK_USAGE_INVALID

    def _candidate(self, document: dict, purpose, material):
        choices = document.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            return None
        choice = choices[0]
        if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
            return None
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            return None
        try:
            return validate_candidate(purpose, load_candidate_object(content), material)
        except AppError:
            return None
