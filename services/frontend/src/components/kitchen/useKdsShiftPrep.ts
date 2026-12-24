/**
 * KDS in-memory start-of-shift ingredient preparation and instant order-arrival
 * BOM deduction hook (no inventory DB mutations during shift).
 */

import { useEffect, useState } from "react";

import {
  deleteKdsShiftPrep,
  fetchKdsShiftPrep,
  saveKdsShiftPrep,
} from "@/src/services/api/kdsShiftPrepApi";

import type {
  Ingredient,
  MenuItem,
  OrderRecord,
  Warehouse,
  WarehouseStockItem,
} from "@/src/types/restaurant";
import { getTodayYmd } from "@/src/components/inventory/inventoryHelpers";

/** Single ingredient entry prepared for the active KDS shift. */
export interface KdsPrepItem {
  /** Ingredient UUID. */
  readonly ingredientId: string;
  /** Restaurant internal SKU code. */
  readonly sku: string;
  /** Ingredient display name. */
  readonly name: string;
  /** Measurement unit e.g. kg, l. */
  readonly unit: string;
  /** Synchronized reference stock from inventory warehouses at prep time. */
  readonly syncedStockQty: number;
  /** Confirmed quantity loaded into KDS temporary memory at shift start. */
  readonly preparedQty: number;
  /** Threshold below which KDS displays a low-stock warning. */
  readonly minAlertQty: number;
  /** Menu dish names that require this ingredient. */
  readonly relatedDishNames: readonly string[];
}

/** Persisted KDS temporary memory snapshot in sessionStorage for one shift. */
export interface KdsShiftPrepSession {
  /** Active branch UUID. */
  readonly branchId: string;
  /** Shift calendar date YYYY-MM-DD. */
  readonly shiftDate: string;
  /** ISO timestamp when staff confirmed loading shift prep into KDS memory. */
  readonly preparedAt: string;
  /** Order IDs already present before prep confirmation (not deducted again). */
  readonly baselineOrderIds: readonly string[];
  /** Prepared ingredient allocations for the current shift. */
  readonly items: readonly KdsPrepItem[];
}

/** Computed live status for one tracked ingredient in KDS temporary memory. */
export interface KdsLivePrepItem extends KdsPrepItem {
  /** Total BOM quantity deducted by incoming non-cancelled shift orders. */
  readonly consumedQty: number;
  /** Remaining temporary KDS quantity (never below 0). */
  readonly remainingQty: number;
  /** Live alert severity for KDS display. */
  readonly alertState: "OUT" | "LOW" | "OK";
}

/** Computed dish availability alert derived purely from KDS temporary memory. */
export interface KdsDishMemoryAlert {
  /** Menu item UUID. */
  readonly menuItemId: string;
  /** Dish display name. */
  readonly dishName: string;
  /** Maximum servings remaining based on KDS temporary memory. */
  readonly maxServings: number;
  /** Name of the limiting ingredient causing low/out-of-stock status. */
  readonly limitingIngredientName: string;
}

/** Aggregated live KDS temporary memory status for banners and detail grids. */
export interface KdsShiftMemoryStatus {
  /** Live ingredient rows with consumed and remaining quantities. */
  readonly items: readonly KdsLivePrepItem[];
  /** Ingredients depleted to 0 in KDS temporary memory. */
  readonly outOfStockIngredients: readonly KdsLivePrepItem[];
  /** Ingredients above 0 but at or below alert threshold. */
  readonly lowStockIngredients: readonly KdsLivePrepItem[];
  /** Dishes that can no longer be served based on KDS temporary memory. */
  readonly outOfStockDishes: readonly KdsDishMemoryAlert[];
  /** Dishes with <= 3 servings remaining in KDS temporary memory. */
  readonly lowStockDishes: readonly KdsDishMemoryAlert[];
  /** Number of incoming non-cancelled shift orders deducted so far. */
  readonly deductedOrderCount: number;
}

/** Builds storage key scoped by branch and shift date. */
function buildStorageKey(branchId: string): string {
  return `kds_shift_prep_v1:${branchId || "default"}:${getTodayYmd()}`;
}

/** Type guard checking plain object records from parsed JSON. */
function isRecord(val: unknown): val is Record<string, unknown> {
  return typeof val === "object" && val !== null && !Array.isArray(val);
}

/** Parses one KdsPrepItem safely from unknown JSON data. */
function parsePrepItem(raw: unknown): KdsPrepItem | null {
  if (!isRecord(raw)) {
    return null;
  }
  const map = new Map<string, unknown>(Object.entries(raw));
  const ingredientId = map.get("ingredientId");
  const name = map.get("name");
  const unit = map.get("unit");
  const syncedStockQty = map.get("syncedStockQty");
  const preparedQty = map.get("preparedQty");
  const minAlertQty = map.get("minAlertQty");
  if (
    typeof ingredientId !== "string" ||
    typeof name !== "string" ||
    typeof unit !== "string" ||
    typeof syncedStockQty !== "number" ||
    typeof preparedQty !== "number" ||
    typeof minAlertQty !== "number"
  ) {
    return null;
  }
  const skuVal = map.get("sku");
  const rawDishes = map.get("relatedDishNames");
  const relatedDishNames = Array.isArray(rawDishes)
    ? rawDishes.filter((d): d is string => typeof d === "string")
    : [];
  return {
    ingredientId,
    sku: typeof skuVal === "string" ? skuVal : "",
    name,
    unit,
    syncedStockQty,
    preparedQty,
    minAlertQty,
    relatedDishNames,
  };
}

/** Loads persisted KDS shift prep session from localStorage (shared on terminal). */
function loadShiftPrepSession(branchId: string): KdsShiftPrepSession | null {
  if (typeof window === "undefined" || !branchId) {
    return null;
  }
  try {
    const rawText = window.localStorage.getItem(buildStorageKey(branchId));
    if (!rawText) {
      return null;
    }
    const parsed: unknown = JSON.parse(rawText);
    if (!isRecord(parsed)) {
      return null;
    }
    const map = new Map<string, unknown>(Object.entries(parsed));
    const storedBranch = map.get("branchId");
    const shiftDate = map.get("shiftDate");
    const preparedAt = map.get("preparedAt");
    const rawBaseline = map.get("baselineOrderIds");
    const rawItems = map.get("items");
    if (
      typeof storedBranch !== "string" ||
      typeof shiftDate !== "string" ||
      typeof preparedAt !== "string" ||
      !Array.isArray(rawItems)
    ) {
      return null;
    }
    const items = rawItems
      .map(parsePrepItem)
      .filter((item): item is KdsPrepItem => item !== null);
    const baselineOrderIds = Array.isArray(rawBaseline)
      ? rawBaseline.filter((id): id is string => typeof id === "string")
      : [];
    return {
      branchId: storedBranch,
      shiftDate,
      preparedAt,
      baselineOrderIds,
      items,
    };
  } catch {
    return null;
  }
}

/**
 * Builds start-of-shift ingredient preparation drafts derived from menu BOMs
 * and synchronized with current warehouse stock levels (without mutating DB).
 */
export function buildShiftPrepDrafts(
  menuItems: readonly MenuItem[],
  ingredients: readonly Ingredient[],
  warehouseStocks: readonly WarehouseStockItem[],
  warehouses: readonly Warehouse[],
): readonly KdsPrepItem[] {
  const ingById = new Map(ingredients.map((i) => [i.id, i]));
  const mainWarehouses = warehouses.filter(
    (w) => w.warehouseType === "MAIN" || w.isDefault,
  );
  const targetWhIds = new Set(
    (mainWarehouses.length > 0 ? mainWarehouses : warehouses).map((w) => w.id),
  );
  const stockSumByIng = new Map<string, number>();
  for (const row of warehouseStocks) {
    if (targetWhIds.size > 0 && !targetWhIds.has(row.warehouseId)) {
      continue;
    }
    const prev = stockSumByIng.get(row.ingredientId) ?? 0;
    stockSumByIng.set(
      row.ingredientId,
      Number((prev + Math.max(0, row.availableQuantity)).toFixed(3)),
    );
  }

  const dishesByIng = new Map<string, Set<string>>();
  for (const dish of menuItems) {
    for (const bomLine of dish.bom) {
      const existing = dishesByIng.get(bomLine.ingredientId) ?? new Set();
      existing.add(dish.name);
      dishesByIng.set(bomLine.ingredientId, existing);
    }
  }

  const drafts: KdsPrepItem[] = [];
  for (const [ingredientId, dishSet] of dishesByIng.entries()) {
    const ing = ingById.get(ingredientId);
    const syncedQty = stockSumByIng.has(ingredientId)
      ? (stockSumByIng.get(ingredientId) ?? 0)
      : Math.max(0, ing?.physical ?? 0);
    drafts.push({
      ingredientId,
      sku: ing?.sku ?? "",
      name: ing?.name ?? ingredientId,
      unit: ing?.unit ?? "đv",
      syncedStockQty: syncedQty,
      preparedQty: syncedQty,
      minAlertQty: ing?.minThreshold ?? 0,
      relatedDishNames: Array.from(dishSet),
    });
  }
  return drafts.sort((a, b) => a.name.localeCompare(b.name, "vi"));
}

/**
 * Computes live KDS temporary memory balances by immediately deducting BOM
 * quantities for every non-cancelled order that arrived after shift prep load.
 */
export function computeKdsTempMemoryStatus(
  session: KdsShiftPrepSession | null,
  menuItems: readonly MenuItem[],
  branchOrders: readonly OrderRecord[],
): KdsShiftMemoryStatus {
  if (!session || session.items.length === 0) {
    return {
      items: [],
      outOfStockIngredients: [],
      lowStockIngredients: [],
      outOfStockDishes: [],
      lowStockDishes: [],
      deductedOrderCount: 0,
    };
  }

  const baselineSet = new Set(session.baselineOrderIds);
  const preparedAtMs = new Date(session.preparedAt).getTime();
  const menuById = new Map(menuItems.map((m) => [m.id, m]));
  const consumedByIng = new Map<string, number>();
  let deductedOrderCount = 0;

  for (const ord of branchOrders) {
    if (ord.status === "CANCELLED") {
      continue;
    }
    if (baselineSet.has(ord.id)) {
      continue;
    }
    const orderMs = new Date(ord.createdAt).getTime();
    if (Number.isFinite(orderMs) && orderMs < preparedAtMs) {
      continue;
    }
    deductedOrderCount += 1;
    for (const line of ord.lines) {
      const dish = menuById.get(line.menuItemId);
      if (!dish) {
        continue;
      }
      const factor = line.quantityFactor > 0 ? line.quantityFactor : 1;
      for (const bom of dish.bom) {
        const delta = bom.baseQuantity * factor * line.quantity;
        const prev = consumedByIng.get(bom.ingredientId) ?? 0;
        consumedByIng.set(bom.ingredientId, Number((prev + delta).toFixed(4)));
      }
    }
  }

  const liveItems: KdsLivePrepItem[] = session.items.map((item) => {
    const consumedQty = consumedByIng.get(item.ingredientId) ?? 0;
    const remainingQty = Math.max(
      0,
      Number((item.preparedQty - consumedQty).toFixed(3)),
    );
    const alertState: "OUT" | "LOW" | "OK" =
      remainingQty <= 0
        ? "OUT"
        : remainingQty <= item.minAlertQty
          ? "LOW"
          : "OK";
    return { ...item, consumedQty, remainingQty, alertState };
  });

  const liveByIng = new Map(liveItems.map((i) => [i.ingredientId, i]));
  const outOfStockDishes: KdsDishMemoryAlert[] = [];
  const lowStockDishes: KdsDishMemoryAlert[] = [];

  for (const dish of menuItems) {
    if (dish.bom.length === 0) {
      continue;
    }
    let minServings = Number.POSITIVE_INFINITY;
    let limitingName = "";
    let trackedAny = false;
    for (const bom of dish.bom) {
      const live = liveByIng.get(bom.ingredientId);
      if (!live || bom.baseQuantity <= 0) {
        continue;
      }
      trackedAny = true;
      const servings = Math.floor(live.remainingQty / bom.baseQuantity);
      if (servings < minServings) {
        minServings = servings;
        limitingName = live.name;
      }
    }
    if (!trackedAny || !Number.isFinite(minServings)) {
      continue;
    }
    if (minServings <= 0) {
      outOfStockDishes.push({
        menuItemId: dish.id,
        dishName: dish.name,
        maxServings: 0,
        limitingIngredientName: limitingName,
      });
    } else if (minServings <= 3) {
      lowStockDishes.push({
        menuItemId: dish.id,
        dishName: dish.name,
        maxServings: minServings,
        limitingIngredientName: limitingName,
      });
    }
  }

  return {
    items: liveItems,
    outOfStockIngredients: liveItems.filter((i) => i.alertState === "OUT"),
    lowStockIngredients: liveItems.filter((i) => i.alertState === "LOW"),
    outOfStockDishes,
    lowStockDishes,
    deductedOrderCount,
  };
}

/** React hook managing KDS temporary shift-prep memory in sessionStorage. */
export function useKdsShiftPrep(
  branchId: string,
  menuItems: readonly MenuItem[],
  ingredients: readonly Ingredient[],
  warehouseStocks: readonly WarehouseStockItem[],
  warehouses: readonly Warehouse[],
  branchOrders: readonly OrderRecord[],
) {
  const [sessionState, setSessionState] = useState<{
    readonly branchId: string;
    readonly data: KdsShiftPrepSession | null;
  }>(() => ({
    branchId,
    data: loadShiftPrepSession(branchId),
  }));

  const session =
    sessionState.branchId === branchId
      ? sessionState.data
      : loadShiftPrepSession(branchId);

  useEffect(() => {
    if (!branchId || typeof window === "undefined") {
      return;
    }
    let cancelled = false;
    void fetchKdsShiftPrep(branchId, getTodayYmd()).then((remote) => {
      if (cancelled || !remote) {
        return;
      }
      try {
        window.localStorage.setItem(
          buildStorageKey(branchId),
          JSON.stringify(remote),
        );
      } catch {
        // Ignore storage write errors
      }
      setSessionState({ branchId, data: remote });
    });
    return () => {
      cancelled = true;
    };
  }, [branchId]);

  const status = computeKdsTempMemoryStatus(session, menuItems, branchOrders);

  /** Builds fresh BOM-based prep drafts synced with latest warehouse stock. */
  function buildInitialDrafts(): readonly KdsPrepItem[] {
    return buildShiftPrepDrafts(
      menuItems,
      ingredients,
      warehouseStocks,
      warehouses,
    );
  }

  /** Loads confirmed start-of-shift quantities into KDS temporary memory. */
  function confirmPrep(items: readonly KdsPrepItem[]): void {
    const nextSession: KdsShiftPrepSession = {
      branchId,
      shiftDate: getTodayYmd(),
      preparedAt: new Date().toISOString(),
      baselineOrderIds: branchOrders.map((o) => o.id),
      items,
    };
    if (typeof window !== "undefined" && branchId) {
      window.localStorage.setItem(
        buildStorageKey(branchId),
        JSON.stringify(nextSession),
      );
    }
    setSessionState({ branchId, data: nextSession });
    void saveKdsShiftPrep(nextSession);
  }

  /** Clears KDS temporary memory for the current shift. */
  function clearPrep(): void {
    if (typeof window !== "undefined" && branchId) {
      window.localStorage.removeItem(buildStorageKey(branchId));
    }
    setSessionState({ branchId, data: null });
    void deleteKdsShiftPrep(branchId, getTodayYmd());
  }

  return {
    session,
    status,
    buildInitialDrafts,
    confirmPrep,
    clearPrep,
  };
}
