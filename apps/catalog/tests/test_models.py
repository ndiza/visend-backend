import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction

from apps.catalog.models import MAX_IMAGE_BYTES, Product, ProductMedia


def _product(**overrides):
    values = {
        "name": "Sac",
        "description": "Sac en cuir",
        "price_xof": 10_000,
        "commission_xof": 2_000,
    }
    values.update(overrides)
    return Product.objects.create(**values)


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["price_xof", "commission_xof"])
def test_adr0005_amounts_cannot_be_zero(field):
    with pytest.raises(IntegrityError), transaction.atomic():
        _product(**{field: 0})


@pytest.mark.django_db
def test_new_product_is_a_draft_with_a_public_id():
    product = _product()

    assert product.status == Product.Status.DRAFT
    assert product.public_id is not None


def _media(product, kind, name, size):
    return ProductMedia(product=product, kind=kind, file=SimpleUploadedFile(name, b"x" * size))


def test_dec40_mp4_video_is_accepted(product):
    _media(product, "video", "demo.mp4", 1024).full_clean()


@pytest.mark.parametrize("name", ["demo.mov", "demo.avi"])
def test_dec40_other_video_formats_are_refused(product, name):
    with pytest.raises(ValidationError):
        _media(product, "video", name, 1024).full_clean()


@pytest.mark.parametrize("name", ["photo.jpg", "photo.jpeg", "photo.png", "photo.webp"])
def test_dec40_image_formats_are_accepted(product, name):
    _media(product, "image", name, 1024).full_clean()


def test_dec40_an_mp4_cannot_be_declared_as_an_image(product):
    with pytest.raises(ValidationError):
        _media(product, "image", "demo.mp4", 1024).full_clean()


def test_dec40_image_above_10_mb_is_refused(product):
    with pytest.raises(ValidationError):
        _media(product, "image", "photo.jpg", MAX_IMAGE_BYTES + 1).full_clean()
