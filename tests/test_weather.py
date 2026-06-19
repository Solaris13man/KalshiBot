from __future__ import annotations

import pytest

from kalshi_bot.weather import GaussianHighTempModel, HighTempDistribution


def test_distribution_integrates_to_one():
    dist = HighTempDistribution(mean=80.0, sigma=3.0)
    # Sum disjoint integer buckets across a wide range; should ~1.
    total = 0.0
    for t in range(50, 111):
        total += dist.prob_in_range(t - 0.5, t + 0.5)
    assert total == pytest.approx(1.0, abs=1e-3)


def test_open_ended_ranges():
    dist = HighTempDistribution(mean=80.0, sigma=3.0)
    below = dist.prob_in_range(None, 80.0)
    above = dist.prob_in_range(80.0, None)
    assert below == pytest.approx(0.5, abs=1e-6)
    assert above == pytest.approx(0.5, abs=1e-6)
    assert below + above == pytest.approx(1.0, abs=1e-9)


def test_prob_in_range_basic():
    dist = HighTempDistribution(mean=80.0, sigma=3.0)
    # +/- 1 sigma around the mean ~ 0.682
    p = dist.prob_in_range(77.0, 83.0)
    assert p == pytest.approx(0.6827, abs=1e-3)


def test_sigma_widens_with_lead_time():
    model = GaussianHighTempModel(base_sigma=2.5, sigma_per_day=1.5)
    assert model.sigma_for_lead_time(0) == pytest.approx(2.5)
    assert model.sigma_for_lead_time(3) == pytest.approx(7.0)
    near = model.build(80.0, 0)
    far = model.build(80.0, 5)
    assert far.sigma > near.sigma
