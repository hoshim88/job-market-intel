"""Decides which errors mean that a whole service is down, so the pipeline must stop."""

import openai
import psycopg
import requests
from tavily.errors import ForbiddenError, InvalidAPIKeyError, UsageLimitExceededError


class ServiceError(Exception):
    """A whole service cannot be used. The message is written by us, so it is safe to log."""


def find_service_problem(error: Exception) -> str | None:
    """Return a clear message if the error is about a whole service. Return None if it is about one job."""
    if isinstance(error, ServiceError):
        return str(error)

    # Tavily. A TimeoutError or BadRequestError can come from one slow or bad page, so they are not here.
    if isinstance(error, InvalidAPIKeyError):
        return "Tavily does not accept the API key"
    if isinstance(error, ForbiddenError):
        return "Tavily refused the request: no credits left, or no access"
    if isinstance(error, UsageLimitExceededError):
        return "Tavily says there are too many requests"
    if isinstance(error, requests.RequestException):  # in this project, only Tavily uses requests
        return "Tavily is not reachable or has a server error"

    # OpenAI
    if isinstance(error, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return "OpenAI does not accept the API key, or the key has no access"
    if isinstance(error, openai.RateLimitError) and error.code == "insufficient_quota":
        return "There are no OpenAI credits left"
    # A timeout is also a connection error in this package, but it can happen for one job only.
    if isinstance(error, openai.APIConnectionError) and not isinstance(error, openai.APITimeoutError):
        return "OpenAI is not reachable"

    # Database
    if isinstance(error, (psycopg.OperationalError, psycopg.InterfaceError)):
        return "The database is not reachable"
    return None


def raise_if_service_error(error: Exception) -> None:
    """Raise a ServiceError if the error is about a whole service. Otherwise do nothing."""
    problem = find_service_problem(error)
    if problem:
        raise ServiceError(problem) from error


def can_retry_tavily(error: Exception) -> bool:
    """Return True if the same Tavily call may work a few seconds later."""
    if isinstance(error, UsageLimitExceededError):
        return True
    if isinstance(error, requests.HTTPError):
        return error.response is not None and error.response.status_code >= 500
    return isinstance(error, requests.RequestException)
