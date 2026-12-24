"""Main FastAPI application for Inventory & Procurement Microservice."""

import uvicorn
from fastapi_controllers import create_router
from shared.app_factory import create_app, parse_cors_origins
from sqlalchemy import Engine

from app.controllers import (
    availability,
    hold,
    ingredient,
    kds_shift_prep,
    purchase_order,
    recipe,
    shelf_life,
    stock,
    stock_adjustment,
    stock_issue,
    stock_receipt,
    stock_transfer,
    stocktake,
    supplier,
    traceability,
    warehouse,
    waste_disposal,
)
from app.core import database as db_module
from app.core.config import settings
from app.core.database import Base, init_database


def get_engine() -> Engine:
    """Return the active engine dynamically so test monkeypatches take effect."""
    return db_module.engine


routers = [
    create_router(warehouse.WarehouseController),
    create_router(ingredient.IngredientController),
    create_router(recipe.RecipeController),
    create_router(stock.StockController),
    create_router(stock_receipt.StockReceiptController),
    create_router(stock_issue.StockIssueController),
    create_router(stock_transfer.StockTransferController),
    create_router(stocktake.StocktakeController),
    create_router(stock_adjustment.StockAdjustmentController),
    create_router(hold.HoldController),
    create_router(shelf_life.ShelfLifeController),
    create_router(waste_disposal.WasteDisposalController),
    create_router(supplier.SupplierController),
    create_router(purchase_order.PurchaseOrderController),
    create_router(traceability.TraceabilityController),
    create_router(traceability.StockByLotController),
    create_router(availability.AvailabilityController),
    create_router(kds_shift_prep.KdsShiftPrepController),
]

app = create_app(
    settings=settings,
    routers=routers,
    base_metadata=Base.metadata,
    get_engine=get_engine,
    on_startup=init_database,
    enable_metrics=settings.METRICS_ENABLED,
    enable_request_id=True,
    enable_error_handlers=True,
    cors_origins=parse_cors_origins(settings.CORS_ORIGINS),
    service_name=settings.SERVICE_NAME,
)

if __name__ == "__main__":
    uvicorn.run(
        app,
        host="0.0.0.0",  # noqa: S104 - required for container port mapping
        port=80,
        reload=False,
    )
