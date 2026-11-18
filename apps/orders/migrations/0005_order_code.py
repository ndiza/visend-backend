"""DEC-98 : code de commande lisible, ajouté aux commandes existantes puis rendu unique."""

from django.db import migrations, models

import apps.orders.models


def fill_codes(registry, schema_editor):
    Order = registry.get_model("orders", "Order")
    used = set()
    for order in Order.objects.filter(code__isnull=True).only("pk"):
        code = apps_orders_code(used)
        Order.objects.filter(pk=order.pk).update(code=code)


def apps_orders_code(used):
    while True:
        code = apps.orders.models.new_order_code()
        if code not in used:
            used.add(code)
            return code


class Migration(migrations.Migration):
    dependencies = [("orders", "0004_remove_order_order_status_valid_and_more")]

    operations = [
        migrations.AddField(
            model_name="order",
            name="code",
            field=models.CharField(max_length=9, null=True, editable=False),
        ),
        migrations.RunPython(fill_codes, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="order",
            name="code",
            field=models.CharField(
                default=apps.orders.models.new_order_code,
                editable=False,
                max_length=9,
                unique=True,
            ),
        ),
    ]
