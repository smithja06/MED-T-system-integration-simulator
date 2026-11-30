# ADR-0008: Two processing grid modes; separate grid, ids, placement and channels

**Status:** Accepted (Phase 1.1). Amends ADR-0006.

**Decision.**
- Processing grid modes:
  - `6x4`: the intended system; **default**; 24 patches.
  - `4x4`: legacy validation, matching the 16-LED V1 board; 16 patches.
- Features are computed directly over the selected grid on the valid image region. 24-patch results are never truncated to 16.
- `patch_id = row * column_count + column`. Row 0 is the top and column 0 the left of the unmirrored, rotation-corrected processed image.
- Bounds are `np.linspace(0, dim, n+1, dtype=int)`, so non-divisible sizes are covered exactly and patches are never empty (the grid rejects regions smaller than the grid).
- Four separate concepts, each with its own future contract:
  1. camera processing grid: `vision/grid.py`, implemented;
  2. logical patch ids: `FeatureFrame.patches[*].patch_id`, implemented;
  3. physical motor placement: Phase 4, `PatchToChannelMap`;
  4. firmware output channel mapping: Phase 3/4.
- The legacy LED firmware transpose (`ledIndex = row + 4*col`) belongs to layer 4 and is documented in `binary-protocol.md` §6. CV code never applies it.
- Switching grids does not reset optical-flow history: the flow field is full-frame and is only re-aggregated.

**Phase 2.1 amendment (CV-01):**
- `preprocessing.mirror_horizontal` was removed. Processing always uses canonical unmirrored coordinates.
- `visualization.mirror_display` mirrors images, patch rectangles, labels and flow vectors (`x -> W - x`, `dx -> -dx`) in the browser only. Clicks are mapped back to canonical coordinates, so patch ids never change.
- The `main` edge pipeline's mirrored patch `(r, c)` corresponds approximately to canonical `(r, cols-1-c)`. Canny is not mirror-symmetric, so the measured maximum difference is 0.0057 in density (`test_mirrored_reference_equals_canonical_with_reversed_columns`).
- Future physical channel maps (Phase 3/4) must start from canonical ids, never from display coordinates.
