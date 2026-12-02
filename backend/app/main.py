"""Loopback foundation API. The only public data is operational status."""

from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException

from scripts.project import ProbeError, runtime_database


class Health(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["ok", "unavailable"]


class Problem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str = "about:blank"
    title: str
    status: int
    detail: str
    code: str
    trace_id: UUID


class ProblemResponse(JSONResponse):
    media_type = "application/problem+json"


app = FastAPI(title="EvidenceOS foundation", version="0.1.0", docs_url=None, redoc_url=None)


def problem(status, title, detail, code, headers=None):
    payload = Problem(
        title=title, status=status, detail=detail, code=code, trace_id=uuid4()
    )
    return ProblemResponse(
        status_code=status, content=payload.model_dump(mode="json"), headers=headers
    )


@app.middleware("http")
async def prevent_status_caching(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(HTTPException)
async def http_error(_request: Request, exc: HTTPException):
    if exc.status_code == 404:
        return problem(404, "Not found", "This route is unavailable.", "not_found")
    if exc.status_code == 405:
        return problem(405, "Method not allowed", "Use a supported HTTP method.",
                       "method_not_allowed", exc.headers)
    return problem(exc.status_code, "Request failed", "The request could not be processed.",
                   "request_failed", exc.headers)


@app.get("/health/live", response_model=Health, operation_id="healthLive")
def live():
    return Health(status="ok")


@app.get(
    "/health/ready", response_model=Health, operation_id="healthReady",
    responses={503: {
        "description": "Database prerequisite unavailable",
        "content": {"application/problem+json": {"schema": Problem.model_json_schema()}},
    }},
)
def ready():
    try:
        runtime_database()
    except ProbeError:
        return problem(503, "Service unavailable", "The local database prerequisite failed.",
                       "database_unavailable")
    return Health(status="ok")
