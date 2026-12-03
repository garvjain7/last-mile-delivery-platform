"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { validateBatchResults } = require("../batch_preview_adapter");

function batch(batchNumber, orderIds, ordersConsidered, overrides = {}) {
  const prepared = {
    orders_considered: ordersConsidered,
    jobs: orderIds.map((orderId) => ({ order_id: orderId })),
    orders_rejected: [],
  };
  return {
    batch: batchNumber,
    offset: (batchNumber - 1) * 2,
    orderCount: 2,
    assignmentStatus: "assigned",
    optimizationStatus: "completed",
    reason: null,
    result: { selected_vehicle_id: `vehicle-${batchNumber}` },
    prepared,
    ...overrides,
  };
}

const plan = [
  { batch: 1, offset: 0, maxOrders: 2 },
  { batch: 2, offset: 2, maxOrders: 2 },
];

test("keeps a valid batch available when another batch is incomplete", () => {
  const results = validateBatchResults([
    batch(1, ["order-1", "order-2"], 2),
    batch(2, ["order-3"], 1),
  ], plan);

  assert.deepEqual(results.map((item) => item.integrityStatus), [
    "complete",
    "incomplete",
  ]);
  assert.match(results[1].integrityMessage, /1 of 2 requested orders considered/);
  assert.equal(results[0].result.selected_vehicle_id, "vehicle-1");
});

test("returns all batches with incomplete status when none has complete details", () => {
  const results = validateBatchResults([
    batch(1, ["order-1"], 1),
    batch(2, [], 0, { prepared: null }),
  ], plan);

  assert.equal(results.length, 2);
  assert.ok(results.every((item) => item.integrityStatus === "incomplete"));
  assert.match(results[1].integrityMessage, /preparation details are missing/);
});

test("preserves backend unassignable status and reason", () => {
  const unassignable = batch(1, ["order-1", "order-2"], 2, {
    assignmentStatus: "unassignable",
    optimizationStatus: "skipped",
    reason: "No eligible vehicle can carry this batch.",
    result: { selected_vehicle_id: null, selected_driver_id: null },
  });
  const results = validateBatchResults([unassignable], [plan[0]]);

  assert.equal(results[0].integrityStatus, "complete");
  assert.equal(results[0].assignmentStatus, "unassignable");
  assert.equal(results[0].reason, "No eligible vehicle can carry this batch.");
  assert.equal(results[0].result.selected_vehicle_id, null);
  assert.equal(results[0].result.selected_driver_id, null);
});
