"""Regression tests for the internal security scan fixes (region validation, log gating/redaction)."""
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from runtime_provider import validate_region_id


@pytest.mark.parametrize("region", ["cn-hangzhou", "cn-beijing", "us-west-1", "a", "x" * 64])
def test_validate_region_id_accepts_valid_regions(region):
    assert validate_region_id(region) == region


def test_validate_region_id_accepts_center_when_allowed():
    assert validate_region_id("CENTER", allow_center=True) == "CENTER"


@pytest.mark.parametrize("region", [
    "CENTER",
    "evil.example#",
    "evil.example/",
    "cn hangzhou",
    "CN-Hangzhou",
    "",
    None,
    "x" * 65,
])
def test_validate_region_id_rejects_invalid_regions(region):
    with pytest.raises(ValueError):
        validate_region_id(region)
