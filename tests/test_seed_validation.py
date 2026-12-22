from pathlib import Path

import pytest

from backend.seed import SeedValidationError, read_and_validate

ARCHIVE = Path(__file__).parents[1] / "1797832421911-twiggy_genie_v1.zip"


def test_source_archive_validation_and_counts() -> None:
    restaurants, dishes = read_and_validate(ARCHIVE)
    assert len(restaurants) == 120
    assert len(dishes) == 3000
    assert dishes[0]["spice_level"] == 4
    assert any(dish["spice_level"] == 0 for dish in dishes)


def test_unexpected_archive_version_is_rejected_before_database_work(tmp_path: Path) -> None:
    copied = tmp_path / "dataset.zip"
    copied.write_bytes(ARCHIVE.read_bytes() + b"invalid")
    with pytest.raises(SeedValidationError, match="unexpected dataset version"):
        read_and_validate(copied)
