import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from uuid import uuid4
import httpx, yaml
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from app.config import settings
from app.calendar_client import Calendar
from app.errors import Problem
from app.repositories.store import engine
from app.services.core import sweeper
from app.routers.api import router


@asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(
        base_url=settings.calendar_base_url, trust_env=False
    ) as client:
        app.state.calendar = Calendar(client)
        task = asyncio.create_task(sweeper())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await engine.dispose()


app = FastAPI(lifespan=lifespan)
app.include_router(router)
spec = yaml.safe_load(
    (Path(__file__).parent.parent / "openapi.yaml").read_text(encoding="utf8")
)
app.openapi = lambda: spec

codes = {
    "INVALID_REQUEST": 400,
    "UNAUTHORIZED": 401,
    "FORBIDDEN": 403,
    "NOT_FOUND": 404,
    "VALIDATION_ERROR": 422,
    "NON_WORKING_DAY": 422,
    "SLOT_TAKEN": 409,
    "INVALID_STATE": 409,
    "RESOURCE_INACTIVE": 409,
    "BOOKING_LIMIT_REACHED": 409,
    "ALREADY_WAITING": 409,
    "SLOT_NOT_BOOKED": 409,
    "OWN_SLOT": 409,
    "IDEMPOTENCY_MISMATCH": 409,
}


def error(number, code, message, details):
    return JSONResponse(
        {
            "error": dict(
                code=code, message=message, details=details, request_id=uuid4().hex
            )
        },
        status_code=number,
        headers={"WWW-Authenticate": "Bearer"} if number == 401 else None,
    )


@app.exception_handler(Problem)
async def domain(request, exc):
    return error(codes[exc.code], exc.code, str(exc), exc.details)


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    details = [
        dict(field=".".join(map(str, e["loc"][1:])), issue=e["type"], message=e["msg"])
        for e in exc.errors()
    ]
    return error(422, "VALIDATION_ERROR", "Некорректные данные", details)


@app.exception_handler(HTTPException)
async def routing(request, exc):
    return error(
        exc.status_code,
        "NOT_FOUND" if exc.status_code == 404 else "INVALID_REQUEST",
        "Недоступный маршрут",
        [],
    )


@app.exception_handler(Exception)
async def unexpected(request, exc):
    return error(500, "INTERNAL_ERROR", "Внутренняя ошибка", [])
