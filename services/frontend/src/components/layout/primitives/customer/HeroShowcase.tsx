import { ChevronLeft, ChevronRight, Copy, Image, Ticket } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

/** Slide item format for hero banner carousel. */
export interface HeroSlideItem {
  /** Main slide headline. */
  readonly title: string;
  /** Subtitle narrative. */
  readonly subtitle: string;
  /** Accent pill badge text. */
  readonly badgeText: string;
  /** Full background photo URL. */
  readonly imageUrl: string;
}

/** Visual hero promotional showcase with background photo & image switcher. */
export function HeroShowcase({
  title,
  subtitle,
  badgeText,
  imageUrl,
  slides: customSlides,
  actions,
  onChangeBackground,
}: {
  /** Main hero headline. */
  readonly title: string;
  /** Subtitle narrative. */
  readonly subtitle: string;
  /** Accent pill badge text. */
  readonly badgeText: string;
  /** Full background photo URL. */
  readonly imageUrl: string;
  /** Optional full carousel slide list overriding default slides. */
  readonly slides?: readonly HeroSlideItem[];
  /** Call to action buttons. */
  readonly actions?: React.ReactNode;
  /** Handler to open image background switcher. */
  readonly onChangeBackground?: () => void;
}): React.JSX.Element {
  const [slideIdx, setSlideIdx] = useState<number>(0);
  const [isPaused, setIsPaused] = useState<boolean>(false);

  const slides: readonly HeroSlideItem[] = useMemo(() => {
    if (customSlides && customSlides.length > 0) {
      return customSlides;
    }
    return [{ title, subtitle, badgeText, imageUrl }];
  }, [customSlides, title, subtitle, badgeText, imageUrl]);

  useEffect(() => {
    if (isPaused || slides.length <= 1) {
      return;
    }
    const timer = setInterval(() => {
      setSlideIdx((prev) => (prev + 1) % slides.length);
    }, 4500);
    return () => clearInterval(timer);
  }, [isPaused, slides.length]);

  const currentSlide = slides.at(slideIdx) ?? slides[0]!;

  const outerCls =
    "relative overflow-hidden rounded-3xl border border-border/70 " +
    "bg-neutral-950 text-white shadow-lg min-h-[360px] " +
    "sm:min-h-[420px] flex flex-col justify-end p-6 sm:p-10 select-none";
  const overlayCls =
    "absolute inset-0 bg-gradient-to-t from-black/90 via-black/55 " +
    "to-black/25 z-10 pointer-events-none";
  const bgImgStyle = {
    backgroundImage: `url("${currentSlide.imageUrl}")`,
    backgroundPosition: "center",
    backgroundSize: "cover",
  };
  const badgeCls =
    "inline-flex items-center gap-1.5 rounded-full " +
    "bg-orange-500/25 border border-orange-500/40 text-orange-200 " +
    "px-3 py-1 text-xs font-bold uppercase tracking-wider backdrop-blur-md";
  const btnChangeCls =
    "flex items-center gap-1.5 rounded-full bg-black/60 " +
    "hover:bg-black/80 text-white/90 backdrop-blur-md px-3.5 py-1.5 " +
    "text-xs font-medium border border-white/20 transition-colors shadow-sm";

  const titleCls =
    "text-2xl sm:text-4xl md:text-5xl font-extrabold " +
    "tracking-tight text-white leading-tight";

  const arrowBtnCls =
    "size-9 sm:size-10 rounded-full bg-black/40 hover:bg-black/75 " +
    "text-white backdrop-blur-md flex items-center justify-center " +
    "transition-all border border-white/20 active:scale-95 cursor-pointer";

  return (
    <div
      className={outerCls}
      onMouseEnter={() => setIsPaused(true)}
      onMouseLeave={() => setIsPaused(false)}
    >
      <div
        className="absolute inset-0 transition-all duration-700"
        style={bgImgStyle}
      />
      <div className={overlayCls} />

      {/* Slide Navigation Arrows */}
      {slides.length > 1 ? (
        <>
          <div className="absolute top-1/2 left-3 z-20 -translate-y-1/2 sm:left-4">
            <button
              type="button"
              onClick={() =>
                setSlideIdx(
                  (prev) => (prev - 1 + slides.length) % slides.length,
                )
              }
              className={arrowBtnCls}
              aria-label="Slide trước"
            >
              <ChevronLeft className="size-5" />
            </button>
          </div>

          <div className="absolute top-1/2 right-3 z-20 -translate-y-1/2 sm:right-4">
            <button
              type="button"
              onClick={() => setSlideIdx((prev) => (prev + 1) % slides.length)}
              className={arrowBtnCls}
              aria-label="Slide tiếp theo"
            >
              <ChevronRight className="size-5" />
            </button>
          </div>
        </>
      ) : null}

      {onChangeBackground ? (
        <div className="absolute top-4 right-4 z-20">
          <button
            type="button"
            onClick={onChangeBackground}
            className={btnChangeCls}
          >
            <Image className="size-3.5" />
            <span>Đổi ảnh bìa lẩu</span>
          </button>
        </div>
      ) : null}

      <div className="relative z-20 flex max-w-2xl flex-col gap-3">
        <div className="inline-flex items-center gap-2">
          <span className={badgeCls}>{currentSlide.badgeText}</span>
        </div>
        <h1 className={titleCls}>{currentSlide.title}</h1>
        <p className="max-w-xl text-sm leading-relaxed text-white/80 sm:text-base">
          {currentSlide.subtitle}
        </p>
        {actions ? (
          <div className="flex flex-wrap items-center gap-3 pt-2">
            {actions}
          </div>
        ) : null}
      </div>

      {/* Slide Dots Indicator */}
      {slides.length > 1 ? (
        <div className="absolute right-6 bottom-5 z-20 flex items-center gap-2">
          {slides.map((_, idx) => (
            <button
              key={idx}
              type="button"
              onClick={() => setSlideIdx(idx)}
              aria-label={`Chuyển tới slide ${idx + 1}`}
              className={
                "h-2 cursor-pointer rounded-full transition-all " +
                (idx === slideIdx
                  ? "w-7 bg-white"
                  : "w-2 bg-white/40 hover:bg-white/70")
              }
            />
          ))}
        </div>
      ) : null}
    </div>
  );
}

/** Props for hero promotional action buttons inside HeroShowcase. */
export interface HeroActionButtonProps {
  /** Label content and optional icon. */
  readonly children: React.ReactNode;
  /** Click action callback. */
  readonly onClick?: () => void;
  /** Visual style variant. */
  readonly variant?: "primary" | "glass";
}

/** High contrast action button designed specifically for HeroShowcase banners. */
export function HeroActionButton({
  children,
  onClick,
  variant = "primary",
}: HeroActionButtonProps): React.JSX.Element {
  const base =
    "inline-flex items-center justify-center gap-2 rounded-full " +
    "px-5 py-2.5 text-sm sm:text-base font-semibold transition-all " +
    "shadow-md active:scale-98 cursor-pointer select-none";
  const cls =
    variant === "primary"
      ? `${base} bg-white text-neutral-950 hover:bg-neutral-100`
      : `${base} bg-black/55 text-white border border-white/30 ` +
        "hover:bg-black/75 backdrop-blur-md";
  return (
    <button type="button" onClick={onClick} className={cls}>
      {children}
    </button>
  );
}

/** Interactive promotional voucher card with 1-click copy code action. */
export function VoucherPromoCard({
  code,
  campaignName,
  discountText,
  minOrderText,
  onCopy,
}: {
  /** Voucher coupon code. */
  readonly code: string;
  /** Campaign title. */
  readonly campaignName: string;
  /** Formatted discount value (e.g. Giảm 20%). */
  readonly discountText: string;
  /** Minimum order note. */
  readonly minOrderText: string;
  /** Action handler to copy code with toast feedback. */
  readonly onCopy: () => void;
}): React.JSX.Element {
  const cardCls =
    "relative flex flex-col justify-between overflow-hidden " +
    "rounded-2xl border border-border/80 bg-gradient-to-br " +
    "from-card to-muted/30 p-5 sm:p-6 shadow-xs hover:shadow-md transition-shadow";
  const badgeCls =
    "inline-flex items-center gap-1.5 rounded-lg bg-orange-500/10 " +
    "text-orange-600 dark:text-orange-400 font-bold px-2.5 py-1 text-xs sm:text-sm";
  const copyBtnCls =
    "inline-flex items-center gap-1.5 rounded-xl border border-border/80 " +
    "bg-background hover:bg-muted px-3 py-1.5 text-xs sm:text-sm font-semibold " +
    "text-foreground transition-colors active:scale-95 shadow-xs";

  return (
    <div className={cardCls}>
      <div className="flex flex-col gap-2">
        <div className="flex items-center justify-between gap-2">
          <span className={badgeCls}>
            <Ticket className="size-3.5 sm:size-4" />
            {discountText}
          </span>
          <span className="text-muted-foreground text-xs font-medium sm:text-sm">
            {minOrderText}
          </span>
        </div>
        <strong className="text-foreground pt-1 text-base font-bold sm:text-lg">
          {campaignName}
        </strong>
      </div>

      <div className="mt-4 flex items-center justify-between gap-3 border-t pt-4">
        <code
          className={
            "bg-muted rounded-lg px-3 py-1.5 text-sm font-extrabold " +
            "text-foreground tracking-wider"
          }
        >
          {code}
        </code>
        <button type="button" onClick={onCopy} className={copyBtnCls}>
          <Copy className="size-3.5" />
          <span>Sao chép mã</span>
        </button>
      </div>
    </div>
  );
}

/** Spacious touch-friendly customization modal dialog content. */
