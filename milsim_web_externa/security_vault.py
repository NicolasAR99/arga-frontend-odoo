"""Bóveda criptográfica local (Fernet: AES-128-CBC + HMAC-SHA256).
Protege en disco las claves VAPID, suscripciones push, secret_key de sesiones
y opcionalmente las variables de entorno (.env -> env.enc).
"""
import hashlib
import json
import os
import secrets
from pathlib import Path

try:
    from cryptography.fernet import Fernet, InvalidToken
    CRYPTO_AVAILABLE = True
except Exception:
    CRYPTO_AVAILABLE = False
    InvalidToken = Exception


def _chmod_private(path: Path) -> None:
    try:
        if os.name != "nt":
            os.chmod(path, 0o600)
    except Exception:
        pass


class SecurityVault:
    def __init__(self, vault_dir: Path):
        self.vault_dir = Path(vault_dir)
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self._key_file = self.vault_dir / ".vault.key"
        self._fernet = self._init_fernet() if CRYPTO_AVAILABLE else None

    @property
    def is_encrypted(self) -> bool:
        return self._fernet is not None

    def _init_fernet(self):
        env_master = os.getenv("VAULT_MASTER_KEY", "").strip()
        if env_master:
            key_bytes = env_master.encode("utf-8")
        elif self._key_file.exists():
            key_bytes = self._key_file.read_bytes().strip()
        else:
            key_bytes = Fernet.generate_key()
            self._key_file.write_bytes(key_bytes)
            _chmod_private(self._key_file)
        return Fernet(key_bytes)

    def encrypt_bytes(self, data: bytes) -> bytes:
        if not self._fernet:
            return data
        return self._fernet.encrypt(data)

    def decrypt_bytes(self, token: bytes) -> bytes:
        if not self._fernet:
            return token
        return self._fernet.decrypt(token)

    def save_json(self, enc_name: str, data, legacy_plain_name: str = None) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        target = self.vault_dir / enc_name
        target.write_bytes(self.encrypt_bytes(raw))
        _chmod_private(target)
        if legacy_plain_name:
            legacy = self.vault_dir / legacy_plain_name
            if legacy.exists():
                try:
                    legacy.unlink()
                except Exception:
                    pass

    def load_json(self, enc_name: str, default, legacy_plain_name: str = None):
        target = self.vault_dir / enc_name
        if target.exists():
            try:
                raw = self.decrypt_bytes(target.read_bytes())
                return json.loads(raw.decode("utf-8"))
            except (InvalidToken, Exception):
                return default

        # Migración automática desde archivo plano heredado -> encriptado
        if legacy_plain_name:
            legacy = self.vault_dir / legacy_plain_name
            if legacy.exists():
                try:
                    data = json.loads(legacy.read_text(encoding="utf-8"))
                    self.save_json(enc_name, data, legacy_plain_name=legacy_plain_name)
                    return data
                except Exception:
                    return default
        return default

    def get_or_create_secret_key(self) -> str:
        env_key = os.getenv("FLASK_SECRET_KEY", "").strip()
        if env_key:
            return env_key
        data = self.load_json("secret_key.enc", None, legacy_plain_name=None)
        if isinstance(data, dict) and data.get("key"):
            return data["key"]
        # Migrar secret_key.txt si existía
        legacy_txt = self.vault_dir / "secret_key.txt"
        if legacy_txt.exists():
            try:
                stored = legacy_txt.read_text(encoding="utf-8").strip()
                if stored:
                    self.save_json("secret_key.enc", {"key": stored})
                    legacy_txt.unlink()
                    return stored
            except Exception:
                pass
        new_key = secrets.token_hex(32)
        self.save_json("secret_key.enc", {"key": new_key})
        return new_key

    def load_encrypted_env(self) -> int:
        """Carga variables desde push_data/env.enc si existe (sin sobreescribir env del sistema)."""
        env_map = self.load_json("env.enc", None)
        if not isinstance(env_map, dict):
            return 0
        loaded = 0
        for k, v in env_map.items():
            if k and isinstance(v, str) and not os.environ.get(k):
                os.environ[k] = v
                loaded += 1
        return loaded

    def hash_filename(self, kind: str, rec_id: int) -> str:
        digest = hashlib.sha256(f"{kind}:{rec_id}".encode("utf-8")).hexdigest()[:24]
        return f"{digest}.bin"
