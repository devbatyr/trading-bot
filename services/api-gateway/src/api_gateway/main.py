"""FastAPI application entry point."""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from shared.config import get_config
from shared.logger import setup_logging

from api_gateway.routers import signals, positions, stats, account, health, mode, learning


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler."""
    # Startup
    config = get_config()
    setup_logging(level=config.log_level, json_format=config.json_logs)

    yield

    # Shutdown


def create_app() -> FastAPI:
    """Create FastAPI application."""
    config = get_config()

    app = FastAPI(
        title="Trading Platform API",
        description="REST API for Binance Futures trading platform",
        version="0.1.0",
        lifespan=lifespan,
    )

    # CORS middleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Include routers
    app.include_router(health.router, tags=["health"])
    app.include_router(signals.router, prefix="/api/v1/signals", tags=["signals"])
    app.include_router(positions.router, prefix="/api/v1/positions", tags=["positions"])
    app.include_router(stats.router, prefix="/api/v1/stats", tags=["stats"])
    app.include_router(account.router, prefix="/api/v1/account", tags=["account"])
    app.include_router(mode.router, prefix="/api/v1/mode", tags=["mode"])
    app.include_router(learning.router, prefix="/api/v1/learning", tags=["learning"])

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    config = get_config()
    uvicorn.run(
        "api_gateway.main:app",
        host=config.api_host,
        port=config.api_port,
        reload=True,
    )
