"""Chantier « haut-parleur » (contrat v2, I1 v2 §9.4) : état réel de la sortie d'un haut-parleur
(`Device.output`, JSON : prise branchée, volume, coupure, audible, seuil, date de mesure).

Purement additive : colonne nullable, défaut NULL = « état inconnu » (jamais audible) — toute
ligne existante reste valide et le prochain passage de l'inventaire la remplit. Réversible
(la colonne est retirée).
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [('api', '0008_haut_parleur')]

    operations = [
        migrations.AddField(
            model_name='device',
            name='output',
            field=models.JSONField(blank=True, default=None, null=True),
        ),
    ]
