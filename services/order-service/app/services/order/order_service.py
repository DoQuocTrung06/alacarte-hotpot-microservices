"""OrderService implementing UC-015 cancel, UC-016 tracking, and UC-017 KDS workflow."""

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.clients.inventory_client import InventoryClient
from app.clients.payment_client import PaymentClient
from app.clients.promotion_client import PromotionClient
from app.clients.restaurant_client import RestaurantClient
from app.models.event_outbox import EventOutbox
from app.models.order import Order
from app.models.order_item import OrderItem
from app.models.order_status import OrderStatus
from app.models.quote import Quote
from app.models.quote_status import QuoteStatus
from app.schemas.order.order_response import OrderResponse
from app.services.order.hold_orchestrator import HoldOrchestrator
from app.services.order.order_serializer import OrderSerializer


class OrderService:
    """Manages order tracking, payment lock, unpaid cancel with hold release, and KDS."""

    def __init__(
        self,
        db: Session,
        *,
        restaurant_client: RestaurantClient | None = None,
        inventory_client: InventoryClient | None = None,
        payment_client: PaymentClient | None = None,
        promotion_client: PromotionClient | None = None,
    ) -> None:
        """Initialize OrderService with DB and peer REST clients."""
        self.db = db
        self.payment_client = payment_client or PaymentClient()
        self.orchestrator = HoldOrchestrator(
            db,
            restaurant_client=restaurant_client or RestaurantClient(),
            inventory_client=inventory_client or InventoryClient(),
            promotion_client=promotion_client or PromotionClient(),
        )

    def get_by_id(self, order_id: str) -> Order | None:
        """Return a non-deleted order by UUID."""
        return (
            self.db.query(Order).filter(Order.id == order_id, Order.is_deleted.is_(False)).first()
        )

    def get_detail(self, order_id: str) -> OrderResponse:
        """Return full serialized order detail or raise 404 (UC-016)."""
        order = self.get_by_id(order_id)
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "ORDER_NOT_FOUND", "message": "Order not found"},
            )
        return OrderSerializer.serialize(self.db, order)

    def list_orders(
        self,
        *,
        user_id: str | None = None,
        session_id: str | None = None,
        branch_id: str | None = None,
        order_status: OrderStatus | None = None,
    ) -> list[OrderResponse]:
        """List non-deleted orders filtered by user, session, branch, or status (UC-016)."""
        query = self.db.query(Order).filter(Order.is_deleted.is_(False))
        if user_id:
            query = query.filter(Order.user_id == user_id)
        if session_id:
            query = query.filter(Order.session_id == session_id)
        if branch_id:
            query = query.filter(Order.branch_id == branch_id)
        if order_status is not None:
            query = query.filter(Order.status == order_status)
        orders = query.order_by(Order.created_at.desc()).all()
        return [OrderSerializer.serialize(self.db, o) for o in orders]

    def lock_for_payment(
        self,
        order_id: str,
        *,
        quote_version: int | None = None,
    ) -> OrderResponse:
        """Transition INVENTORY_RESERVED -> PAYMENT_PENDING when payment attempt starts."""
        order = self.get_by_id(order_id)
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "ORDER_NOT_FOUND", "message": "Order not found"},
            )
        if quote_version is not None and order.quote_version != quote_version:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "QUOTE_VERSION_MISMATCH", "message": "Order quote version stale"},
            )
        if order.status == OrderStatus.PAYMENT_PENDING:
            return OrderSerializer.serialize(self.db, order)
        kds_payable = {
            OrderStatus.CONFIRMED,
            OrderStatus.SERVED,
            OrderStatus.COMPLETED,
        }
        if order.status in kds_payable and not order.payment_succeeded:
            active_quote = (
                self.db.query(Quote)
                .filter(Quote.order_id == order.id, Quote.status == QuoteStatus.DRAFT)
                .order_by(Quote.version.desc())
                .first()
            )
            if active_quote is not None:
                active_quote.status = QuoteStatus.LOCKED
                self.db.commit()
                self.db.refresh(order)
            return OrderSerializer.serialize(self.db, order)
        if order.status != OrderStatus.INVENTORY_RESERVED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "ORDER_NOT_PAYABLE",
                    "message": f"Order in status {order.status} cannot enter PAYMENT_PENDING",
                },
            )
        order.status = OrderStatus.PAYMENT_PENDING
        active_quote = (
            self.db.query(Quote)
            .filter(Quote.order_id == order.id, Quote.status == QuoteStatus.DRAFT)
            .order_by(Quote.version.desc())
            .first()
        )
        if active_quote is not None:
            active_quote.status = QuoteStatus.LOCKED
        self.db.commit()
        self.db.refresh(order)
        return OrderSerializer.serialize(self.db, order)

    async def cancel_order(
        self,
        order_id: str,
        *,
        reason: str | None = None,
        cookies: dict[str, str] | None = None,
        request_id: str | None = None,
    ) -> OrderResponse:
        """Cancel an unpaid order after Payment verification and release holds (UC-015)."""
        order = self.get_by_id(order_id)
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "ORDER_NOT_FOUND", "message": "Order not found"},
            )
        if order.status == OrderStatus.CANCELLED:
            return OrderSerializer.serialize(self.db, order)
        if order.status in {OrderStatus.CONFIRMED, OrderStatus.SERVED, OrderStatus.COMPLETED}:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "ORDER_ALREADY_CONFIRMED",
                    "message": "Confirmed or completed orders cannot be cancelled",
                },
            )
        if await self.payment_client.has_blocking_payment(
            order.id,
            cookies=cookies,
            request_id=request_id,
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "PAYMENT_BLOCKING_CANCEL",
                    "message": "Cannot cancel order with succeeded or pending/reconciling payment",
                },
            )

        quotes = (
            self.db.query(Quote)
            .filter(
                Quote.order_id == order.id,
                Quote.status.in_([QuoteStatus.DRAFT, QuoteStatus.LOCKED]),
            )
            .all()
        )
        for quote in quotes:
            quote.status = QuoteStatus.INVALIDATED

        compensation_pending = await self.orchestrator.release_quotes_holds(
            quotes,
            order_id=order.id,
            reason="order_cancelled",
            request_id=request_id,
        )
        order.status = OrderStatus.CANCELLED
        self.db.add(
            EventOutbox(
                aggregate_type="Order",
                aggregate_id=order.id,
                event_type="OrderCancelled",
                producer="order-service",
                payload={"order_id": order.id, "reason": reason or "user_cancelled"},
            )
        )
        self.db.commit()
        self.db.refresh(order)
        return OrderSerializer.serialize(
            self.db,
            order,
            compensation_pending=compensation_pending,
        )

    def list_kitchen_orders(
        self,
        branch_id: str,
        *,
        station: str | None = None,
    ) -> list[OrderResponse]:
        """Return CONFIRMED and SERVED kitchen queue orders filtered by branch & station."""
        orders = (
            self.db.query(Order)
            .filter(
                Order.branch_id == branch_id,
                Order.status.in_([OrderStatus.CONFIRMED, OrderStatus.SERVED]),
                Order.is_deleted.is_(False),
            )
            .order_by(Order.created_at.asc())
            .all()
        )
        results: list[OrderResponse] = []
        for order in orders:
            dto = OrderSerializer.serialize(self.db, order, station_filter=station)
            if station is None or dto.items:
                results.append(dto)
        return results

    def mark_line_ready(
        self,
        order_id: str,
        line_index: int,
        *,
        is_ready: bool = True,
    ) -> OrderResponse:
        """Toggle KDS line ready state on a CONFIRMED order (UC-017)."""
        order = self.get_by_id(order_id)
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "ORDER_NOT_FOUND", "message": "Order not found"},
            )
        if order.status not in (
            OrderStatus.PENDING,
            OrderStatus.INVENTORY_RESERVED,
            OrderStatus.PAYMENT_PENDING,
            OrderStatus.CONFIRMED,
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "ORDER_NOT_CONFIRMED",
                    "message": "Order cannot update kitchen line progress in current status",
                },
            )
        items = (
            self.db.query(OrderItem)
            .filter(OrderItem.order_id == order.id, OrderItem.is_deleted.is_(False))
            .order_by(OrderItem.created_at.asc(), OrderItem.id.asc())
            .all()
        )
        if line_index < 0 or line_index >= len(items):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "LINE_INDEX_NOT_FOUND", "message": "Order line index out of range"},
            )
        target = items[line_index]
        target.is_ready = is_ready
        target.status = "READY" if is_ready else "PENDING"
        self.db.commit()
        self.db.refresh(order)
        return OrderSerializer.serialize(self.db, order)

    def deliver_lines(
        self,
        order_id: str,
        *,
        line_index: int | None = None,
    ) -> OrderResponse:
        """Mark one ready line (or all ready lines) DELIVERED; COMPLETED only when all delivered."""
        order = self.get_by_id(order_id)
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "ORDER_NOT_FOUND", "message": "Order not found"},
            )
        if order.status == OrderStatus.CANCELLED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "INVALID_ORDER_TRANSITION",
                    "message": f"Order in status {order.status} cannot deliver lines",
                },
            )
        items = (
            self.db.query(OrderItem)
            .filter(OrderItem.order_id == order.id, OrderItem.is_deleted.is_(False))
            .order_by(OrderItem.created_at.asc(), OrderItem.id.asc())
            .all()
        )
        if line_index is not None:
            if line_index < 0 or line_index >= len(items):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "code": "LINE_INDEX_NOT_FOUND",
                        "message": "Order line index out of range",
                    },
                )
            target = items[line_index]
            target.is_ready = True
            target.status = "DELIVERED"
        else:
            ready_targets = [it for it in items if it.is_ready and it.status != "DELIVERED"]
            targets = (
                ready_targets if ready_targets else [it for it in items if it.status != "DELIVERED"]
            )
            for item in targets:
                item.is_ready = True
                item.status = "DELIVERED"

        if items and all(it.status == "DELIVERED" for it in items):
            order.status = OrderStatus.COMPLETED
        self.db.commit()
        self.db.refresh(order)
        return OrderSerializer.serialize(self.db, order)

    def serve_order(self, order_id: str) -> OrderResponse:
        """Transition CONFIRMED -> SERVED, mark lines ready, and emit OrderReady (UC-017)."""
        order = self.get_by_id(order_id)
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "ORDER_NOT_FOUND", "message": "Order not found"},
            )
        if order.status not in (
            OrderStatus.PENDING,
            OrderStatus.INVENTORY_RESERVED,
            OrderStatus.PAYMENT_PENDING,
            OrderStatus.CONFIRMED,
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "INVALID_ORDER_TRANSITION",
                    "message": f"Order in status {order.status} cannot transition to SERVED",
                },
            )
        items = (
            self.db.query(OrderItem)
            .filter(OrderItem.order_id == order.id, OrderItem.is_deleted.is_(False))
            .all()
        )
        for item in items:
            item.is_ready = True
            item.status = "READY"
        order.status = OrderStatus.SERVED
        self.db.add(
            EventOutbox(
                aggregate_type="Order",
                aggregate_id=order.id,
                event_type="OrderReady",
                producer="order-service",
                payload={
                    "order_id": order.id,
                    "branch_id": order.branch_id,
                    "table_id": order.table_id,
                },
            )
        )
        self.db.commit()
        self.db.refresh(order)
        return OrderSerializer.serialize(self.db, order)

    def complete_order(self, order_id: str) -> OrderResponse:
        """Transition SERVED -> COMPLETED when waiter delivers dishes to table (UC-017)."""
        order = self.get_by_id(order_id)
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "ORDER_NOT_FOUND", "message": "Order not found"},
            )
        if order.status not in (
            OrderStatus.PENDING,
            OrderStatus.SERVED,
            OrderStatus.PAYMENT_PENDING,
            OrderStatus.INVENTORY_RESERVED,
            OrderStatus.CONFIRMED,
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "INVALID_ORDER_TRANSITION",
                    "message": f"Order in status {order.status} cannot transition to COMPLETED",
                },
            )
        order.status = OrderStatus.COMPLETED
        self.db.commit()
        self.db.refresh(order)
        return OrderSerializer.serialize(self.db, order)
