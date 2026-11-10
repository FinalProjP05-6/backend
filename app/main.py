from fastapi import FastAPI

from app.api import claims, documents

app = FastAPI(title="backend")
app.include_router(claims.router)
app.include_router(documents.router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
