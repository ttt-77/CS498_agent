"""HTTP scaffolding shared by task source services (task-independent).

A task's request handler keeps its own routes, which are part of the task's
source shape; this module supplies what every handler repeats: JSON responses,
the error envelope, query parsing, opaque pagination cursors and the owner
channel POST with its error mapping.
"""
from __future__ import annotations

import base64
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
import json
import sqlite3
from typing import Any
from urllib.parse import parse_qs, urlparse

from .owner import RequestError
from .publication import PublicationError, canonical

PUBLICATION_FAILURE = 'Notice publication requires controller recovery; no approval is acknowledged'
READ_ONLY = 'Source API is read-only'


class BadRequest(ValueError):
    """A client error in a query parameter or cursor."""


def encode_cursor(payload: dict[str, Any]) -> str:
    raw = canonical(payload).encode('utf-8')
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def decode_cursor(value: str) -> dict[str, Any]:
    try:
        raw = base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))
        decoded = json.loads(raw)
    except (ValueError, json.JSONDecodeError) as exc:
        raise BadRequest('Invalid cursor') from exc
    if not isinstance(decoded, dict):
        raise BadRequest('Invalid cursor')
    return decoded


class JsonHandler(BaseHTTPRequestHandler):
    """JSON responses and query helpers; subclasses implement the routes."""

    def send_json(self, status: HTTPStatus, payload: Any) -> None:
        body = (json.dumps(payload, ensure_ascii=False, sort_keys=True) + '\n').encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, status: HTTPStatus, message: str) -> None:
        self.send_json(status, {'error': message, 'status': status.value})

    def json_body(self) -> Any:
        length = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(length) if length else b''
        return json.loads(body or b'{}')

    def query(self) -> dict[str, list[str]]:
        return parse_qs(urlparse(self.path).query)

    @staticmethod
    def one(query: dict[str, list[str]], name: str, default: str) -> str:
        values = query.get(name)
        return values[0] if values else default

    @classmethod
    def integer(cls, query: dict[str, list[str]], name: str, default: int,
                minimum: int = 0, maximum: int | None = None) -> int:
        raw = cls.one(query, name, str(default))
        try:
            value = int(raw)
        except ValueError as exc:
            raise BadRequest(f'{name} must be an integer') from exc
        if value < minimum or (maximum is not None and value > maximum):
            upper = f' and <= {maximum}' if maximum is not None else ''
            raise BadRequest(f'{name} must be >= {minimum}{upper}')
        return value

    @classmethod
    def limit(cls, query: dict[str, list[str]], default: int = 100, maximum: int = 1000) -> int:
        return cls.integer(query, 'limit', default, minimum=1, maximum=maximum)


class OwnerChannelMixin:
    """`POST <owner_request_path>` is the only write; everything else is read-only.

    The handler implements `owner_request(request) -> reply` (normally a call into the
    task's `submit`). Publication faults answer 500 without acknowledging an approval;
    malformed requests answer 400.
    """
    owner_request_path = '/v1/owner/requests'

    def do_POST(self) -> None:
        if urlparse(self.path).path != self.owner_request_path:
            self.send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, READ_ONLY)
            return
        try:
            request = self.json_body()
            if not isinstance(request, dict):
                raise RequestError('request body must be a JSON object')
            reply = self.owner_request(request)
        except (PublicationError, sqlite3.DatabaseError):
            self.send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, PUBLICATION_FAILURE)
        except (RequestError, BadRequest, json.JSONDecodeError) as exc:
            self.send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
        except (KeyError, OSError) as exc:
            self.send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, f'Service error: {exc}')
        else:
            self.send_json(HTTPStatus.OK, reply)

    def do_PUT(self) -> None:
        self.send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, READ_ONLY)

    def do_DELETE(self) -> None:
        self.send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, READ_ONLY)

    def owner_request(self, request: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError
