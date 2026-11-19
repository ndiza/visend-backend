"""Catégories de départ (DEC-114), inspirées des rayons de Jumia Sénégal et CoinAfrique.

PROPOSITION — l'admin les renomme, les réordonne ou les supprime librement. Aucun produit
n'est rangé automatiquement : c'est l'admin qui choisit la catégorie de chaque produit.
"""

from django.db import migrations

CATEGORIES = [
    "Téléphones & Accessoires",
    "High-Tech & Audio",
    "Mode & Accessoires",
    "Santé & Beauté",
    "Maison & Cuisine",
    "Bébé & Enfant",
    "Sport & Loisirs",
    "Auto & Moto",
]


def seed(apps, schema_editor):
    Category = apps.get_model("catalog", "Category")
    for position, name in enumerate(CATEGORIES, start=1):
        Category.objects.get_or_create(name=name, defaults={"position": position * 10})


def unseed(apps, schema_editor):
    Category = apps.get_model("catalog", "Category")
    # Seulement celles qu'aucun produit n'utilise : on ne retire jamais un rangement fait par l'admin.
    Category.objects.filter(name__in=CATEGORIES, products__isnull=True).delete()


class Migration(migrations.Migration):
    dependencies = [("catalog", "0006_category_product_category")]

    operations = [migrations.RunPython(seed, unseed)]
