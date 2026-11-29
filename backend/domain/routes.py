"""Expose bench calibration, observations, recalls and teardown APIs."""
from fastapi import APIRouter

from domain import (
    fixture_routes, inspection_routes, recall_routes, reference_routes, run_routes,
)

router = APIRouter()
for module in (fixture_routes, reference_routes, run_routes, inspection_routes, recall_routes):
    router.include_router(module.router)
