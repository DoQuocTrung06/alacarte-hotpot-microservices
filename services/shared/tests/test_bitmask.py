"""Unit tests for 16-bit RBAC bitmask constants and UserClaims validation."""

import pytest

from shared.security.bitmask import (
    INVENTORY_MAN,
    INVENTORY_PRICE_WRITE,
    MAX_RBAC_BITMASK,
    MENU_MANAGE,
    ORDER_CREATE,
    ORDER_PROCESS,
    PAYMENT_MAN,
    PERMISSION_CATALOG,
    PO_MANAGE,
    PROMO_MANAGE,
    RECIPE_MANAGE,
    REPORT_VIEW,
    ROLE_BITMASKS,
    SHELF_LIFE_CONFIG,
    SUPPLIER_MANAGE,
    USER_READ,
    USER_WRITE,
    get_role_bitmask,
    get_user_claims_from_token,
    has_all_permissions,
    has_any_permission,
    has_permission,
)

pytestmark = pytest.mark.unit


def test_16bit_permission_positions_match_spec() -> None:
    """Verify every permission bit matches INTEGRATION_SECURITY.md section 4.1."""
    assert USER_READ == 1
    assert USER_WRITE == 2
    assert MENU_MANAGE == 4
    assert ORDER_CREATE == 8
    assert ORDER_PROCESS == 16
    assert INVENTORY_MAN == 32
    assert PAYMENT_MAN == 64
    assert PROMO_MANAGE == 128
    assert INVENTORY_PRICE_WRITE == 256
    assert SHELF_LIFE_CONFIG == 512
    assert REPORT_VIEW == 1024
    assert SUPPLIER_MANAGE == 2048
    assert RECIPE_MANAGE == 4096
    assert PO_MANAGE == 8192
    assert MAX_RBAC_BITMASK == 65535
    assert len(PERMISSION_CATALOG) == 14


def test_preset_role_bitmasks_match_spec() -> None:
    """Verify canonical 6 role bitmasks match INTEGRATION_SECURITY.md section 4.2."""
    assert ROLE_BITMASKS == {
        "CUSTOMER": 1,
        "WAITER_CASHIER": 73,
        "KITCHEN_KDS": 17,
        "MARKETING": 129,
        "MANAGER": 13417,
        "IT_ADMIN": 6919,
    }
    assert get_role_bitmask("IT_ADMIN") == 6919
    assert get_role_bitmask("UNKNOWN") == 0


def test_permission_evaluators_and_claims() -> None:
    """Verify bitmask checks and UserClaims extraction with branch_id."""
    manager_mask = get_role_bitmask("MANAGER")
    assert has_permission(manager_mask, REPORT_VIEW)
    assert not has_permission(manager_mask, MENU_MANAGE)
    assert has_any_permission(manager_mask, [MENU_MANAGE, PO_MANAGE])
    assert not has_any_permission(manager_mask, [USER_WRITE, SHELF_LIFE_CONFIG])
    assert has_all_permissions(manager_mask, [USER_READ, INVENTORY_MAN, REPORT_VIEW])
    assert not has_all_permissions(manager_mask, [USER_READ, USER_WRITE])

    claims = get_user_claims_from_token(
        {
            "sub": "user-1",
            "email": "manager@hotpot.vn",
            "role_name": "MANAGER",
            "permissions_bitmask": manager_mask,
            "branch_id": "branch-1",
            "session_id": "sess-1",
            "exp": 1999999999,
        }
    )
    assert claims.sub == "user-1"
    assert claims.branch_id == "branch-1"
    assert claims.iat is None
