# DEC-134, DEC-135 : livraison payée par le client final.
# Dakar : 5 zones de quartiers (1 500 à 2 500 F) ; hors de Dakar : forfait de 2 500 F (zone 0).
# Les villes hors de Dakar passent en zone 0 ; l'ancienne ligne « Dakar » devient la zone 5
# (quartier absent de la liste) ; les quartiers des images du fondateur sont ajoutés.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("logistics", "0003_receivingaccounts"),
    ]

    operations = [
        migrations.CreateModel(
            name="DeliveryZone",
            fields=[
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("number", models.PositiveSmallIntegerField(primary_key=True, serialize=False)),
                ("fee_xof", models.PositiveBigIntegerField()),
            ],
            options={
                "ordering": ["number"],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("number__lte", 5)), name="delivery_zone_0_to_5"
                    )
                ],
            },
        ),
        migrations.RemoveConstraint(model_name="deliverycity", name="delivery_city_dakar_is_free"),
        migrations.AddField(
            model_name="deliverycity",
            name="zone",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="places",
                to="logistics.deliveryzone",
            ),
        ),
    ]
