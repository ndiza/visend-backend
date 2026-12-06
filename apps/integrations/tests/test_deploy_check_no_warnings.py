"""Plan de test B9 : `check --deploy` doit être totalement silencieux dans un environnement
qui ressemble à la production (zéro avertissement), sans que `visend.W001`/`W002` restent
masqués quand la configuration est réellement incomplète (non-régression, déjà couvert par
`apps/integrations/tests/test_email.py`, volontairement laissé intact).

Ces tests lancent un vrai sous-processus `python manage.py check --deploy --fail-level WARNING`
avec `DJANGO_SETTINGS_MODULE=config.settings.production`, exactement comme le fait
`make check-deploy` : les réglages réels de production.py (HSTS, cookies sécurisés, etc.) sont
alors appliqués, ce qui n'est pas le cas des tests pytest ordinaires (`config.settings.test`).

Constat en lisant la sortie réelle de `make check-deploy` (9 avertissements aujourd'hui) :
aucun avertissement de sécurité Django standard (`security.W0xx`) n'apparaît — la
configuration de `config/settings/production.py` les couvre déjà. Les 9 avertissements sont :
7 `drf_spectacular.W001` (schéma OpenAPI : vue sans queryset exploitable en anonyme, noms de
composants/enum en collision) + `visend.W001`/`visend.W002` (prestataire e-mail et URL
publique, qui s'affichent ici seulement parce que `make check-deploy` ne fixe pas EMAIL_HOST
ni FRONTEND_URL — pas une vraie faille de l'environnement réel). Ce fichier documente donc des
hypothèses différentes de la liste littérale du plan (`security.W004/W008/...`), qui ne
correspond pas à ce qui est réellement observé.
"""

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def _run_check_deploy(*, email_host: str, frontend_url: str) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "config.settings.production",
        "DJANGO_ALLOWED_HOSTS": "visend.example",
        "DJANGO_SECRET_KEY": "test-only-" + "x" * 48,
        "EMAIL_HOST": email_host,
        "FRONTEND_URL": frontend_url,
    }
    return subprocess.run(
        [sys.executable, "manage.py", "check", "--deploy", "--fail-level", "WARNING"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


# --- B9-01 : zéro avertissement dans un environnement qui ressemble à la production --------


def test_B9_01_check_deploy_is_fully_silent_when_configured_like_production():
    """`make check-deploy` doit rendre le code 0 sans aucun avertissement affiché, pas
    seulement l'absence de W001/W002. Échoue aujourd'hui : 7 avertissements
    `drf_spectacular.W001` restent, indépendamment de la configuration e-mail/URL (schéma
    OpenAPI mal formé pour certaines vues/enums)."""
    result = _run_check_deploy(
        email_host="smtp-relay.brevo.com", frontend_url="https://accessdigital.sn"
    )

    assert result.returncode == 0, result.stderr
    assert "WARNINGS" not in result.stderr, result.stderr


# --- B9-02 : non-régression, visend.W001/W002 toujours détectés si réellement mal configuré -


def test_B9_02_regression_guard_matches_the_existing_email_tests():
    """Garde-fou explicite, au niveau de `make check-deploy` : les deux tests existants de
    `test_email.py` (`test_deploy_check_warns_without_provider_and_with_local_url` et
    `test_deploy_check_is_quiet_when_configured`) ne doivent pas être cassés par un correctif
    de B9-01 qui masquerait W001/W002 au lieu de corriger les vraies causes."""
    misconfigured = _run_check_deploy(email_host="", frontend_url="http://localhost:5173")
    configured = _run_check_deploy(
        email_host="smtp-relay.brevo.com", frontend_url="https://accessdigital.sn"
    )

    assert "visend.W001" in misconfigured.stderr
    assert "visend.W002" in misconfigured.stderr
    assert "visend.W001" not in configured.stderr
    assert "visend.W002" not in configured.stderr


# --- B9-03 : pas d'avertissement de sécurité Django standard (déjà vrai, non-régression) ----


def test_B9_03_no_standard_django_security_warning():
    """Non-régression : aucun avertissement `security.W0xx` (HSTS, cookies sécurisés,
    X-Frame-Options, etc.) n'apparaît dans `make check-deploy` — `config/settings/production.py`
    les couvre déjà. Contrairement à la liste précise du plan (W004/W008/W009/W018/W019/W021,
    qui supposait que ces réglages manquaient), c'est déjà le cas : ce test passe déjà."""
    result = _run_check_deploy(
        email_host="smtp-relay.brevo.com", frontend_url="https://accessdigital.sn"
    )

    assert "security.W0" not in result.stderr, result.stderr
