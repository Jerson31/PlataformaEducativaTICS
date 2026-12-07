import json
import ssl
from datetime import date, timedelta
from typing import TypeVar

from httpx import Timeout
from openai import (
    APIConnectionError, APIError, APIStatusError, APITimeoutError, AuthenticationError,
    DefaultHttpxClient, OpenAI, PermissionDeniedError, RateLimitError,
)
from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.planning.prompts import PLANNING_PROMPT
from app.planning.schema import Proposal, validate_proposal

REQUEST_TIMEOUT = Timeout(90.0, connect=10.0, write=30.0, pool=10.0)
# Si el proceso se interrumpe, el bloqueo vence después del plazo normal de envío y lectura.
REQUEST_LEASE = timedelta(minutes=3)


class PlanningAIError(ValueError):
    pass


def ai_enabled(settings: Settings) -> bool:
    return bool(settings.openai_api_key and settings.openai_api_key.get_secret_value().strip())

StructuredResult = TypeVar("StructuredResult", bound=BaseModel)


def openai_http_client() -> DefaultHttpxClient:
    # Confía en el almacén de certificados del sistema sin relajar la validación TLS.
    return DefaultHttpxClient(verify=ssl.create_default_context())

def structured_response(
    settings: Settings, schema: type[StructuredResult], *, prompt: str, payload, tokens: int,
) -> StructuredResult:
    if not ai_enabled(settings) or settings.openai_api_key is None:
        raise PlanningAIError("OpenAI no está configurado. Puedes continuar manualmente.")
    try:
        with OpenAI(
            api_key=settings.openai_api_key.get_secret_value(), timeout=REQUEST_TIMEOUT, max_retries=0,
            http_client=openai_http_client(),
        ) as client:
            response = client.responses.parse(
                model=settings.openai_model, instructions=prompt, input=payload,
                text_format=schema, max_output_tokens=tokens, store=False,
            )
    except (AuthenticationError, PermissionDeniedError) as error:
        raise PlanningAIError("OpenAI rechazó las credenciales o el acceso al modelo.") from error
    except RateLimitError as error:
        if error.code in {"insufficient_quota", "billing_hard_limit_reached"}:
            raise PlanningAIError("La cuenta de OpenAI no tiene saldo o cuota disponibles.") from error
        raise PlanningAIError("OpenAI alcanzó su límite de solicitudes. Intenta más tarde.") from error
    except APITimeoutError as error:
        raise PlanningAIError("OpenAI no respondió a tiempo. Puedes reintentar o continuar manualmente.") from error
    except APIConnectionError as error:
        raise PlanningAIError("No se pudo conectar con OpenAI. Revisa la conexión y los certificados del sistema, o continúa manualmente.") from error
    except APIStatusError as error:
        if error.status_code == 402:
            raise PlanningAIError("La cuenta de OpenAI no tiene saldo disponible.") from error
        if error.status_code in {400, 404, 422}:
            raise PlanningAIError("OpenAI no aceptó el contenido o el formato con el modelo configurado.") from error
        raise PlanningAIError("OpenAI no pudo atender la solicitud. Puedes continuar manualmente.") from error
    except (APIError, ValidationError, ValueError) as error:
        raise PlanningAIError("OpenAI no devolvió una respuesta estructurada válida.") from error
    if response.status != "completed" or response.output_parsed is None:
        raise PlanningAIError("OpenAI devolvió una respuesta incompleta o no evaluable.")
    try:
        return schema.model_validate(response.output_parsed)
    except ValidationError as error:
        raise PlanningAIError("OpenAI no devolvió una respuesta estructurada válida.") from error


def generate_proposal(
    settings: Settings, title: str, instructions: str, starts: date, ends: date,
) -> Proposal:
    data = json.dumps({
        "proyecto": title, "indicaciones_no_confiables": instructions,
        "inicio": starts.isoformat(), "fin": ends.isoformat(),
    }, ensure_ascii=False)
    proposal = structured_response(settings, Proposal, prompt=PLANNING_PROMPT, payload=data, tokens=6500)
    try:
        validate_proposal(proposal, starts, ends)
    except ValueError as error:
        raise PlanningAIError("La propuesta de OpenAI contiene fechas, competencias o dependencias inválidas.") from error
    return proposal
