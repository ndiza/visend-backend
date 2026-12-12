"""L1-B-06 (DEC-164) : migration de données `0009_clear_public_preview`.

Tous les `Product.in_public_preview` existants doivent passer à `False`. Le champ reste
(suppression différée à une version suivante), mais plus aucune ligne ne doit rester cochée.
"""

import importlib

import pytest

from apps.catalog.models import Product


def _product(name, *, preview):
    return Product.objects.create(
        name=name,
        description="d",
        price_xof=10_000,
        commission_xof=2_000,
        purchase_price_xof=5_000,
        stock_available=1,
        in_public_preview=preview,
    )


@pytest.mark.django_db
def test_L1_B_06_the_migration_clears_every_in_public_preview_flag():
    module = importlib.import_module("apps.catalog.migrations.0009_clear_public_preview")

    ticked = _product("Ticked", preview=True)
    other_ticked = _product("Also ticked", preview=True)
    untouched = _product("Not ticked", preview=False)

    module.clear_public_preview(apps=_AppsShim(), schema_editor=None)

    ticked.refresh_from_db()
    other_ticked.refresh_from_db()
    untouched.refresh_from_db()
    assert ticked.in_public_preview is False
    assert other_ticked.in_public_preview is False
    assert untouched.in_public_preview is False


class _AppsShim:
    """Simule l'objet `apps` passé par Django à une migration RunPython."""

    def get_model(self, app_label, model_name):
        assert app_label == "catalog"
        assert model_name == "Product"
        return Product
