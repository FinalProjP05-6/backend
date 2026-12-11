from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import storage
from app.api import admin, claims, documents, hr_calendar, people, policies, schedule
from app.logging_config import configure_logging


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    # A wrong storage setting (s3 without a bucket, local inside Kubernetes) stops the api before it
    # accepts any request, instead of failing uploads one by one.
    storage.get_storage()
    yield


app = FastAPI(title="backend", lifespan=lifespan)
app.include_router(claims.router)
app.include_router(documents.router)
app.include_router(policies.router)
app.include_router(people.router)
app.include_router(schedule.router)
app.include_router(hr_calendar.router)
app.include_router(admin.router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
