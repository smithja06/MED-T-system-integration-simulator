# ADR-0006: Canonical 6x4 row-major grid; explicit state codecs

**Status:** Accepted, amended by ADR-0008 (grid modes) and ADR-0009 (protocol baseline).

**Context.**
- Upstream grids disagree: 6×4 in DIS and edge, 4×6 in brightness, and a transposed 4×4 in the LED firmware.
- The two 9-state encodings are incompatible (V1 `b<<2|d` and SK17 `e*3+d`).

**Decision.**
- The canonical grid is 6 rows × 4 cols, `p = r*4 + c`, unmirrored camera image. This matches DIS and the edge pipeline.
- Logical levels are carried separately, and turned into wire values only by a named codec.
- Physical channel mapping is a separate `PatchToChannelMap`. The LED transpose lives there.

**Consequences.**
- No silent reinterpretation of states.
- The brightness 4×6 script needs a declared translation if it is reused.
