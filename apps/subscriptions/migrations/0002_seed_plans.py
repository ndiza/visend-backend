# Les 4 niveaux d'abonnement confirmés par le fondateur (DEC-14, DEC-18).
# Les noms commerciaux restent à décider (PD-01) : « Niveau 1 » à « Niveau 4 » en attendant.

from django.db import migrations

PLANS = [
    (1, "Niveau 1", 9_900),
    (2, "Niveau 2", 14_900),
    (3, "Niveau 3", 19_900),
    (4, "Niveau 4", 24_900),
]


def create_plans(apps, schema_editor):
    SubscriptionPlan = apps.get_model("subscriptions", "SubscriptionPlan")
    for level, label, price_xof in PLANS:
        SubscriptionPlan.objects.update_or_create(
            level=level, defaults={"label": label, "price_xof": price_xof, "is_active": True}
        )


class Migration(migrations.Migration):
    dependencies = [
        ("subscriptions", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(create_plans, migrations.RunPython.noop),
    ]
