"""Public receipt page, public receipt JSON and metrics (B5).

The package exports ``router`` so ``backend.api.app`` can mount it with
``app.include_router(backend.public.router)``.
"""

from .router import router

__all__ = ["router"]
