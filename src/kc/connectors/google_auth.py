"""Credenciais Google com domain-wide delegation (somente leitura)."""

from functools import lru_cache

from google.oauth2 import service_account
from googleapiclient.discovery import build

from kc.config import get_settings

READ_SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",  # cobre Sheets/Docs/Slides em leitura
    "https://www.googleapis.com/auth/admin.directory.user.readonly",
    "https://www.googleapis.com/auth/admin.directory.orgunit.readonly",
    "https://www.googleapis.com/auth/admin.directory.group.readonly",
    "https://www.googleapis.com/auth/admin.directory.group.member.readonly",
]


def _creds(subject: str):
    s = get_settings()
    if not s.google_dwd_key_file:
        raise RuntimeError("KC_GOOGLE_DWD_KEY_FILE não configurado (modo google)")
    return service_account.Credentials.from_service_account_file(
        s.google_dwd_key_file, scopes=READ_SCOPES
    ).with_subject(subject)


@lru_cache
def service(api: str, version: str, as_admin: bool = False):
    s = get_settings()
    subject = s.google_admin_subject if as_admin else s.google_reader_subject
    return build(api, version, credentials=_creds(subject), cache_discovery=False)
