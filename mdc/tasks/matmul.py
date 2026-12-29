"""Matrix multiplication task: one block of ``C = A x B``.

``A`` and ``B`` are ``n x n`` matrices with entries 0..99. Every entry comes from a formula of the
seed and its position (:func:`entries`), so a worker makes exactly the rows and columns it needs and
**no matrix travels to it**; only its block of the product comes back.

The block is computed with int32 arithmetic, which is exact here: an entry is at most
``2048 * 99 * 99``, about 2e7. So every device returns the same bytes, and the verifier can compare
results as it does for image tiles. They travel as those bytes (:func:`pack`): the protocol then
needs no second array type.

numpy multiplies integers without an optimised library (BLAS), which makes this a real CPU load.
The reference uses the other route, float64 with BLAS, which is exact below 2**53. The check of the
final result is therefore independent of the code the workers run.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import numpy.typing as npt

from mdc.common.validation import MATRIX_BLOCK
from mdc.tasks.errors import check_deadline

I32Array = npt.NDArray[np.int32]
ENTRY_LIMIT = 100  # entries are 0..99
ROWS_PER_CHECK = 16  # rows of the block between deadline checks


def entries(seed: int, n: int, second: bool, rows: range, cols: range) -> I32Array:
    """The given rows and columns of ``A`` (or of ``B`` if ``second``): SplitMix64 of the position.

    Written out instead of using ``numpy.random``, whose streams may change between versions.
    """
    i = np.arange(rows.start, rows.stop, dtype=np.uint64)[:, None]
    j = np.arange(cols.start, cols.stop, dtype=np.uint64)[None, :]
    first = np.array(seed + (n * n if second else 0), dtype=np.uint64)
    z = (first + i * np.uint64(n) + j) * np.uint64(0x9E3779B97F4A7C15)
    z = (z ^ (z >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
    z = (z ^ (z >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    out: I32Array = ((z ^ (z >> np.uint64(31))) % np.uint64(ENTRY_LIMIT)).astype(np.int32)
    return out


def pack(block: npt.NDArray[Any]) -> npt.NDArray[np.uint8]:
    """The numbers as little-endian int32 bytes: ``(h, w)`` becomes ``(h, 4 * w)`` uint8."""
    return np.ascontiguousarray(block, dtype="<i4").view(np.uint8)


def unpack(data: npt.NDArray[np.uint8]) -> I32Array:
    """Inverse of :func:`pack`."""
    return np.ascontiguousarray(data).view("<i4").astype(np.int32)


def multiply_block(
    seed: int, n: int, row: int, col: int, deadline: float | None = None
) -> npt.NDArray[np.uint8]:
    """Block ``(row, col)`` of the product, packed. The parameters are validated by the caller."""
    a = entries(seed, n, False, range(row * MATRIX_BLOCK, (row + 1) * MATRIX_BLOCK), range(n))
    b = entries(seed, n, True, range(n), range(col * MATRIX_BLOCK, (col + 1) * MATRIX_BLOCK))
    out = np.empty((MATRIX_BLOCK, MATRIX_BLOCK), dtype=np.int32)
    for top in range(0, MATRIX_BLOCK, ROWS_PER_CHECK):
        check_deadline(deadline)
        out[top : top + ROWS_PER_CHECK] = a[top : top + ROWS_PER_CHECK] @ b
    return pack(out)


def reference_product(seed: int, n: int) -> I32Array:
    """The whole product by the independent float64 route."""
    a = entries(seed, n, False, range(n), range(n)).astype(np.float64)
    b = entries(seed, n, True, range(n), range(n)).astype(np.float64)
    product: I32Array = (a @ b).astype(np.int32)
    return product
