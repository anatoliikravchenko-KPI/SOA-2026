import os
from fastapi import FastAPI

service_name = os.getenv("SERVICE_NAME", "manufacturing-service")

app = FastAPI(
    title=service_name,
    description="Manufacturing management system",
    version="0.2.0",
)


@app.get("/health", tags=["System"])
def health() -> dict[str, str]:
    return {
        "service": service_name,
        "status": "ok",
    }


if service_name == "order-service":
    from services.orders import router
    app.include_router(router)


if service_name == "preparation-service":
    from services.preparation import router
    app.include_router(router)


if service_name == "production-service":
    from services.production import router
    app.include_router(router)


if service_name == "production-service":
    from services.parts import router
    app.include_router(router)


if service_name == "quality-service":
    from services.quality import router
    app.include_router(router)


if service_name == "history-service":
    from services.history import router
    app.include_router(router)


if service_name == "quality-service":
    from services.releases import router
    app.include_router(router)


if service_name == "order-service":
    from services.readiness import router
    app.include_router(router)


if service_name == "workflow-service":
    from services.workflow import router
    app.include_router(router)
