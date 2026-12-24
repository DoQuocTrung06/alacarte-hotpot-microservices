"""SettlementQueryService implementing UC-044 settlement/tips and UC-032 queries/receipts."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.clients.inventory_client import InventoryClient
from app.clients.order_client import OrderClient
from app.clients.promotion_client import PromotionClient
from app.models.payment_attempt import PaymentAttempt
from app.models.payment_gateway_config import PaymentGatewayConfig
from app.models.payment_method import PaymentMethod
from app.models.payment_result import PaymentResult
from app.models.payment_status import PaymentStatus
from app.models.receipt import Receipt
from app.models.session_settlement import SessionSettlement
from app.models.tip_record import TipRecord
from app.schemas.payment.gateway_config_create_request import GatewayConfigCreateRequest
from app.schemas.payment.payment_attempt_response import PaymentAttemptResponse
from app.schemas.payment.receipt_response import ReceiptResponse
from app.schemas.payment.session_settlement_request import SessionSettlementRequest
from app.schemas.payment.session_settlement_response import SessionSettlementResponse
from app.schemas.payment.tip_pool_response import TipPoolResponse
from app.schemas.payment.tip_record_response import TipRecordResponse
from app.services.payment.payment_helper import PaymentHelper


class SettlementQueryService:
    """Handles consolidated session settlements, Tip Pool ledger, transactions, and receipts."""

    def __init__(
        self,
        db: Session,
        *,
        order_client: OrderClient | None = None,
        inventory_client: InventoryClient | None = None,
        promotion_client: PromotionClient | None = None,
    ) -> None:
        """Initialize SettlementQueryService."""
        self.db = db
        self.order_client = order_client or OrderClient()
        self.inventory_client = inventory_client or InventoryClient()
        self.promotion_client = promotion_client or PromotionClient()

    @staticmethod
    def _serialize_settlement(
        settlement: SessionSettlement,
        attempt: PaymentAttempt,
    ) -> SessionSettlementResponse:
        """Convert SessionSettlement and linked PaymentAttempt to response DTO."""
        return SessionSettlementResponse(
            id=settlement.id,
            session_id=settlement.session_id,
            branch_id=settlement.branch_id,
            order_ids=list(settlement.order_ids),
            food_total=settlement.food_total,
            tip_amount=settlement.tip_amount,
            payable_total=settlement.payable_total,
            close_session=settlement.close_session,
            status=settlement.status,
            attempt=PaymentHelper.serialize_attempt(attempt),
            created_at=settlement.created_at,
            completed_at=settlement.completed_at,
        )

    def _ensure_orders_unsettled(self, session_id: str, order_ids: list[str]) -> None:
        """Raise 409 if any order in order_ids is already part of a succeeded settlement."""
        existing_succeeded = (
            self.db.query(SessionSettlement)
            .filter(
                SessionSettlement.session_id == session_id,
                SessionSettlement.is_deleted.is_(False),
                SessionSettlement.status == PaymentStatus.SUCCEEDED,
            )
            .all()
        )
        settled_order_ids: set[str] = set()
        for settled in existing_succeeded:
            settled_order_ids.update(settled.order_ids or [])
        if any(oid in settled_order_ids for oid in order_ids):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "SESSION_ALREADY_SETTLED",
                    "message": "Phiên bàn này đã được thanh toán.",
                },
            )

    async def create_session_settlement(
        self,
        data: SessionSettlementRequest,
        *,
        idempotency_key: str | None = None,
        cookies: dict[str, str] | None = None,
        request_id: str | None = None,
    ) -> tuple[SessionSettlementResponse, bool]:
        """Consolidate all unpaid orders in a table session with optional tip (UC-044)."""
        idem_key = idempotency_key or f"settle-{uuid4().hex}"
        existing = (
            self.db.query(SessionSettlement)
            .filter(
                SessionSettlement.idempotency_key == idem_key,
                SessionSettlement.is_deleted.is_(False),
            )
            .first()
        )
        if existing is not None:
            linked_attempt = (
                self.db.query(PaymentAttempt)
                .filter(PaymentAttempt.settlement_id == existing.id)
                .first()
            )
            if linked_attempt is not None:
                return self._serialize_settlement(existing, linked_attempt), False
        orders = await self.order_client.list_session_orders(
            data.session_id,
            cookies=cookies,
            request_id=request_id,
        )
        payable_statuses = {
            "INVENTORY_RESERVED",
            "PAYMENT_PENDING",
            "CONFIRMED",
            "SERVED",
            "COMPLETED",
        }
        payable_orders = [
            o
            for o in orders
            if o.status in payable_statuses and not getattr(o, "payment_succeeded", False)
        ]
        if not payable_orders:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "NO_UNPAID_QUOTED_ORDERS",
                    "message": "Session has no quoted unpaid orders ready to settle",
                },
            )
        food_total = PaymentHelper.quantize(
            sum((o.total_amount for o in payable_orders), Decimal("0.00"))
        )
        tip = PaymentHelper.quantize(data.tip_amount)
        payable_total = PaymentHelper.quantize(food_total + tip)
        branch_id = payable_orders[0].branch_id
        order_ids = [o.id for o in payable_orders]

        self._ensure_orders_unsettled(data.session_id, order_ids)

        existing_active = (
            self.db.query(SessionSettlement)
            .filter(
                SessionSettlement.session_id == data.session_id,
                SessionSettlement.is_deleted.is_(False),
                SessionSettlement.status.in_(
                    [
                        PaymentStatus.PENDING,
                        PaymentStatus.PENDING_CASH,
                        PaymentStatus.PAYMENT_PENDING,
                        PaymentStatus.RECONCILING,
                    ]
                ),
            )
            .first()
        )
        if existing_active is not None:
            if existing_active.status == PaymentStatus.PENDING:
                linked_attempt = (
                    self.db.query(PaymentAttempt)
                    .filter(
                        PaymentAttempt.settlement_id == existing_active.id,
                        PaymentAttempt.is_deleted.is_(False),
                    )
                    .first()
                )
                if (
                    data.method != PaymentMethod.CASH
                    and linked_attempt is not None
                    and linked_attempt.method == data.method
                    and existing_active.payable_total == payable_total
                    and existing_active.tip_amount == tip
                    and list(existing_active.order_ids or []) == order_ids
                ):
                    return self._serialize_settlement(existing_active, linked_attempt), False
                existing_active.status = PaymentStatus.CANCELLED
                if linked_attempt is not None and linked_attempt.status in {
                    PaymentStatus.PENDING,
                    PaymentStatus.PENDING_CASH,
                    PaymentStatus.PAYMENT_PENDING,
                    PaymentStatus.RECONCILING,
                }:
                    linked_attempt.status = PaymentStatus.CANCELLED
                self.db.flush()
            else:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "SETTLEMENT_ALREADY_IN_PROGRESS",
                        "message": "Session already has an active settlement in progress",
                    },
                )
        for order in payable_orders:
            await PaymentHelper.protect_order_holds(
                order,
                self.inventory_client,
                self.promotion_client,
                request_id=request_id,
            )
            await self.order_client.lock_for_payment(
                order.id,
                quote_version=order.quote_version or None,
                request_id=request_id,
            )
        initial_status = (
            PaymentStatus.PENDING_CASH
            if data.method == PaymentMethod.CASH
            else PaymentStatus.PENDING
        )
        settlement = SessionSettlement(
            session_id=data.session_id,
            branch_id=branch_id,
            order_ids=order_ids,
            food_total=food_total,
            tip_amount=tip,
            payable_total=payable_total,
            close_session=data.close_session,
            idempotency_key=idem_key,
            status=initial_status,
            is_deleted=False,
        )
        self.db.add(settlement)
        self.db.flush()

        config = PaymentHelper.select_gateway_config(self.db, data.method, data.provider)
        attempt = PaymentAttempt(
            order_id=order_ids[0],
            settlement_id=settlement.id,
            branch_id=branch_id,
            session_id=data.session_id,
            user_id=payable_orders[0].user_id,
            quote_version=payable_orders[0].quote_version or 1,
            amount=payable_total,
            tip_amount=tip,
            currency=config.supported_currency,
            method=data.method,
            gateway_config_id=config.id,
            provider=config.provider,
            reference_code=PaymentHelper.generate_reference_code(),
            idempotency_key=f"{idem_key}:attempt",
            status=initial_status,
            is_deleted=False,
        )
        self.db.add(attempt)
        self.db.commit()
        self.db.refresh(settlement)
        self.db.refresh(attempt)
        return self._serialize_settlement(settlement, attempt), True

    def _attempt_matches_order(self, attempt: PaymentAttempt, order_id: str) -> bool:
        """Match direct order_id or consolidated session_settlement order_ids list."""
        if attempt.order_id == order_id:
            return True
        if attempt.settlement_id is None:
            return False
        settlement = (
            self.db.query(SessionSettlement)
            .filter(SessionSettlement.id == attempt.settlement_id)
            .first()
        )
        return settlement is not None and order_id in settlement.order_ids

    def list_transactions(
        self,
        *,
        order_id: str | None = None,
        branch_id: str | None = None,
        session_id: str | None = None,
        user_id: str | None = None,
        tx_status: PaymentStatus | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> list[PaymentAttemptResponse]:
        """Query payment attempts with flexible filters (UC-032 and S2S checks)."""
        query = self.db.query(PaymentAttempt).filter(PaymentAttempt.is_deleted.is_(False))
        if branch_id:
            query = query.filter(PaymentAttempt.branch_id == branch_id)
        if session_id:
            query = query.filter(PaymentAttempt.session_id == session_id)
        if user_id:
            query = query.filter(PaymentAttempt.user_id == user_id)
        if tx_status is not None:
            query = query.filter(PaymentAttempt.status == tx_status)
        rows = query.order_by(PaymentAttempt.created_at.desc()).all()

        filtered: list[PaymentAttempt] = []
        for row in rows:
            if order_id is not None and not self._attempt_matches_order(row, order_id):
                continue
            row_day = PaymentHelper.to_vn_date(row.created_at)
            if from_date is not None and row_day < from_date:
                continue
            if to_date is not None and row_day > to_date:
                continue
            filtered.append(row)
        return [PaymentHelper.serialize_attempt(a) for a in filtered]

    def get_receipt(self, attempt_id: str) -> ReceiptResponse:
        """Return issued receipt for a SUCCEEDED payment attempt (UC-032)."""
        attempt = (
            self.db.query(PaymentAttempt)
            .filter(PaymentAttempt.id == attempt_id, PaymentAttempt.is_deleted.is_(False))
            .first()
        )
        if attempt is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "ATTEMPT_NOT_FOUND", "message": "Payment attempt not found"},
            )
        if attempt.status != PaymentStatus.SUCCEEDED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "RECEIPT_NOT_READY",
                    "message": "Receipt is only issued for SUCCEEDED transactions",
                },
            )
        result = self.db.query(PaymentResult).filter(PaymentResult.attempt_id == attempt.id).first()
        receipt = (
            self.db.query(Receipt).filter(Receipt.result_id == result.id).first()
            if result is not None
            else None
        )
        if result is None or receipt is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "RECEIPT_NOT_FOUND", "message": "Receipt not found"},
            )
        return ReceiptResponse(
            id=receipt.id,
            receipt_no=receipt.receipt_no,
            result_id=result.id,
            attempt_id=attempt.id,
            order_id=attempt.order_id,
            settlement_id=attempt.settlement_id,
            amount=attempt.amount,
            tip_amount=attempt.tip_amount,
            currency=attempt.currency,
            method=attempt.method,
            provider=attempt.provider,
            paid_at=result.paid_at,
            issued_at=receipt.issued_at,
            template_version=receipt.template_version,
        )

    def list_tips(
        self,
        *,
        branch_id: str | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> TipPoolResponse:
        """Return separated Tip Pool ledger filtered by branch and VN date range (UC-044/041)."""
        query = self.db.query(TipRecord).filter(TipRecord.is_deleted.is_(False))
        if branch_id:
            query = query.filter(TipRecord.branch_id == branch_id)
        all_rows = query.order_by(TipRecord.recorded_at.desc()).all()
        matched: list[TipRecord] = []
        for rec in all_rows:
            day = PaymentHelper.to_vn_date(rec.recorded_at)
            if from_date is not None and day < from_date:
                continue
            if to_date is not None and day > to_date:
                continue
            matched.append(rec)
        total = PaymentHelper.quantize(sum((r.amount for r in matched), Decimal("0.00")))
        return TipPoolResponse(
            branch_id=branch_id,
            total_tips=total,
            count=len(matched),
            records=[TipRecordResponse.model_validate(r) for r in matched],
        )

    def list_gateways(self) -> list[PaymentGatewayConfig]:
        """List non-deleted gateway configurations ordered by priority."""
        return (
            self.db.query(PaymentGatewayConfig)
            .filter(PaymentGatewayConfig.is_deleted.is_(False))
            .order_by(PaymentGatewayConfig.priority.asc())
            .all()
        )

    def create_gateway(self, data: GatewayConfigCreateRequest) -> PaymentGatewayConfig:
        """Create a payment gateway configuration entry."""
        cfg = PaymentGatewayConfig(
            provider=data.provider.strip().lower(),
            payment_method=data.payment_method,
            auth_scheme=data.auth_scheme,
            supported_currency=data.supported_currency.upper(),
            webhook_secret_ref=data.webhook_secret_ref,
            priority=data.priority,
            active=data.active,
            is_deleted=False,
        )
        self.db.add(cfg)
        self.db.commit()
        self.db.refresh(cfg)
        return cfg
