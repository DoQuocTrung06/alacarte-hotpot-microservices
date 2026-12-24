/** API client helpers for PostgreSQL-backed KDS temporary shift-prep cache. */

import type {
  KdsPrepItem,
  KdsShiftPrepSession,
} from "@/src/components/kitchen/useKdsShiftPrep";

import { apiClient } from "./client";

interface ApiKdsPrepItem {
  readonly ingredient_id: string;
  readonly sku: string;
  readonly name: string;
  readonly unit: string;
  readonly synced_stock_qty: number;
  readonly prepared_qty: number;
  readonly min_alert_qty: number;
  readonly related_dish_names: readonly string[];
}

interface ApiKdsShiftPrep {
  readonly id?: string;
  readonly branch_id: string;
  readonly shift_date: string;
  readonly prepared_at: string;
  readonly baseline_order_ids: readonly string[];
  readonly items: readonly ApiKdsPrepItem[];
}

const KDS_PREP_ENDPOINT = "/api/v1/availability/kds-shift-prep";

function toFrontendItem(item: ApiKdsPrepItem): KdsPrepItem {
  return {
    ingredientId: item.ingredient_id,
    sku: item.sku,
    name: item.name,
    unit: item.unit,
    syncedStockQty: Number(item.synced_stock_qty),
    preparedQty: Number(item.prepared_qty),
    minAlertQty: Number(item.min_alert_qty),
    relatedDishNames: item.related_dish_names ?? [],
  };
}

function toApiItem(item: KdsPrepItem): ApiKdsPrepItem {
  return {
    ingredient_id: item.ingredientId,
    sku: item.sku,
    name: item.name,
    unit: item.unit,
    synced_stock_qty: item.syncedStockQty,
    prepared_qty: item.preparedQty,
    min_alert_qty: item.minAlertQty,
    related_dish_names: item.relatedDishNames,
  };
}

/** Fetches the persisted KDS shift-prep cache for a branch and shift date. */
export async function fetchKdsShiftPrep(
  branchId: string,
  shiftDate: string,
): Promise<KdsShiftPrepSession | null> {
  if (!branchId) {
    return null;
  }
  const result = await apiClient.get<ApiKdsShiftPrep | null>(
    KDS_PREP_ENDPOINT,
    { params: { branch_id: branchId, shift_date: shiftDate } },
  );
  if (!result.ok || !result.data) {
    return null;
  }
  return {
    branchId: result.data.branch_id,
    shiftDate: result.data.shift_date,
    preparedAt: result.data.prepared_at,
    baselineOrderIds: result.data.baseline_order_ids ?? [],
    items: (result.data.items ?? []).map(toFrontendItem),
  };
}

/** Saves or replaces the branch's KDS shift-prep cache in PostgreSQL. */
export async function saveKdsShiftPrep(
  session: KdsShiftPrepSession,
): Promise<void> {
  if (!session.branchId) {
    return;
  }
  const payload: ApiKdsShiftPrep = {
    branch_id: session.branchId,
    shift_date: session.shiftDate,
    prepared_at: session.preparedAt,
    baseline_order_ids: session.baselineOrderIds,
    items: session.items.map(toApiItem),
  };
  await apiClient.put<ApiKdsShiftPrep>(KDS_PREP_ENDPOINT, payload);
}

/** Deletes the branch's KDS shift-prep cache for the given shift date. */
export async function deleteKdsShiftPrep(
  branchId: string,
  shiftDate: string,
): Promise<void> {
  if (!branchId) {
    return;
  }
  await apiClient.delete(KDS_PREP_ENDPOINT, {
    params: { branch_id: branchId, shift_date: shiftDate },
  });
}
