"""Contrôle système DEC-178 : MONEYFUSION_FEE_BASIS_POINTS doit rester dans 0..2000 (0 à
20 %), sinon ``manage.py check --deploy`` échoue (``visend.E001``) au lieu d'appliquer un
taux mal réglé en silence."""

from django.core.checks import run_checks
from django.test import override_settings


def _ids():
    return {m.id for m in run_checks(include_deployment_checks=True)}


@override_settings(MONEYFUSION_FEE_BASIS_POINTS=300)
def test_a_normal_rate_raises_no_error():
    assert "visend.E001" not in _ids()


@override_settings(MONEYFUSION_FEE_BASIS_POINTS=0)
def test_a_zero_rate_is_allowed():
    assert "visend.E001" not in _ids()


@override_settings(MONEYFUSION_FEE_BASIS_POINTS=2_000)
def test_the_upper_bound_of_2000_is_allowed():
    assert "visend.E001" not in _ids()


@override_settings(MONEYFUSION_FEE_BASIS_POINTS=2_001)
def test_just_above_the_upper_bound_is_an_error():
    assert "visend.E001" in _ids()


@override_settings(MONEYFUSION_FEE_BASIS_POINTS=-1)
def test_a_negative_rate_is_an_error():
    assert "visend.E001" in _ids()


@override_settings(MONEYFUSION_FEE_BASIS_POINTS=10_000)
def test_a_rate_meant_as_a_percentage_is_caught():
    """Faute de réglage plausible : 10 000 entré en pensant régler « 100 % ». """
    assert "visend.E001" in _ids()
