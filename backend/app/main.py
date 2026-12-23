"""Loopback API for health, sessions and the EvidenceOS workspace."""

from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException

from scripts.project import ProbeError, runtime_database
from backend.app.evaluation import router as evaluation
from backend.app.ingestion_api import install_ingestion
from backend.app.investigations import router as investigations
from backend.app.notes import router as notes
from backend.app.retrieval_api import install_retrieval
from backend.app.workspace import WorkspaceError, install_workspace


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


health = APIRouter()


def problem(status, title, detail, code, headers=None):
    payload = Problem(
        title=title, status=status, detail=detail, code=code, trace_id=uuid4()
    )
    return ProblemResponse(
        status_code=status, content=payload.model_dump(mode="json"), headers=headers
    )


async def prevent_status_caching(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


async def http_error(_request: Request, exc: HTTPException):
    if exc.status_code == 404:
        return problem(404, "Not found", "This route is unavailable.", "not_found")
    if exc.status_code == 405:
        return problem(405, "Method not allowed", "Use a supported HTTP method.",
                       "method_not_allowed", exc.headers)
    return problem(exc.status_code, "Request failed", "The request could not be processed.",
                   "request_failed", exc.headers)


@health.get("/health/live", response_model=Health, operation_id="healthLive")
def live():
    return Health(status="ok")


@health.get(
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


async def workspace_error(_request: Request, exc: WorkspaceError):
    return problem(exc.status, "Request failed", exc.detail, exc.code)


async def database_error(_request: Request, _exc: ProbeError):
    return problem(503, "Service unavailable", "The local database could not complete this request.",
                   "database_unavailable")


async def validation_error(_request: Request, _exc: RequestValidationError):
    return problem(422, "Invalid input", "Check the submitted fields or route parameters.", "invalid_input")


def create_app(*, generation=None, note_keys=None, **workspace_options):
    api = FastAPI(title="EvidenceOS", version="0.1.0", docs_url=None, redoc_url=None)
    api.middleware("http")(prevent_status_caching)
    api.add_exception_handler(HTTPException, http_error)
    api.add_exception_handler(WorkspaceError, workspace_error)
    api.add_exception_handler(ProbeError, database_error)
    api.add_exception_handler(RequestValidationError, validation_error)
    api.include_router(health)
    install_workspace(api, **workspace_options)
    install_ingestion(api)
    install_retrieval(api)
    api.include_router(investigations)
    api.include_router(notes)
    api.include_router(evaluation)
    api.state.generation = generation
    api.state.note_keys = note_keys
    return api


app = create_app()
