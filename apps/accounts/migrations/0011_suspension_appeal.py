"""DEC-163 (lot L4) : contestation d'une suspension. Additive, aucune donnée existante
modifiée (les vendeurs déjà suspendus n'ont aucune contestation)."""

import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0010_payout_account_change"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="SuspensionAppeal",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("public_id", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("suspended_at", models.DateTimeField()),
                ("text", models.TextField(max_length=1000)),
                ("respond_by", models.DateTimeField()),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("pending", "En attente"),
                            ("lifted", "Levée"),
                            ("upheld", "Maintenue"),
                        ],
                        default="pending",
                        max_length=8,
                    ),
                ),
                ("response", models.TextField(blank=True, max_length=1000)),
                ("responded_at", models.DateTimeField(blank=True, null=True)),
                (
                    "responded_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "seller",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="suspension_appeals",
                        to="accounts.sellerprofile",
                    ),
                ),
            ],
        ),
        migrations.AddIndex(
            model_name="suspensionappeal",
            index=models.Index(fields=["seller", "-created_at"], name="appeal_recent_idx"),
        ),
        migrations.AddConstraint(
            model_name="suspensionappeal",
            constraint=models.CheckConstraint(
                condition=models.Q(("status__in", ["pending", "lifted", "upheld"])),
                name="appeal_status_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="suspensionappeal",
            constraint=models.UniqueConstraint(
                condition=models.Q(("status", "pending")),
                fields=("seller",),
                name="appeal_one_pending_per_seller",
            ),
        ),
        migrations.AddConstraint(
            model_name="suspensionappeal",
            constraint=models.CheckConstraint(
                condition=models.Q(("status", "pending"))
                | (
                    models.Q(("responded_at__isnull", False))
                    & models.Q(_negated=True, response="")
                ),
                name="appeal_answered_has_response",
            ),
        ),
    ]
