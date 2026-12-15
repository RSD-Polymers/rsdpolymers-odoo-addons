# Manufacturing Correction Request Workflow

## Roles and sequence

1. QA creates and submits a Deviation against the Manufacturing Order. QA records the issue, impact, investigation and corrective action. QA does **not** select stock operation lines and does not need stock operation-line access.
2. A Production Co-Ordinator opens the submitted Deviation and creates a Manufacturing Correction Request.
3. On the Draft Correction Request, the Production Co-Ordinator selects the exact existing operation lines in separate groups: raw materials, secondary finished products (including secondary outputs even when `byproduct_id` is empty), and the main finished product.
4. The Coordinator enters the correction reason and submits the request. The selected lines are copied into immutable authorization snapshots. Manufacturing Managers are notified; approval is not required by this workflow.
5. The Production Co-Ordinator starts the correction. A System Administrator may use the direct override, which uses the same selected-line validation and snapshot rules.
6. During In Progress, only the snapshotted lines and allowed correction categories are authorized: raw-material lot/serial, secondary finished-product lot/serial, main finished-product lot/serial, and main finished-product quantity. Operation-line creation, deletion, product, move, location and unrelated changes remain blocked by the Output Form lock.
7. The Coordinator records completion notes and completes the request. Temporary correction access ends.

## Access boundaries

- QA has no operation-line selection on the Deviation form and does not require stock move / stock move line access.
- The Coordinator receives read access to MO-linked stock moves and operation lines in allowed companies for selection.
- The Coordinator's stock operation-line write access is record-rule limited to MOs flagged as having an In Progress correction request. The server-side `stock.move.line` override performs the final exact-line and field-level authorization check.
- Create and unlink access on stock moves and operation lines is not granted by this workflow.
- The active request, linked Output Form, MO, deviation state and QA verification state are revalidated before correction access is granted.
- Existing authorization relation tables are retained for raw-material and legacy by-product snapshots during upgrade.

## Pre-production tests

1. QA submits a Deviation without selecting any operation lines.
2. Production Co-Ordinator creates the Correction Request and confirms the three operation-line selectors are available.
3. Confirm the secondary finished-product selector includes Scrubber Liquor when its `byproduct_id` is empty and its product differs from the MO main product.
4. Confirm the main finished-product selector excludes all secondary products.
5. Select lines, submit and start the request. Confirm selected lines become readonly.
6. Confirm Coordinator can update lot/serial only on selected raw, secondary or main finished lines.
7. Confirm Coordinator can update quantity only on selected main finished-product lines.
8. Attempt changes to unselected lines and to product, move, location, create or unlink operations; all must be denied.
9. Complete the request and confirm corrections are blocked again.
10. Test multi-company access and System Administrator direct override.

Python syntax and XML/CSV structural checks were run while preparing this patch. A live Odoo registry upgrade and end-to-end database test have not been run.
