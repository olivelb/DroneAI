from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest

ORTHO_ROOT = Path(__file__).resolve().parents[1] / "app1-colmap"
if str(ORTHO_ROOT) not in sys.path:
    sys.path.insert(0, str(ORTHO_ROOT))

from gaussian_ortho.sh_basis import SH_C0, evaluate_sh_basis, evaluate_sh_basis_direction  # noqa: E402


@pytest.mark.parametrize("degree", [0, 1, 2, 3])
def test_scalar_and_numpy_sh_basis_match_across_degrees(degree: int):
    raw_directions = np.asarray(
        [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0], [1.0, -2.0, 3.0]],
        dtype=np.float64,
    )
    unit_directions = raw_directions / np.linalg.norm(raw_directions, axis=1, keepdims=True)
    array_basis = evaluate_sh_basis(degree, unit_directions, array_module=np)

    assert array_basis.shape == (4, (degree + 1) ** 2)
    assert array_basis.dtype == np.float32
    np.testing.assert_allclose(array_basis[:, 0], SH_C0, rtol=1e-6)

    for row_index, direction in enumerate(raw_directions):
        scalar_basis = evaluate_sh_basis_direction(degree, tuple(float(v) for v in direction))
        assert len(scalar_basis) == (degree + 1) ** 2
        assert math.isclose(scalar_basis[0], SH_C0, rel_tol=1e-12)
        np.testing.assert_allclose(array_basis[row_index], scalar_basis, rtol=1e-6, atol=1e-6)


@pytest.mark.parametrize(
    ("degree", "direction", "message"),
    [
        (-1, (1.0, 0.0, 0.0), "degree"),
        (4, (1.0, 0.0, 0.0), "degree"),
        (1, (1.0, 0.0), "three finite"),
        (1, (1.0, float("nan"), 0.0), "three finite"),
        (1, (0.0, 0.0, 0.0), "non-zero"),
    ],
)
def test_scalar_sh_basis_rejects_invalid_inputs(degree, direction, message):
    with pytest.raises(ValueError, match=message):
        evaluate_sh_basis_direction(degree, direction)


def test_numpy_sh_basis_rejects_invalid_degree_and_shape():
    with pytest.raises(ValueError, match="degree"):
        evaluate_sh_basis(4, np.zeros((1, 3), dtype=np.float32), array_module=np)
    with pytest.raises(ValueError, match="shape"):
        evaluate_sh_basis(1, np.zeros((3,), dtype=np.float32), array_module=np)
