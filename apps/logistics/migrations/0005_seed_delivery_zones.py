# DEC-134, DEC-135 : livraison payée par le client final.
# Dakar : 5 zones de quartiers (1 500 à 2 500 F) ; hors de Dakar : forfait de 2 500 F (zone 0).
# Les villes hors de Dakar passent en zone 0 ; l'ancienne ligne « Dakar » devient la zone 5
# (quartier absent de la liste) ; les quartiers des images du fondateur sont ajoutés.

from django.db import migrations

FEES = {0: 2_500, 1: 1_500, 2: 2_000, 3: 2_000, 4: 2_000, 5: 2_500}

QUARTERS = {
    1: [
        "Plateau", "Médina", "Colobane", "Fass", "Gueule Tapée", "Grand Dakar", "Amitié",
        "Point E", "Fann",
    ],
    2: [
        "Grand-Yoff", "Patte d'Oie", "Cité Mixta", "Arafat", "Scat Urbam", "Nord-Foire",
        "Ouest-Foire", "Yoff", "Cambérène",
    ],
    3: [
        "Parcelles Assainies", "Yarakh", "Hann", "Hann Maristes", "Pikine", "Guédiawaye",
        "Thiaroye",
    ],
    4: [
        "Mermoz", "Sacré-Cœur", "Ouakam", "Mamelles", "Ngor", "Almadies", "Virage",
        "Cité Keur Gorgui",
    ],
    5: ["Rufisque", "Mbao", "Keur Massar", "Diamniadio", "Bargny"],
}


def seed_zones(apps, schema_editor):
    Zone = apps.get_model("logistics", "DeliveryZone")
    City = apps.get_model("logistics", "DeliveryCity")
    for number, fee in FEES.items():
        Zone.objects.update_or_create(number=number, defaults={"fee_xof": fee})
    City.objects.filter(is_dakar=False).update(zone_id=0)
    City.objects.filter(is_dakar=True).update(zone_id=5)
    for number, names in QUARTERS.items():
        for name in names:
            city = City.objects.filter(name__iexact=name).first()
            if city is None:
                City.objects.create(name=name, zone_id=number, is_dakar=True, is_active=True)
            else:
                City.objects.filter(pk=city.pk).update(zone_id=number, is_dakar=True)


class Migration(migrations.Migration):
    dependencies = [
        ("logistics", "0004_delivery_zones"),
    ]

    operations = [
        migrations.RunPython(seed_zones, migrations.RunPython.noop),
    ]
