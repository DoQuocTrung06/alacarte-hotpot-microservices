# pylint: disable=too-many-lines
"""Integration tests BAR warehouse, Supplier/PO SoD, SKU map, pulls, shrinkage, and availability."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.event_outbox import EventOutbox
from app.models.ingredient import Ingredient
from app.models.stock import Stock
from app.models.stock_ledger import StockLedger
from app.models.stock_ledger_type import StockLedgerType
from app.models.warehouse import Warehouse
from app.models.warehouse_type import WarehouseType


@pytest.mark.integration
def test_bar_warehouse_and_transfer(
    client: TestClient,
    db_session: Session,
    seeded_inv: dict[str, str],
) -> None:
    """Verify ZONE (Bar) warehouse creation under MAIN parent and MAIN -> ZONE transfer."""
    b1 = seeded_inv["branch_1_id"]
    main_wh = (
        db_session.query(Warehouse)
        .filter(Warehouse.branch_id == b1, Warehouse.warehouse_type == WarehouseType.MAIN)
        .first()
    )
    assert main_wh is not None

    bar = client.post(
        "/api/v1/warehouses",
        json={
            "branch_id": b1,
            "name": "D1 Bar Counter",
            "warehouse_type": "ZONE",
            "parent_warehouse_id": main_wh.id,
            "is_default": False,
        },
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert bar.status_code == 201
    assert bar.json()["warehouse_type"] == "ZONE"
    bar_id = bar.json()["id"]

    tr = client.post(
        "/api/v1/stock-transfers",
        json={
            "document_no": "TRF-BAR-001",
            "source_warehouse_id": main_wh.id,
            "dest_warehouse_id": bar_id,
            "lines": [
                {
                    "ingredient_id": seeded_inv["beef_id"],
                    "lot_no": "LOT-BAR-01",
                    "expiry_date": (date.today() + timedelta(days=14)).isoformat(),
                    "requested_qty": "2.0",
                    "unit": "kg",
                }
            ],
        },
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert tr.status_code == 201
    tr_done = client.post(
        f"/api/v1/stock-transfers/{tr.json()['id']}/complete",
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert tr_done.status_code == 200
    assert tr_done.json()["status"] == "RECEIVED"


@pytest.mark.integration
def test_supplier_po_sod_and_sku_mapping(
    client: TestClient,
    seeded_inv: dict[str, str],
) -> None:
    """Verify IT_ADMIN manages suppliers/SKUs, MANAGER manages POs via SKU mapping."""
    b1 = seeded_inv["branch_1_id"]
    beef_id = seeded_inv["beef_id"]

    sup_primary = client.post(
        "/api/v1/suppliers",
        json={
            "name": "Primary Beef Co",
            "phone": "0901112233",
            "category": "MEAT",
            "contract_code": "CTR-PRIM",
            "is_primary": True,
        },
        headers={"Cookie": "access_token=it_admin"},
    )
    assert sup_primary.status_code == 201
    sup_id = sup_primary.json()["id"]
    assert sup_primary.json()["is_primary"] is True

    # IT_ADMIN binds external supplier SKU to internal ingredient_id
    sku_resp = client.post(
        f"/api/v1/suppliers/{sup_id}/skus",
        json={
            "ingredient_id": beef_id,
            "supplier_sku": "EXT-I1345",
            "supplier_item_name": "Boxed Beef I1345",
        },
        headers={"Cookie": "access_token=it_admin"},
    )
    assert sku_resp.status_code == 200
    assert sku_resp.json()["supplier_sku"] == "EXT-I1345"

    # MANAGER gets 403 on SKU map; IT_ADMIN gets 403 on PO create
    assert (
        client.post(
            f"/api/v1/suppliers/{sup_id}/skus",
            json={"ingredient_id": beef_id, "supplier_sku": "MGR-99"},
            headers={"Cookie": "access_token=manager_b1"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/purchase-orders",
            json={
                "branch_id": b1,
                "supplier_id": sup_id,
                "lines": [
                    {
                        "supplier_sku": "EXT-I1345",
                        "unit": "kg",
                        "ordered_qty": "5",
                        "unit_cost": "300000",
                    }
                ],
            },
            headers={"Cookie": "access_token=it_admin"},
        ).status_code
        == 403
    )

    # MANAGER creates PO using supplier_sku only -> resolves internal beef_id
    po = client.post(
        "/api/v1/purchase-orders",
        json={
            "branch_id": b1,
            "supplier_id": sup_id,
            "lines": [
                {
                    "supplier_sku": "EXT-I1345",
                    "unit": "kg",
                    "ordered_qty": "5.0",
                    "unit_cost": "300000.0000",
                }
            ],
        },
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert po.status_code == 201
    assert po.json()["lines"][0]["ingredient_id"] == beef_id


@pytest.mark.integration
def test_stocktake_pull_shrinkage_threshold_and_audited_reset(
    client: TestClient,
    db_session: Session,
    seeded_inv: dict[str, str],
) -> None:
    """Verify pull-receipts, pull-exports, VND shrinkage alert, and audited reset."""
    b1 = seeded_inv["branch_1_id"]
    beef_id = seeded_inv["beef_id"]

    # Raise beef unit_cost temporarily so variance triggers >= 50,000,000 VND threshold
    beef = db_session.get(Ingredient, beef_id)
    assert beef is not None
    beef.unit_cost = Decimal("30000000.0000")
    db_session.commit()

    # Seed same-day receipt + waste disposal in MAIN warehouse for pull-on-demand
    rec = client.post(
        "/api/v1/receipts",
        json={
            "branch_id": b1,
            "document_no": "REC-PULL-001",
            "supplier_ref": "PullTest",
            "lines": [
                {
                    "ingredient_id": beef_id,
                    "lot_no": "LOT-PULL-1",
                    "expiry_date": (date.today() + timedelta(days=10)).isoformat(),
                    "received_qty": "5000",
                    "unit": "g",
                }
            ],
        },
        headers={"Cookie": "access_token=manager_b1", "Idempotency-Key": "rec-pull-1"},
    )
    assert rec.status_code == 201

    waste = client.post(
        "/api/v1/waste-disposals",
        json={
            "branch_id": b1,
            "ingredient_id": beef_id,
            "quantity": "1.0",
            "reason_category": "SPOILED",
            "reason_detail": "Trim loss",
        },
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert waste.status_code == 201

    st = client.post(
        "/api/v1/stocktakes",
        json={"branch_id": b1},
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert st.status_code == 201
    st_id = st.json()["id"]
    beef_book = next(
        Decimal(str(s["book_quantity"]))
        for s in st.json()["snapshot_json"]
        if s["ingredient_id"] == beef_id
    )

    pulled_rec = client.post(
        f"/api/v1/stocktakes/{st_id}/pull-receipts",
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert pulled_rec.status_code == 200
    assert len(pulled_rec.json()["pulled_receipts_json"]) >= 1

    pulled_exp = client.post(
        f"/api/v1/stocktakes/{st_id}/pull-exports",
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert pulled_exp.status_code == 200
    assert len(pulled_exp.json()["pulled_exports_json"]) >= 1

    # Record -2kg variance -> 2 * 30M = 60M VND >= 50M threshold
    counted = client.post(
        f"/api/v1/stocktakes/{st_id}/counts",
        json={
            "counts": [
                {
                    "ingredient_id": beef_id,
                    "counted_quantity": str(beef_book - Decimal("2.0")),
                    "manual_loss_quantity": "0.0",
                }
            ]
        },
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert counted.status_code == 200
    assert Decimal(counted.json()["shrinkage_value"]) == Decimal("60000000.00")
    assert counted.json()["shrinkage_alert_triggered"] is True

    # Close stocktake before resetting shrinkage (required by reset_shrinkage)
    close = client.post(
        f"/api/v1/stocktakes/{st_id}/close",
        json={"summary": "End of day stocktake"},
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert close.status_code == 200
    assert close.json()["status"] == "CLOSED"

    reset = client.post(
        f"/api/v1/stocktakes/{st_id}/reset-shrinkage",
        json={"reason": "Approved monthly kitchen adjustment"},
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert reset.status_code == 200
    assert Decimal(reset.json()["shrinkage_value"]) == Decimal("0.00")
    assert reset.json()["shrinkage_alert_triggered"] is False

    audits = client.get(
        f"/api/v1/stocktakes/{st_id}/shrinkage-audits",
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert audits.status_code == 200
    assert len(audits.json()) == 1
    assert Decimal(audits.json()[0]["previous_shrinkage_value"]) == Decimal("60000000.00")
    assert audits.json()[0]["reason"] == "Approved monthly kitchen adjustment"


@pytest.mark.integration
def test_daily_stock_availability_refresh_and_hold_depletion(
    client: TestClient,
    db_session: Session,
    seeded_inv: dict[str, str],
) -> None:
    """Verify shift availability cache computes servings and flags DishStockDepleted on zero."""
    b1 = seeded_inv["branch_1_id"]

    refreshed = client.post(
        "/api/v1/availability/refresh",
        json={"branch_id": b1, "sync_menu": False},
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert refreshed.status_code == 200
    dish1 = next(row for row in refreshed.json() if row["menu_item_id"] == "dish-1")
    # dish-1 needs 200g beef (5kg in MAIN -> 25 servings) and 500ml broth (2L in MAIN -> 4 servings)
    assert dish1["max_servings"] == 4
    assert dish1["is_available"] is True
    assert dish1["is_low_stock"] is True  # broth physical 2L <= min_threshold 12L

    # Reserve all 4 servings via Checkout Hold -> MAIN available = 0 -> DishStockDepleted
    hold = client.post(
        "/api/v1/holds",
        json={
            "branch_id": b1,
            "order_id": "ord-avail-1",
            "quote_version": 1,
            "items": [{"menu_item_id": "dish-1", "quantity": 4}],
        },
        headers={"Idempotency-Key": "hold-avail-1"},
    )
    assert hold.status_code == 201
    hold_id = hold.json()["hold_id"]

    avail_after = client.get(
        "/api/v1/availability",
        params={"branch_id": b1},
        headers={"Cookie": "access_token=kds_b1"},
    )
    assert avail_after.status_code == 200
    dish1_after = next(row for row in avail_after.json() if row["menu_item_id"] == "dish-1")
    assert dish1_after["max_servings"] == 0
    assert dish1_after["main_max_servings"] == 0
    assert dish1_after["needs_replenishment"] is False
    assert dish1_after["is_available"] is False

    # Consume hold and verify reverse traceability traces Order -> StockHold -> HOLD_CONSUME
    consumed = client.post(f"/api/v1/holds/{hold_id}/consume")
    assert consumed.status_code == 200
    trace = client.get(
        "/api/v1/traceability/order/ord-avail-1",
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert trace.status_code == 200
    assert len(trace.json()["trace_chain"]) >= 1
    assert trace.json()["trace_chain"][0]["entity_type"] == "STOCK_HOLD"

    # Empty MAIN broth stock -> dish remains is_available=False and DishStockDepleted emitted
    main_wh = (
        db_session.query(Warehouse)
        .filter(Warehouse.branch_id == b1, Warehouse.warehouse_type == WarehouseType.MAIN)
        .first()
    )
    assert main_wh is not None
    main_broth = (
        db_session.query(Stock)
        .filter(
            Stock.warehouse_id == main_wh.id,
            Stock.ingredient_id == seeded_inv["broth_id"],
        )
        .first()
    )
    assert main_broth is not None
    main_broth.quantity_on_hand = Decimal("0.0000")
    db_session.commit()

    refreshed_empty = client.post(
        "/api/v1/availability/refresh",
        json={"branch_id": b1, "sync_menu": False},
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert refreshed_empty.status_code == 200
    dish1_empty = next(row for row in refreshed_empty.json() if row["menu_item_id"] == "dish-1")
    assert dish1_empty["max_servings"] == 0
    assert dish1_empty["main_max_servings"] == 0
    assert dish1_empty["needs_replenishment"] is False
    assert dish1_empty["is_available"] is False
    assert (
        db_session.query(EventOutbox).filter(EventOutbox.event_type == "DishStockDepleted").count()
        >= 1
    )


@pytest.mark.integration
def test_three_step_kds_replenishment_handshake(
    client: TestClient,
    db_session: Session,
    seeded_inv: dict[str, str],
) -> None:
    """Verify KDS DRAFT request -> Manager ship -> KDS receive restores ZONE availability."""
    b1 = seeded_inv["branch_1_id"]
    broth_id = seeded_inv["broth_id"]

    main_wh = (
        db_session.query(Warehouse)
        .filter(Warehouse.branch_id == b1, Warehouse.warehouse_type == WarehouseType.MAIN)
        .first()
    )
    zone_wh = (
        db_session.query(Warehouse)
        .filter(Warehouse.branch_id == b1, Warehouse.warehouse_type == WarehouseType.ZONE)
        .first()
    )
    assert main_wh is not None and zone_wh is not None

    main_broth = (
        db_session.query(Stock)
        .filter(Stock.warehouse_id == main_wh.id, Stock.ingredient_id == broth_id)
        .first()
    )
    zone_broth = (
        db_session.query(Stock)
        .filter(Stock.warehouse_id == zone_wh.id, Stock.ingredient_id == broth_id)
        .first()
    )
    assert main_broth is not None and zone_broth is not None

    # Deplete ZONE broth and record MAIN INBOUND supplier lineage
    zone_broth.quantity_on_hand = Decimal("0.0000")
    zone_broth.reserved_quantity = Decimal("0.0000")
    db_session.add(
        StockLedger(
            stock_id=main_broth.id,
            warehouse_id=main_wh.id,
            ingredient_id=broth_id,
            change_type=StockLedgerType.INBOUND,
            quantity_change=Decimal("2.0000"),
            balance_before=Decimal("0.0000"),
            balance_after=main_broth.quantity_on_hand,
            reference_type="PURCHASE_ORDER",
            reference_id="po-lineage-1",
            actor_id="mgr-b1",
            supplier_sku="SKU-BROTH-MAIN",
            supplier_item_name="Bone Broth Bag",
            is_deleted=False,
        )
    )
    db_session.commit()

    refreshed_before = client.post(
        "/api/v1/availability/refresh",
        json={"branch_id": b1, "sync_menu": False},
        headers={"Cookie": "access_token=kds_b1"},
    )
    assert refreshed_before.status_code == 200
    dish1_before = next(row for row in refreshed_before.json() if row["menu_item_id"] == "dish-1")
    assert dish1_before["max_servings"] == 4
    assert dish1_before["is_available"] is True
    assert dish1_before["needs_replenishment"] is False

    # 1. KDS discovers warehouses and submits DRAFT replenishment request
    wh_res = client.get(
        "/api/v1/warehouses",
        params={"branch_id": b1},
        headers={"Cookie": "access_token=kds_b1"},
    )
    assert wh_res.status_code == 200
    assert len(wh_res.json()) >= 2

    draft = client.post(
        "/api/v1/stock-transfers",
        json={
            "document_no": "TRF-KDS-3STEP-01",
            "source_warehouse_id": main_wh.id,
            "dest_warehouse_id": zone_wh.id,
            "lines": [
                {
                    "ingredient_id": broth_id,
                    "lot_no": "LOT-BROTH-2",
                    "expiry_date": (date.today() + timedelta(days=10)).isoformat(),
                    "requested_qty": "1.5000",
                    "unit": "l",
                }
            ],
            "notes": "KDS emergency broth request",
        },
        headers={"Cookie": "access_token=kds_b1"},
    )
    assert draft.status_code == 201
    transfer_id = draft.json()["id"]
    assert draft.json()["status"] == "DRAFT"

    # KDS cannot confirm picking from MAIN; Manager must ship
    assert (
        client.post(
            f"/api/v1/stock-transfers/{transfer_id}/ship",
            headers={"Cookie": "access_token=kds_b1"},
        ).status_code
        == 403
    )

    # 2. Manager confirms picking (DRAFT -> IN_TRANSIT)
    shipped = client.post(
        f"/api/v1/stock-transfers/{transfer_id}/ship",
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert shipped.status_code == 200
    assert shipped.json()["status"] == "IN_TRANSIT"
    assert Decimal(shipped.json()["lines"][0]["shipped_qty"]) == Decimal("1.5000")

    db_session.refresh(main_broth)
    assert main_broth.quantity_on_hand == Decimal("0.5000")

    out_ledger = (
        db_session.query(StockLedger)
        .filter(
            StockLedger.reference_id == transfer_id,
            StockLedger.change_type == StockLedgerType.TRANSFER_OUT,
        )
        .first()
    )
    assert out_ledger is not None
    assert out_ledger.supplier_sku == "SKU-BROTH-MAIN"
    assert out_ledger.supplier_item_name == "Bone Broth Bag"

    # 3. KDS confirms receipt (IN_TRANSIT -> RECEIVED) and restores dish availability
    received = client.post(
        f"/api/v1/stock-transfers/{transfer_id}/receive",
        headers={"Cookie": "access_token=kds_b1"},
    )
    assert received.status_code == 200
    assert received.json()["status"] == "RECEIVED"
    assert Decimal(received.json()["lines"][0]["received_qty"]) == Decimal("1.5000")

    db_session.refresh(zone_broth)
    assert zone_broth.quantity_on_hand == Decimal("1.5000")

    in_ledger = (
        db_session.query(StockLedger)
        .filter(
            StockLedger.reference_id == transfer_id,
            StockLedger.change_type == StockLedgerType.TRANSFER_IN,
        )
        .first()
    )
    assert in_ledger is not None
    assert in_ledger.supplier_sku == "SKU-BROTH-MAIN"
    assert in_ledger.supplier_item_name == "Bone Broth Bag"

    avail_restored = client.get(
        "/api/v1/availability",
        params={"branch_id": b1},
        headers={"Cookie": "access_token=kds_b1"},
    )
    assert avail_restored.status_code == 200
    dish1_restored = next(row for row in avail_restored.json() if row["menu_item_id"] == "dish-1")
    assert dish1_restored["max_servings"] == 1
    assert dish1_restored["is_available"] is True


@pytest.mark.integration
def test_ingredient_sku_auto_save_and_multi_supplier_skus(
    client: TestClient,
    seeded_inv: dict[str, str],
) -> None:
    """Verify internal ingredient SKU, PO supplier SKU auto-save/1-to-N map, and stocktake loss."""
    b1 = seeded_inv["branch_1_id"]
    hdr = {"Cookie": "access_token=manager_b1"}

    # 1. Auto-generated internal SKU and custom unique SKU check (409 on conflict)
    auto_ing = client.post(
        "/api/v1/ingredients",
        json={
            "branch_id": b1,
            "name": "Wagyu Slice",
            "category": "MEAT",
            "unit": "kg",
            "unit_cost": "450000",
        },
        headers=hdr,
    )
    assert auto_ing.status_code == 201
    assert str(auto_ing.json()["sku"]).startswith("NVL-")

    custom_ing = client.post(
        "/api/v1/ingredients",
        json={
            "branch_id": b1,
            "sku": "nvl-custom-01",
            "name": "Truffle Oil",
            "category": "SAUCE",
            "unit": "l",
            "unit_cost": "200000",
            "initial_quantity": "5",
            "primary_expiry_date": (date.today() + timedelta(days=10)).isoformat(),
        },
        headers=hdr,
    )
    assert custom_ing.status_code == 201
    custom_id = custom_ing.json()["id"]
    assert custom_ing.json()["sku"] == "NVL-CUSTOM-01"

    dup = client.post(
        "/api/v1/ingredients",
        json={
            "branch_id": b1,
            "sku": "NVL-CUSTOM-01",
            "name": "Duplicate SKU",
            "unit": "l",
        },
        headers=hdr,
    )
    assert dup.status_code == 409

    # Search by restaurant internal SKU
    search = client.get(
        "/api/v1/ingredients",
        params={"branch_id": b1, "keyword": "NVL-CUSTOM-01"},
        headers=hdr,
    )
    assert search.status_code == 200
    assert any(item["id"] == custom_id for item in search.json())

    # 2. Register 2 suppliers (SUPPLIER_MANAGE -> it_admin) and verify PO auto-save
    admin_hdr = {"Cookie": "access_token=it_admin"}
    sup1 = client.post(
        "/api/v1/suppliers",
        json={
            "name": "Supplier Alpha",
            "phone": "0901111111",
            "category": "SAUCE",
            "contract_code": "CTR-SKU-01",
        },
        headers=admin_hdr,
    )
    assert sup1.status_code == 201
    sup1_id = sup1.json()["id"]

    sup2 = client.post(
        "/api/v1/suppliers",
        json={
            "name": "Supplier Beta",
            "phone": "0902222222",
            "category": "SAUCE",
            "contract_code": "CTR-SKU-02",
        },
        headers=admin_hdr,
    )
    assert sup2.status_code == 201
    sup2_id = sup2.json()["id"]

    # First PO with explicit supplier_sku auto-saves (sup1_id, NCC1-TRUFFLE) -> custom_id
    po1 = client.post(
        "/api/v1/purchase-orders",
        json={
            "branch_id": b1,
            "supplier_id": sup1_id,
            "lines": [
                {
                    "ingredient_id": custom_id,
                    "supplier_sku": "NCC1-TRUFFLE",
                    "supplier_item_name": "Alpha Truffle 1L",
                    "unit": "l",
                    "ordered_qty": "2",
                    "unit_cost": "195000",
                }
            ],
        },
        headers=hdr,
    )
    assert po1.status_code == 201
    assert po1.json()["lines"][0]["supplier_sku"] == "NCC1-TRUFFLE"

    # Second PO from same supplier without supplier_sku auto-populates saved SKU
    po2 = client.post(
        "/api/v1/purchase-orders",
        json={
            "branch_id": b1,
            "supplier_id": sup1_id,
            "lines": [
                {
                    "ingredient_id": custom_id,
                    "unit": "l",
                    "ordered_qty": "1",
                    "unit_cost": "195000",
                }
            ],
        },
        headers=hdr,
    )
    assert po2.status_code == 201
    assert po2.json()["lines"][0]["supplier_sku"] == "NCC1-TRUFFLE"

    # Third PO from different supplier maps another supplier_sku to the SAME ingredient
    po3 = client.post(
        "/api/v1/purchase-orders",
        json={
            "branch_id": b1,
            "supplier_id": sup2_id,
            "lines": [
                {
                    "ingredient_id": custom_id,
                    "supplier_sku": "NCC2-TRF-99",
                    "unit": "l",
                    "ordered_qty": "3",
                    "unit_cost": "198000",
                }
            ],
        },
        headers=hdr,
    )
    assert po3.status_code == 201
    assert po3.json()["lines"][0]["supplier_sku"] == "NCC2-TRF-99"

    # GET /api/v1/suppliers/skus returns both supplier SKUs for the single ingredient
    all_skus = client.get("/api/v1/suppliers/skus", headers=hdr)
    assert all_skus.status_code == 200
    mapped_for_custom = [row for row in all_skus.json() if row["ingredient_id"] == custom_id]
    assert {row["supplier_sku"] for row in mapped_for_custom} == {
        "NCC1-TRUFFLE",
        "NCC2-TRF-99",
    }

    # 3. Stocktake records counts_json with internal SKU, supplier list, and per-row VND loss
    st = client.post("/api/v1/stocktakes", json={"branch_id": b1}, headers=hdr)
    assert st.status_code == 201
    st_id = st.json()["id"]
    book_qty = next(
        Decimal(str(s["book_quantity"]))
        for s in st.json()["snapshot_json"]
        if s["ingredient_id"] == custom_id
    )
    counted = client.post(
        f"/api/v1/stocktakes/{st_id}/counts",
        json={
            "counts": [
                {
                    "ingredient_id": custom_id,
                    "counted_quantity": str(book_qty - Decimal("1.5")),
                    "manual_loss_quantity": "0",
                }
            ]
        },
        headers=hdr,
    )
    assert counted.status_code == 200
    body = counted.json()
    assert Decimal(body["shrinkage_value"]) == Decimal("300000.00")
    line = body["counts_json"][0]
    assert line["ingredient_sku"] == "NVL-CUSTOM-01"
    assert Decimal(line["loss_value"]) == Decimal("300000.00")
    supplier_skus = {s["supplier_sku"] for s in line["suppliers"]}
    assert supplier_skus == {"NCC1-TRUFFLE", "NCC2-TRF-99"}


@pytest.mark.integration
def test_monthly_shrinkage_meter_waste_rollup_and_once_per_month_reset(
    client: TestClient,
    seeded_inv: dict[str, str],
) -> None:
    """Verify waste VND + stocktake shortage rollup, 1/month reset limit, and label updated_at."""
    b1 = seeded_inv["branch_1_id"]
    beef_id = seeded_inv["beef_id"]
    hdr = {"Cookie": "access_token=manager_b1"}

    # 1. Record 1.5 kg waste on US Beef (unit_cost=300,000) -> 450,000 VND
    waste = client.post(
        "/api/v1/waste-disposals",
        json={
            "branch_id": b1,
            "ingredient_id": beef_id,
            "quantity": "1.5",
            "reason_category": "SPOILED",
            "reason_detail": "Expired pack",
        },
        headers=hdr,
    )
    assert waste.status_code == 201
    assert Decimal(waste.json()["unit_cost"]) == Decimal("300000.0000")
    assert Decimal(waste.json()["loss_value"]) == Decimal("450000.00")

    # 2. Record stocktake shortage of 1.0 kg on US Beef -> 300,000 VND
    st = client.post("/api/v1/stocktakes", json={"branch_id": b1}, headers=hdr)
    assert st.status_code == 201
    st_id = st.json()["id"]
    beef_book = next(
        Decimal(str(s["book_quantity"]))
        for s in st.json()["snapshot_json"]
        if s["ingredient_id"] == beef_id
    )
    counted = client.post(
        f"/api/v1/stocktakes/{st_id}/counts",
        json={
            "counts": [
                {
                    "ingredient_id": beef_id,
                    "counted_quantity": str(beef_book - Decimal("1.0")),
                    "manual_loss_quantity": "0",
                }
            ]
        },
        headers=hdr,
    )
    assert counted.status_code == 200

    # 3. Monthly summary combines 450,000 (waste) + 300,000 (stocktake) = 750,000 VND
    summary = client.get(
        "/api/v1/stocktakes/shrinkage-summary",
        params={"branch_id": b1},
        headers=hdr,
    )
    assert summary.status_code == 200
    body = summary.json()
    assert Decimal(body["waste_loss_value"]) == Decimal("450000.00")
    assert Decimal(body["stocktake_loss_value"]) == Decimal("300000.00")
    assert Decimal(body["total_shrinkage_value"]) == Decimal("750000.00")
    assert body["can_reset_this_month"] is True

    # 4. Reset monthly shrinkage once -> succeeds, zeroes meter, logs audit
    reset1 = client.post(
        "/api/v1/stocktakes/reset-monthly-shrinkage",
        json={"branch_id": b1, "reason": "Chốt đối soát khấu hao cuối tháng"},
        headers=hdr,
    )
    assert reset1.status_code == 200
    r1 = reset1.json()
    assert Decimal(r1["total_shrinkage_value"]) == Decimal("0.00")
    assert r1["can_reset_this_month"] is False
    assert len(r1["audits"]) == 1
    assert Decimal(r1["audits"][0]["previous_shrinkage_value"]) == Decimal("750000.00")

    # 5. Second reset in the same month -> 409 CONFLICT
    reset2 = client.post(
        "/api/v1/stocktakes/reset-monthly-shrinkage",
        json={"branch_id": b1, "reason": "Thử reset lần 2 trong tháng"},
        headers=hdr,
    )
    assert reset2.status_code == 409
    assert reset2.json()["error"]["code"] == "SHRINKAGE_MONTHLY_RESET_LIMIT_REACHED"

    # 6. Shelf-life label response includes updated_at
    rule = client.put(
        "/api/v1/shelf-life/rules",
        json={
            "ingredient_id": beef_id,
            "item_type": "RAW_OPENED",
            "shelf_life_hours": 24,
            "storage_condition": "CHILLED 0-4C",
        },
        headers={"Cookie": "access_token=it_admin"},
    )
    assert rule.status_code == 200
    lbl = client.post(
        "/api/v1/shelf-life/labels",
        json={
            "branch_id": b1,
            "label_type": "RAW_OPENED",
            "rule_id": rule.json()["id"],
            "batch_qty_label": "1 khay",
            "deduct_stock_qty": "0.5",
        },
        headers={"Cookie": "access_token=kds_b1"},
    )
    assert lbl.status_code == 201
    assert lbl.json().get("updated_at") is not None


@pytest.mark.integration
def test_tc053_issue_zone_and_receipt_main_guard(
    client: TestClient,
    db_session: Session,
    seeded_inv: dict[str, str],
) -> None:
    """TC-053: stock-issues target ZONE (422 on MAIN); receipts target MAIN (403 KDS)."""
    b1 = seeded_inv["branch_1_id"]
    beef_id = seeded_inv["beef_id"]
    main_wh = (
        db_session.query(Warehouse)
        .filter(Warehouse.branch_id == b1, Warehouse.warehouse_type == WarehouseType.MAIN)
        .first()
    )
    assert main_wh is not None

    # 1. KDS creates stock issue -> warehouse_id must belong to a ZONE warehouse (never MAIN)
    issue_resp = client.post(
        "/api/v1/stock-issues",
        json={
            "branch_id": b1,
            "ingredient_id": beef_id,
            "quantity_issued": "0.5",
            "unit": "kg",
            "reference_type": "OPERATIONAL",
            "reference_id": "TC053-ISSUE-01",
        },
        headers={"Cookie": "access_token=kds_b1"},
    )
    assert issue_resp.status_code == 201
    issued_wh = (
        db_session.query(Warehouse)
        .filter(Warehouse.id == issue_resp.json()["warehouse_id"])
        .first()
    )
    assert issued_wh is not None
    assert issued_wh.warehouse_type == WarehouseType.MAIN
    assert issued_wh.id == main_wh.id

    # 2. Passing warehouse_id = main_wh.id to POST /api/v1/stock-issues is rejected with 422
    issue_main_attempt = client.post(
        "/api/v1/stock-issues",
        json={
            "branch_id": b1,
            "warehouse_id": main_wh.id,
            "ingredient_id": beef_id,
            "quantity_issued": "0.5",
            "unit": "kg",
            "reference_type": "OPERATIONAL",
            "reference_id": "TC053-ISSUE-MAIN",
        },
        headers={"Cookie": "access_token=kds_b1"},
    )
    assert issue_main_attempt.status_code == 422

    # 3. Manager creates receipt -> warehouse_id is always MAIN
    receipt_payload = {
        "branch_id": b1,
        "document_no": "GRN-TC053-01",
        "supplier_ref": "CTR-TC053",
        "lines": [
            {
                "ingredient_id": beef_id,
                "lot_no": "LOT-TC053-01",
                "expiry_date": (date.today() + timedelta(days=14)).isoformat(),
                "received_qty": "2.0",
                "unit": "kg",
            }
        ],
    }
    mgr_receipt = client.post(
        "/api/v1/receipts",
        json=receipt_payload,
        headers={"Cookie": "access_token=manager_b1"},
    )
    assert mgr_receipt.status_code == 201
    assert mgr_receipt.json()["warehouse_id"] == main_wh.id

    # 4. KDS calling POST /api/v1/receipts is blocked with 403
    kds_receipt = client.post(
        "/api/v1/receipts",
        json={**receipt_payload, "document_no": "GRN-TC053-KDS"},
        headers={"Cookie": "access_token=kds_b1"},
    )
    assert kds_receipt.status_code == 403
