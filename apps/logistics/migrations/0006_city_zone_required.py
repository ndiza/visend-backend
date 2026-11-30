# DEC-134, DEC-135 : chaque lieu a une zone ; son tarif vient de la zone.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("logistics", "0005_seed_delivery_zones"),
    ]

    operations = [
        migrations.AlterField(
            model_name="deliverycity",
            name="zone",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="places",
                to="logistics.deliveryzone",
            ),
        ),
        migrations.RemoveField(model_name="deliverycity", name="transport_fee_xof"),
    ]
