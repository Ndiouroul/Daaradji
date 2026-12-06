"""Stockage des fichiers (images, factures, QR codes, archives).

Deux backends :
- `local` (par défaut) : dossier STORAGE_PATH/uploads ;
- `s3` : SeaweedFS via son API compatible S3 (STORAGE_BACKEND=s3, nécessite boto3).
La base de données ne conserve que les clés des fichiers.
"""
import io
import mimetypes
import os

from flask import current_app
from werkzeug.utils import secure_filename

from ..utils import DomainError, new_id

SIGNATURES = {
    "png": [b"\x89PNG\r\n\x1a\n"],
    "jpg": [b"\xff\xd8\xff"],
    "jpeg": [b"\xff\xd8\xff"],
    "gif": [b"GIF87a", b"GIF89a"],
    "webp": [b"RIFF"],
    "pdf": [b"%PDF"],
    "mp3": [b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"],
    "ogg": [b"OggS"],
    "webm": [b"\x1a\x45\xdf\xa3"],
    "mp4": [],  # « ftyp » à l'octet 4 (contrôlé à part)
    "m4a": [],
}
FTYP_EXT = {"mp4", "m4a"}
IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp"}
DOC_EXT = IMAGE_EXT | {"pdf"}


def _backend():
    return os.getenv("STORAGE_BACKEND", "local")


def _local_root():
    root = os.path.join(current_app.config["STORAGE_PATH"], "uploads")
    os.makedirs(root, exist_ok=True)
    return root


def _s3():
    import boto3  # importé à la demande
    return boto3.client("s3", endpoint_url=os.getenv("SEAWEED_ENDPOINT"),
                        aws_access_key_id=os.getenv("SEAWEED_ACCESS_KEY"),
                        aws_secret_access_key=os.getenv("SEAWEED_SECRET_KEY"),
                        region_name=os.getenv("SEAWEED_REGION", "us-east-1"))


def _bucket():
    return os.getenv("SEAWEED_BUCKET", "daaradji-files")


def _clean_key(key):
    """Clé relative sûre : pas de remontée, d'octet nul ni de séparateur Windows ; reste sous la racine locale."""
    key = (key or "").strip("/")
    if not key or ".." in key.split("/") or "\x00" in key or "\\" in key or len(key) > 500:
        return None
    return key


def _local_path(key):
    root = os.path.realpath(_local_root())
    path = os.path.realpath(os.path.join(root, key))
    if os.path.commonpath([root, path]) != root:
        raise DomainError("Chemin de fichier invalide.")
    return path


def put_bytes(key, data, content_type=None):
    key = _clean_key(key)
    if key is None:
        raise DomainError("Chemin de fichier invalide.")
    if _backend() == "s3":
        _s3().put_object(Bucket=_bucket(), Key=key, Body=data,
                         ContentType=content_type or mimetypes.guess_type(key)[0] or "application/octet-stream")
    else:
        path = _local_path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
    return key


def get_bytes(key):
    key = _clean_key(key)
    if key is None:
        return None
    if _backend() == "s3":
        try:
            return _s3().get_object(Bucket=_bucket(), Key=key)["Body"].read()
        except Exception:
            return None
    try:
        path = _local_path(key)
    except DomainError:
        return None
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as fh:
        return fh.read()


def save_upload(file_storage, folder, allowed=IMAGE_EXT, max_mb=8):
    """Valide (extension + signature binaire + taille) puis enregistre un fichier envoyé."""
    if not file_storage or not getattr(file_storage, "filename", ""):
        return None
    name = secure_filename(file_storage.filename)
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in allowed:
        raise DomainError(f"Format non supporté ({', '.join(sorted(allowed))}).")
    data = file_storage.read()
    if len(data) > max_mb * 1024 * 1024:
        raise DomainError(f"Fichier trop volumineux (max {max_mb} Mo).")
    if ext in FTYP_EXT:
        if data[4:8] != b"ftyp":
            raise DomainError("Le contenu du fichier ne correspond pas à son extension.")
    elif not any(data.startswith(sig) for sig in SIGNATURES[ext]):
        raise DomainError("Le contenu du fichier ne correspond pas à son extension.")
    if ext == "webp" and data[8:12] != b"WEBP":
        raise DomainError("Le contenu du fichier ne correspond pas à son extension.")
    key = f"{folder.strip('/')}/{new_id('f_')}.{ext}"
    return put_bytes(key, data)


def size(key):
    data = get_bytes(key)
    return len(data) if data is not None else 0


def mime_of(key):
    return mimetypes.guess_type(key or "")[0] or "application/octet-stream"


def delete(key):
    """Supprime un fichier (purge des justificatifs, suppression de compte). Clé contrôlée comme à l'écriture."""
    key = _clean_key(key)
    if key is None:
        return False
    if _backend() == "s3":
        try:
            _s3().delete_object(Bucket=_bucket(), Key=key)
            return True
        except Exception:
            return False
    try:
        path = _local_path(key)
    except DomainError:
        return False
    if os.path.isfile(path):
        os.remove(path)
        return True
    return False


def open_stream(key):
    data = get_bytes(key)
    return (io.BytesIO(data), mimetypes.guess_type(key)[0] or "application/octet-stream") if data is not None else (None, None)
