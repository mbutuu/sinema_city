import hashlib
import hmac
import secrets

REF_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32: no I, L, O, U


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def tokens_match(token: str, stored_hash: bytes) -> bool:
    return hmac.compare_digest(hash_token(token), bytes(stored_hash))


def new_public_ref() -> str:
    return "SC-" + "".join(secrets.choice(REF_ALPHABET) for _ in range(6))


def mask_phone(phone: str | None) -> str:
    if not phone:
        return "-"
    return phone[:4] + "*" * max(0, len(phone) - 7) + phone[-3:]
