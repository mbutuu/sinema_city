import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.admin.routes import router as admin_router
from app.booking.claims import BookingError
from app.booking.routes import router as booking_router
from app.catalogue.routes import router as catalogue_router
from app.config import settings
from app.payments.routes import dev as dev_router
from app.payments.routes import router as payments_router

logging.basicConfig(level=logging.INFO)

settings.check()

app = FastAPI(title="Sinema City API (demo)", docs_url="/api/docs", openapi_url="/api/openapi.json")


@app.exception_handler(BookingError)
def booking_error(_: Request, exc: BookingError):
    return JSONResponse({"detail": {"code": exc.code, "message": exc.message, **exc.extra}}, status_code=exc.status)


@app.middleware("http")
async def noindex(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


app.include_router(catalogue_router)
app.include_router(admin_router)
app.include_router(booking_router)
app.include_router(payments_router)
if settings.env == "development":
    app.include_router(dev_router)


@app.get("/api/health")
def health():
    return {"ok": True, "demo": "Demo: no real tickets are sold", "payments": settings.payment_provider}
