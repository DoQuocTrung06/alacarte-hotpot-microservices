import {
  ArrowRight,
  Flame,
  Pencil,
  TicketPercent,
  UtensilsCrossed,
} from "lucide-react";
import { useState } from "react";
import { Navigate, useNavigate, useSearchParams } from "react-router-dom";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { PortalConfigEditorView } from "@/src/components/home/PortalConfigEditorView";
import { CustomerLayout } from "@/src/components/layout/CustomerLayout";
import {
  GridLayout,
  HeroActionButton,
  HeroShowcase,
  InlineRow,
  MutedText,
  PageContainer,
  PageHeading,
  Stack,
  SurfaceBox,
  TableStatusBadge,
  VoucherPromoCard,
} from "@/src/components/layout/LayoutPrimitives";
import { toast } from "@/src/components/layout/PillToaster";
import { useRestaurant } from "@/src/context/RestaurantContext";
import { PERMISSIONS, type PortalConfig } from "@/src/types/restaurant";
import { formatVnd, hasBitPermission } from "@/src/utils/formatters";

const DEFAULT_HERO_BANNER_URL =
  "data:image/svg+xml;charset=utf-8," +
  encodeURIComponent(
    "<svg xmlns='http://www.w3.org/2000/svg' width='1400' height='520' viewBox='0 0 1400 520'>" +
      "<defs><linearGradient id='bg' x1='0' y1='0' x2='1' y2='1'>" +
      "<stop offset='0%' stop-color='#7f1d1d'/><stop offset='55%' stop-color='#b91c1c'/>" +
      "<stop offset='100%' stop-color='#ea580c'/></linearGradient></defs>" +
      "<rect width='1400' height='520' fill='url(#bg)'/>" +
      "<circle cx='1120' cy='260' r='175' fill='rgba(255,255,255,0.12)'/>" +
      "<circle cx='1120' cy='260' r='130' fill='rgba(255,255,255,0.18)'/>" +
      "<circle cx='1120' cy='260' r='88' fill='rgba(255,255,255,0.22)'/>" +
      "</svg>",
  );

const DEFAULT_PORTAL_CONFIG: PortalConfig = {
  slides: [
    {
      title: "Đại tiệc Nhúng Lẩu Thượng Hạng",
      subtitle:
        "Thưởng thức nước lẩu đậm vị, ba chỉ bò Mỹ, hải sản tươi sống và " +
        "rau nấm sạch mỗi ngày. Gọi món tại bàn tức thì qua mã QR.",
      badgeText: "Ưu đãi độc quyền hôm nay",
      imageUrl: DEFAULT_HERO_BANNER_URL,
    },
  ],
  announcementActive: false,
  announcementText: "",
};

/**
 * Customer-only hotpot culinary portal. Signed-in backoffice staff are
 * automatically redirected to their dedicated role workspace.
 */
function HomePage(): React.JSX.Element {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { state, currentUser, selectedTableId, refreshState } = useRestaurant();
  const [portalEditOpen, setPortalEditOpen] = useState<boolean>(false);

  const canPreviewCustomer =
    searchParams.get("preview") === "1" &&
    (hasBitPermission(currentUser.bitmask, PERMISSIONS.USER_WRITE) ||
      hasBitPermission(currentUser.bitmask, PERMISSIONS.PROMO_MANAGE) ||
      hasBitPermission(currentUser.bitmask, PERMISSIONS.MENU_MANAGE));
  const canEditPortal =
    canPreviewCustomer &&
    (hasBitPermission(currentUser.bitmask, PERMISSIONS.PROMO_MANAGE) ||
      hasBitPermission(currentUser.bitmask, PERMISSIONS.USER_WRITE));

  if (currentUser.role !== "CUSTOMER" && !canPreviewCustomer) {
    const staffHome =
      currentUser.role === "KITCHEN"
        ? "/kitchen"
        : currentUser.role === "MARKETING"
          ? "/ops/promotions"
          : "/ops/pos";
    return <Navigate to={staffHome} replace />;
  }

  const portalConfig =
    state.portalConfig && state.portalConfig.slides.length > 0
      ? state.portalConfig
      : DEFAULT_PORTAL_CONFIG;
  const firstSlide = portalConfig.slides[0] ?? DEFAULT_PORTAL_CONFIG.slides[0];

  const activeVouchers = state.vouchers.filter((v) => v.isActive);
  const featuredDishes = state.menuItems
    .filter((item) => item.isAvailable)
    .sort((a, b) => Number(Boolean(b.badge)) - Number(Boolean(a.badge)))
    .slice(0, 4);

  const seatedTable = state.tables.find(
    (t) =>
      t.id === selectedTableId &&
      t.status === "OCCUPIED" &&
      t.activeSessionId !== null,
  );
  const seatedSession = seatedTable?.activeSessionId
    ? state.sessions.find((s) => s.id === seatedTable.activeSessionId)
    : undefined;

  const isDinerSeated = Boolean(seatedTable && seatedSession);
  const sessionOrders = seatedSession
    ? state.orders.filter((o) => o.sessionId === seatedSession.id)
    : [];
  const sessionSubtotal = sessionOrders.reduce(
    (sum, o) => sum + o.finalTotal,
    0,
  );

  /** Copies promo code to clipboard with toast notification. */
  function handleCopyVoucher(voucherCode: string): void {
    navigator.clipboard?.writeText(voucherCode);
    toast.success(
      `Đã sao chép mã ${voucherCode}! Nhập mã này tại giỏ hàng để nhận ưu đãi.`,
    );
  }

  return (
    <CustomerLayout
      tableBadgeText={
        isDinerSeated && seatedTable
          ? `Bàn ${seatedTable.tableNumber}`
          : undefined
      }
    >
      <PageContainer>
        {portalEditOpen ? (
          <PortalConfigEditorView
            config={portalConfig}
            onBack={() => setPortalEditOpen(false)}
            onSaved={refreshState}
          />
        ) : (
          <Stack gap="lg">
            <PageHeading
              title="Nhà hàng Lẩu À la carte"
              description={
                "Lẩu nhúng tươi ngon mỗi ngày — chọn nước lẩu, thịt nhúng và " +
                "hải sản ngay tại bàn."
              }
              actions={
                canEditPortal ? (
                  <Button
                    variant="outline"
                    onClick={() => setPortalEditOpen(true)}
                  >
                    <Pencil />
                    Chỉnh sửa Banner &amp; Thông báo
                  </Button>
                ) : null
              }
            />

            {portalConfig.announcementActive &&
            portalConfig.announcementText.trim().length > 0 ? (
              <SurfaceBox>
                <InlineRow>
                  <Badge variant="secondary">Thông báo</Badge>
                  <span>{portalConfig.announcementText}</span>
                </InlineRow>
              </SurfaceBox>
            ) : null}

            <HeroShowcase
              title={firstSlide.title}
              subtitle={firstSlide.subtitle}
              badgeText={firstSlide.badgeText}
              imageUrl={firstSlide.imageUrl}
              slides={portalConfig.slides}
              actions={
                <HeroActionButton
                  variant="primary"
                  onClick={() =>
                    navigate(
                      seatedSession
                        ? `/menu?t=${seatedSession.qrToken}`
                        : "/menu",
                    )
                  }
                >
                  <UtensilsCrossed />
                  <span>
                    {isDinerSeated && seatedTable
                      ? `Tiếp tục gọi món · Bàn ${seatedTable.tableNumber}`
                      : "Khám phá thực đơn"}
                  </span>
                </HeroActionButton>
              }
            />

            {isDinerSeated && seatedTable ? (
              <SurfaceBox>
                <InlineRow justify="between">
                  <Stack gap="xs">
                    <InlineRow>
                      <strong>
                        Bàn của bạn: Bàn {seatedTable.tableNumber}
                      </strong>
                      <TableStatusBadge status="OCCUPIED" />
                    </InlineRow>
                    <MutedText>
                      {sessionOrders.length > 0
                        ? `Đang phục vụ tại bàn · ` +
                          `Tạm tính: ${formatVnd(sessionSubtotal)}`
                        : "Đang dùng bữa tại nhà hàng"}
                    </MutedText>
                  </Stack>
                  <InlineRow>
                    <Button
                      onClick={() => {
                        if (seatedSession) {
                          navigate(`/menu?t=${seatedSession.qrToken}`);
                        } else {
                          navigate("/menu");
                        }
                      }}
                    >
                      Tiếp tục gọi món tại bàn
                      <ArrowRight />
                    </Button>
                    <Button
                      variant="outline"
                      onClick={() => navigate("/orders")}
                    >
                      Xem đơn bàn
                    </Button>
                  </InlineRow>
                </InlineRow>
              </SurfaceBox>
            ) : null}

            {featuredDishes.length > 0 ? (
              <Card>
                <CardHeader>
                  <InlineRow justify="between">
                    <CardTitle>
                      <InlineRow>
                        <Flame />
                        <span>Món Signature &amp; Được yêu thích</span>
                      </InlineRow>
                    </CardTitle>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() =>
                        navigate(
                          seatedSession
                            ? `/menu?t=${seatedSession.qrToken}`
                            : "/menu",
                        )
                      }
                    >
                      Xem toàn bộ thực đơn
                      <ArrowRight />
                    </Button>
                  </InlineRow>
                </CardHeader>
                <CardContent>
                  <GridLayout cols={4}>
                    {featuredDishes.map((dish) => (
                      <SurfaceBox key={dish.id}>
                        <Stack gap="sm">
                          {dish.imageUrl ? (
                            <img
                              src={dish.imageUrl}
                              alt={dish.name}
                              className="aspect-[16/10] w-full rounded-lg object-cover"
                            />
                          ) : null}
                          <InlineRow justify="between">
                            <Badge variant="outline">{dish.category}</Badge>
                            {dish.badge ? (
                              <Badge variant="secondary">{dish.badge}</Badge>
                            ) : null}
                          </InlineRow>
                          <strong>{dish.name}</strong>
                          <InlineRow justify="between">
                            <strong>{formatVnd(dish.price)}</strong>
                            <Button
                              variant="ghost"
                              size="sm"
                              onClick={() =>
                                navigate(
                                  seatedSession
                                    ? `/menu?t=${seatedSession.qrToken}`
                                    : "/menu",
                                )
                              }
                            >
                              Xem món
                            </Button>
                          </InlineRow>
                        </Stack>
                      </SurfaceBox>
                    ))}
                  </GridLayout>
                </CardContent>
              </Card>
            ) : null}

            <Card>
              <CardHeader>
                <InlineRow justify="between">
                  <CardTitle>
                    <InlineRow>
                      <TicketPercent />
                      <span>Chương trình Ưu đãi &amp; Voucher Hot</span>
                    </InlineRow>
                  </CardTitle>
                  <Badge variant="outline">
                    {activeVouchers.length} ưu đãi khả dụng
                  </Badge>
                </InlineRow>
              </CardHeader>
              <CardContent>
                <GridLayout cols={3}>
                  {activeVouchers.map((v) => {
                    const discountLabel =
                      v.discountType === "PERCENT"
                        ? `GIẢM ${v.discountValue}%`
                        : `GIẢM ${formatVnd(v.discountValue)}`;
                    const minOrderNote =
                      v.minOrderAmount > 0
                        ? `Đơn từ ${formatVnd(v.minOrderAmount)}`
                        : "Không giới hạn tối thiểu";
                    return (
                      <VoucherPromoCard
                        key={v.code}
                        code={v.code}
                        campaignName={v.campaignName}
                        discountText={discountLabel}
                        minOrderText={minOrderNote}
                        onCopy={() => handleCopyVoucher(v.code)}
                      />
                    );
                  })}
                </GridLayout>
              </CardContent>
            </Card>
          </Stack>
        )}
      </PageContainer>
    </CustomerLayout>
  );
}

export default HomePage;
