# DEC-137 : case « Visible pendant l'essai gratuit ». Les produits déjà publiés restent
# visibles pendant l'essai (ils l'étaient jusqu'ici) ; les nouveaux produits ne le sont que
# si l'admin coche la case.

from django.db import migrations, models


def keep_published_visible(apps, schema_editor):
    Product = apps.get_model("catalog", "Product")
    Product.objects.filter(status="published").update(visible_in_trial=True)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0007_seed_categories"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="visible_in_trial",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(keep_published_visible, migrations.RunPython.noop),
    ]
