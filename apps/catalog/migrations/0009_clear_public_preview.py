# DEC-164 : la page publique n'affiche plus de produits. Le champ reste (suppression différée),
# mais toute coche existante est levée pour éviter une donnée morte visible ailleurs.

from django.db import migrations


def clear_public_preview(apps, schema_editor):
    Product = apps.get_model("catalog", "Product")
    Product.objects.filter(in_public_preview=True).update(in_public_preview=False)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0008_product_visible_in_trial"),
    ]

    operations = [
        migrations.RunPython(clear_public_preview, migrations.RunPython.noop),
    ]
