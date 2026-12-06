"""Détection du type réel d'un fichier téléversé, à partir de sa signature binaire.

Utilisé partout où un fichier reçu d'un vendeur est nommé ou validé : messagerie (B1),
médias produits, pièce d'identité. Ne fait **jamais** confiance à l'extension fournie par
l'expéditeur, ni au `Content-Type` déclaré par le navigateur : les deux sont falsifiables
(security-architecture §6).
"""

IMAGE = "image"
VIDEO = "video"

# Sous-types MP4 reconnus dans la boîte "ftyp" (ISO/IEC 14496-12), 4 octets après la taille
# et le marqueur "ftyp". Un sous-type hors de cette liste est refusé : on préfère refuser un
# format vidéo légitime mais rare plutôt qu'accepter un conteneur inconnu qui pourrait être
# mal interprété. Complété (retour d'orchestrateur, aller-retour 1/3) avec les marques des
# vidéos filmées au téléphone : `iso4`/`iso5`/`iso6` (ISO base media, versions récentes),
# `3gp6` (3GPP2 plus récent), `3g2a` (3GPP2), `MSNV` (PlayReady/Nero, vu sur certains Android).
_MP4_FTYP_SUBTYPES = {
    b"isom",
    b"iso2",
    b"iso4",
    b"iso5",
    b"iso6",
    b"mp41",
    b"mp42",
    b"avc1",
    b"M4V ",
    b"M4VP",
    b"3gp4",
    b"3gp5",
    b"3gp6",
    b"3g2a",
    b"MSNV",
}

# QuickTime ("qt  ") : format des vidéos filmées sur iPhone, acceptées avant le correctif B1.
# Accepté séparément du MP4 (extension et Content-Type différents, security-architecture §6).
_QUICKTIME_FTYP_SUBTYPES = {b"qt  "}


def detect_kind_and_extension(uploaded) -> tuple[str, str] | tuple[None, None]:
    """Lit le début du fichier et renvoie `(kind, extension)` d'après sa signature réelle.

    `(None, None)` si aucun format connu (JPEG, PNG, WebP, MP4, QuickTime) n'est reconnu.
    Remet toujours le curseur du fichier à zéro avant de renvoyer, pour que l'appelant puisse
    le relire ou le sauvegarder ensuite.
    """
    head = uploaded.read(32)
    uploaded.seek(0)
    if head.startswith(b"\xff\xd8\xff"):
        return IMAGE, "jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return IMAGE, "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return IMAGE, "webp"
    if head[4:8] == b"ftyp":
        subtype = head[8:12]
        if subtype in _MP4_FTYP_SUBTYPES:
            return VIDEO, "mp4"
        if subtype in _QUICKTIME_FTYP_SUBTYPES:
            return VIDEO, "mov"
    return None, None


def looks_like_image(uploaded) -> bool:
    """Vrai si la signature réelle du fichier est une image (JPEG, PNG ou WebP)."""
    kind, _extension = detect_kind_and_extension(uploaded)
    return kind == IMAGE


# Content-Type servi pour un fichier déjà nommé d'après sa signature réelle (jamais déduit du
# nom stocké) : messagerie (`MessageFileView`) et médias produits (admin, vendeur, page
# publique). Une extension hors liste (donnée historique mal nommée) n'a pas de Content-Type
# ici : l'appelant doit alors servir `application/octet-stream` en téléchargement forcé.
SERVED_CONTENT_TYPES = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "mp4": "video/mp4",
    "mov": "video/quicktime",
}


def content_type_for_extension(extension: str) -> str | None:
    """Content-Type de la liste blanche pour cette extension, ou None si hors liste."""
    return SERVED_CONTENT_TYPES.get(extension.lower())
