"""The services that can answer: one small adapter per kind of provider.

Every adapter does the same three jobs (check the login, decide, extract) and
returns the same shape, so the actions do not care which one is behind them:

    {"answers": {...}, "usage": {...}}

where the answers of a decision follow the "System One" wire format that Clef,
Jev and others share (noul / choice / score).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import aiohttp

from .const import (
    CONF_ACCOUNT_ID,
    CONF_API_TOKEN,
    CONF_BASE_URL,
    CONF_MODEL,
    CONF_PROVIDER,
    PROVIDER_CLOUDFLARE,
    PROVIDER_SYSTEM_ONE,
    TEST_QUESTIONS,
    TEST_STATE,
    VALIDATE_TIMEOUT,
    VALIDATE_TIMEOUT_LOCAL,
)

CLOUDFLARE_URL = (
    "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model_id}"
)
# The name used in a request body, and the Workers AI model it runs on.
CLOUDFLARE_DECISION_MODELS = {
    "clef-flash": "@cf/cloudflare/clef-flash",
    "clef": "@cf/cloudflare/clef",
}
CLOUDFLARE_EXTRACTION_MODEL = "clairic"
CLOUDFLARE_EXTRACTION_MODEL_ID = "@cf/cloudflare/clairic"

SYSTEM_ONE_PATH = "/v1/systemone"


class ProviderError(Exception):
    """The request did not produce an answer."""


class ProviderAuthError(ProviderError):
    """The provider rejected the login."""


class Provider:
    """What every provider can be asked."""

    name = "The provider"
    default_model: str = ""
    # None: any model name is passed on as it is.
    models: tuple[str, ...] | None = None
    supports_extract = False

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session

    async def validate(self) -> None:
        """Check the login with one tiny request."""
        await self.decide(self.default_model, TEST_STATE, TEST_QUESTIONS, VALIDATE_TIMEOUT)

    async def decide(
        self, model: str, state: Any, questions: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def extract(
        self,
        text: str,
        fields: dict[str, Any],
        reference_date: str | None,
        timeout: float,
    ) -> dict[str, Any]:
        raise ProviderError(f"{self.name} has no extraction model")

    @property
    def extraction_model(self) -> str | None:
        return None

    async def _post(
        self, url: str, payload: dict[str, Any], token: str | None, timeout: float
    ) -> tuple[int, Any]:
        """One JSON request. Returns the status and the decoded body (or None)."""
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            async with asyncio.timeout(timeout):
                response = await self._session.post(url, json=payload, headers=headers)
                try:
                    return response.status, await response.json(content_type=None)
                except ValueError:
                    return response.status, None
        except TimeoutError as err:
            raise ProviderError(f"no answer within {timeout:g} seconds") from err
        except aiohttp.ClientError as err:
            raise ProviderError(f"could not reach {self.name}: {err}") from err

    def _answers(self, status: int, data: Any, result: Any) -> dict[str, Any]:
        """Turn a reply into answers, or raise the fitting error."""
        if status in (401, 403):
            raise ProviderAuthError(_error_text(data) or f"HTTP {status}")
        if status >= 400 or not isinstance(data, dict):
            raise ProviderError(_error_text(data) or f"HTTP {status}")
        if not isinstance(result, dict) or not isinstance(result.get("answers"), dict):
            raise ProviderError("the answer has no 'answers' part")
        return result


class CloudflareProvider(Provider):
    """Clef, Clef-flash and Clairic on Cloudflare Workers AI."""

    name = "Cloudflare"
    default_model = "clef-flash"
    models = tuple(CLOUDFLARE_DECISION_MODELS)
    supports_extract = True

    def __init__(
        self, session: aiohttp.ClientSession, account_id: str, api_token: str
    ) -> None:
        super().__init__(session)
        self._account_id = account_id
        self._api_token = api_token

    @property
    def extraction_model(self) -> str | None:
        return CLOUDFLARE_EXTRACTION_MODEL

    async def decide(
        self, model: str, state: Any, questions: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        payload = {"model": model, "state": state, "questions": questions}
        return await self._run(CLOUDFLARE_DECISION_MODELS[model], payload, timeout)

    async def extract(
        self,
        text: str,
        fields: dict[str, Any],
        reference_date: str | None,
        timeout: float,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": CLOUDFLARE_EXTRACTION_MODEL,
            "state": text,
            "fields": fields,
        }
        if reference_date:
            payload["reference_date"] = reference_date
        return await self._run(CLOUDFLARE_EXTRACTION_MODEL_ID, payload, timeout)

    async def _run(
        self, model_id: str, payload: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        url = CLOUDFLARE_URL.format(account_id=self._account_id, model_id=model_id)
        status, data = await self._post(url, payload, self._api_token, timeout)
        if isinstance(data, dict) and status < 400 and data.get("success") is False:
            raise ProviderError(_error_text(data) or "Cloudflare reported an error")
        # Cloudflare wraps a model's answer in {"result": ...}.
        result = data.get("result", data) if isinstance(data, dict) else None
        return self._answers(status, data, result)


class SystemOneProvider(Provider):
    """Any server that speaks the System One API: POST <address>/v1/systemone.

    That covers hosted decision models (Jev and others) and local ones, for
    example Ollama running Clef-flash on a computer at home.
    """

    name = "The server"

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        api_token: str | None,
        model: str,
    ) -> None:
        super().__init__(session)
        self._url = system_one_url(base_url)
        self._api_token = api_token or None
        self.default_model = model

    async def validate(self) -> None:
        """One tiny request; a local server may need to load the model first."""
        await self.decide(
            self.default_model, TEST_STATE, TEST_QUESTIONS, VALIDATE_TIMEOUT_LOCAL
        )

    async def decide(
        self, model: str, state: Any, questions: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        payload = {"model": model, "state": state, "questions": questions}
        status, data = await self._post(self._url, payload, self._api_token, timeout)
        return self._answers(status, data, data)


def normalize_base_url(value: str) -> str:
    """An address as typed, without a trailing slash, /v1 or the full path."""
    url = value.strip().rstrip("/")
    for ending in (SYSTEM_ONE_PATH, "/v1"):
        if url.endswith(ending):
            url = url[: -len(ending)]
    return url.rstrip("/")


def system_one_url(base_url: str) -> str:
    return normalize_base_url(base_url) + SYSTEM_ONE_PATH


def provider_from_config(
    session: aiohttp.ClientSession, data: Mapping[str, Any]
) -> Provider:
    """The provider an entry's stored data describes."""
    if data.get(CONF_PROVIDER, PROVIDER_CLOUDFLARE) == PROVIDER_SYSTEM_ONE:
        return SystemOneProvider(
            session, data[CONF_BASE_URL], data.get(CONF_API_TOKEN), data[CONF_MODEL]
        )
    return CloudflareProvider(session, data[CONF_ACCOUNT_ID], data[CONF_API_TOKEN])


def _error_text(data: Any) -> str | None:
    """A provider's error message as one line, when there is one.

    Cloudflare: {"errors": [{"message": ...}]}. System One servers:
    {"error": "..."} or {"error": {"message": "..."}}.
    """
    if not isinstance(data, dict):
        return None
    messages = [
        str(error.get("message"))
        for error in data.get("errors") or []
        if isinstance(error, dict) and error.get("message")
    ]
    error = data.get("error")
    if isinstance(error, str) and error:
        messages.append(error)
    elif isinstance(error, dict) and error.get("message"):
        messages.append(str(error["message"]))
    return "; ".join(messages) or None
