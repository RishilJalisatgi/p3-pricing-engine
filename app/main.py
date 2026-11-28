"""FastAPI entrypoint. Stage 00: health endpoint only.

POST /quote is added in Stage 03 (API stage); engine logic lives in app/engine
and never imports FastAPI.
"""
from fastapi import FastAPI

app = FastAPI(
    title="Aptos P3 - Promotion and Pricing Engine",
    version="0.0.0-stage00",
    description="Level 1 promotion engine. Stage 00: foundation only.",
)


@app.get("/health", tags=["ops"])
def health() -> dict:
    return {"status": "ok", "service": "p3-pricing-engine", "stage": 0}
