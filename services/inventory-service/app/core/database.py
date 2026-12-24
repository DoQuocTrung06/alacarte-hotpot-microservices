"""Database setup, dynamic session dependency, and full 23-table model registration."""

from collections.abc import Generator

from shared.database import (
    create_engine_from_settings,
    create_session_factory,
    init_db,
)
from sqlalchemy import Engine, text
from sqlalchemy.orm import DeclarativeBase, Session

from app.core.config import settings


class Base(DeclarativeBase):
    """Declarative model registry owned by Inventory Service."""

    pass


engine: Engine = create_engine_from_settings(settings)
SessionLocal = create_session_factory(engine)


def get_db() -> Generator[Session, None, None]:
    """Yield a database session from the active SessionLocal so test patching applies."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_database() -> None:
    """Register all Inventory Service ORM models and create tables."""
    from app.models.daily_stock_availability import (  # noqa: F401, PLC0415
        DailyStockAvailability,
    )
    from app.models.event_outbox import EventOutbox  # noqa: F401, PLC0415
    from app.models.ingredient import Ingredient  # noqa: F401, PLC0415
    from app.models.ingredient_price_history import (  # noqa: F401, PLC0415
        IngredientPriceHistory,
    )
    from app.models.kds_shift_prep import KdsShiftPrep  # noqa: F401, PLC0415
    from app.models.label_template_config import LabelTemplateConfig  # noqa: F401, PLC0415
    from app.models.prep_template import PrepTemplate  # noqa: F401, PLC0415
    from app.models.processed_event import ProcessedEvent  # noqa: F401, PLC0415
    from app.models.purchase_order import PurchaseOrder  # noqa: F401, PLC0415
    from app.models.purchase_order_line import PurchaseOrderLine  # noqa: F401, PLC0415
    from app.models.recipe import Recipe  # noqa: F401, PLC0415
    from app.models.recipe_item import RecipeItem  # noqa: F401, PLC0415
    from app.models.shelf_life_label import ShelfLifeLabel  # noqa: F401, PLC0415
    from app.models.shelf_life_rule import ShelfLifeRule  # noqa: F401, PLC0415
    from app.models.shrinkage_reset_audit_log import (  # noqa: F401, PLC0415
        ShrinkageResetAuditLog,
    )
    from app.models.stock import Stock  # noqa: F401, PLC0415
    from app.models.stock_adjustment import StockAdjustment  # noqa: F401, PLC0415
    from app.models.stock_hold import StockHold  # noqa: F401, PLC0415
    from app.models.stock_issue import StockIssue  # noqa: F401, PLC0415
    from app.models.stock_ledger import StockLedger  # noqa: F401, PLC0415
    from app.models.stock_receipt import StockReceipt  # noqa: F401, PLC0415
    from app.models.stock_receipt_line import StockReceiptLine  # noqa: F401, PLC0415
    from app.models.stock_transfer import StockTransfer  # noqa: F401, PLC0415
    from app.models.stock_transfer_line import StockTransferLine  # noqa: F401, PLC0415
    from app.models.stock_transfer_status import StockTransferStatus  # noqa: F401, PLC0415
    from app.models.stocktake import Stocktake  # noqa: F401, PLC0415
    from app.models.supplier import Supplier  # noqa: F401, PLC0415
    from app.models.supplier_ingredient_sku import (  # noqa: F401, PLC0415
        SupplierIngredientSku,
    )
    from app.models.warehouse import Warehouse  # noqa: F401, PLC0415
    from app.models.warehouse_type import WarehouseType  # noqa: F401, PLC0415
    from app.models.waste_disposal import WasteDisposal  # noqa: F401, PLC0415

    init_db(Base.metadata, engine)
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(
                text("ALTER TABLE ingredients ADD COLUMN IF NOT EXISTS specification VARCHAR(255);")
            )
            conn.execute(
                text("ALTER TABLE ingredients ADD COLUMN IF NOT EXISTS usage_instructions TEXT;")
            )
            conn.execute(text("ALTER TABLE ingredients ADD COLUMN IF NOT EXISTS image_url TEXT;"))
            conn.execute(
                text("ALTER TABLE prep_templates ADD COLUMN IF NOT EXISTS code VARCHAR(64);")
            )
            conn.execute(
                text(
                    "ALTER TABLE suppliers "
                    "ADD COLUMN IF NOT EXISTS is_primary BOOLEAN NOT NULL DEFAULT FALSE;"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE suppliers "
                    "ADD COLUMN IF NOT EXISTS backup_supplier_ids JSONB NOT NULL DEFAULT '[]'::jsonb;"  # noqa: E501
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE stocktakes "
                    "ADD COLUMN IF NOT EXISTS pulled_receipts_json JSONB NOT NULL DEFAULT '[]'::jsonb;"  # noqa: E501
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE stocktakes "
                    "ADD COLUMN IF NOT EXISTS pulled_exports_json JSONB NOT NULL DEFAULT '[]'::jsonb;"  # noqa: E501
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE stocktakes "
                    "ADD COLUMN IF NOT EXISTS shrinkage_value NUMERIC(14,2) NOT NULL DEFAULT 0.00;"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE stocktakes "
                    "ADD COLUMN IF NOT EXISTS shrinkage_alert_threshold "
                    "NUMERIC(14,2) NOT NULL DEFAULT 50000000.00;"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE stocktakes "
                    "ADD COLUMN IF NOT EXISTS shrinkage_alert_triggered "
                    "BOOLEAN NOT NULL DEFAULT FALSE;"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE daily_stock_availability "
                    "ADD COLUMN IF NOT EXISTS main_max_servings INTEGER NOT NULL DEFAULT 0;"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE daily_stock_availability "
                    "ADD COLUMN IF NOT EXISTS needs_replenishment BOOLEAN NOT NULL DEFAULT FALSE;"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE purchase_order_lines "
                    "ADD COLUMN IF NOT EXISTS supplier_sku VARCHAR(100);"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE purchase_order_lines "
                    "ADD COLUMN IF NOT EXISTS supplier_item_name VARCHAR(255);"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE stock_ledger "
                    "ADD COLUMN IF NOT EXISTS supplier_sku VARCHAR(100);"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE stock_ledger "
                    "ADD COLUMN IF NOT EXISTS supplier_item_name VARCHAR(255);"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE stock_receipt_lines "
                    "ADD COLUMN IF NOT EXISTS supplier_sku VARCHAR(100);"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE stock_receipt_lines "
                    "ADD COLUMN IF NOT EXISTS supplier_item_name VARCHAR(255);"
                )
            )
            conn.execute(
                text("ALTER TABLE ingredients ADD COLUMN IF NOT EXISTS sku VARCHAR(64);")
            )
            conn.execute(
                text(
                    "UPDATE ingredients "
                    "SET sku = 'NVL-' || UPPER(SUBSTRING(REPLACE(id, '-', '') FROM 1 FOR 8)) "
                    "WHERE sku IS NULL OR BTRIM(sku) = '';"
                )
            )
            conn.execute(
                text("CREATE UNIQUE INDEX IF NOT EXISTS ix_ingredients_sku ON ingredients (sku);")
            )
            conn.execute(
                text(
                    "ALTER TABLE waste_disposals "
                    "ADD COLUMN IF NOT EXISTS unit_cost NUMERIC(12,4) NOT NULL DEFAULT 0.0000;"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE waste_disposals "
                    "ADD COLUMN IF NOT EXISTS loss_value NUMERIC(14,2) NOT NULL DEFAULT 0.00;"
                )
            )
            conn.execute(
                text(
                    "UPDATE waste_disposals wd "
                    "SET unit_cost = i.unit_cost, "
                    "loss_value = ROUND(wd.quantity * i.unit_cost, 2) "
                    "FROM ingredients i "
                    "WHERE wd.ingredient_id = i.id AND wd.loss_value = 0 AND i.unit_cost > 0;"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE shrinkage_reset_audit_logs "
                    "ALTER COLUMN stocktake_id DROP NOT NULL;"
                )
            )
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as auto_conn:
            auto_conn.execute(text("ALTER TYPE warehousetype ADD VALUE IF NOT EXISTS 'ZONE';"))
            auto_conn.execute(
                text(
                    "UPDATE warehouses SET warehouse_type = 'ZONE' "
                    "WHERE warehouse_type::text IN ('KITCHEN', 'BAR');"
                )
            )
