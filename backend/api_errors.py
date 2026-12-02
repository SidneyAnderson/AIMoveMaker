"""Addendum error envelope (v1.4 Section A12.4): {"error_code", "message", "detail"}.

FastAPI places an HTTPException's `detail` under the response's "detail" key, so clients read
`response.detail.error_code`. The code is also sent as the `X-Error-Code` header, matching the v1 pattern in
`backend/dependencies.py`.
"""
from typing import Any, NoReturn

from fastapi import HTTPException


def api_error(status_code: int, error_code: str, message: str, detail: Any = None) -> HTTPException:
    body: dict[str, Any] = {"error_code": error_code, "message": message}
    if detail is not None:
        body["detail"] = detail
    return HTTPException(status_code=status_code, detail=body, headers={"X-Error-Code": error_code})


def raise_api_error(status_code: int, error_code: str, message: str, detail: Any = None) -> NoReturn:
    raise api_error(status_code, error_code, message, detail)
