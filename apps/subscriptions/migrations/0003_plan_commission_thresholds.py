# DEC-136 : seuils de commission par niveau, repris des images du fondateur.
# Niveau 1 : commission < 10 000 F ; niveau 2 : < 15 000 F ; niveaux 3 et 4 : sans limite.
# Seuils affichés au public : 5 000, 10 000 et 15 000 F (niveau 4 : partenariat).

from django.db import migrations, models

THRESHOLDS = {1: (10_000, 5_000), 2: (15_000, 10_000), 3: (None, 15_000), 4: (None, None)}


def set_thresholds(apps, schema_editor):
    SubscriptionPlan = apps.get_model("subscriptions", "SubscriptionPlan")
    for level, (below, minimum) in THRESHOLDS.items():
        SubscriptionPlan.objects.filter(level=level).update(
            commission_below_xof=below, min_commission_xof=minimum
        )


class Migration(migrations.Migration):
    dependencies = [
        ("subscriptions", "0002_seed_plans"),
    ]

    operations = [
        migrations.AddField(
            model_name="subscriptionplan",
            name="commission_below_xof",
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="subscriptionplan",
            name="min_commission_xof",
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
        migrations.RunPython(set_thresholds, migrations.RunPython.noop),
    ]
