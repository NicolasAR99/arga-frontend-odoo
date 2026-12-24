"""Utilidad para encriptar .env dentro de push_data/env.enc.
Una vez ejecutado, podés borrar el archivo .env en texto plano si querés:
la aplicación cargará las credenciales directamente desde la bóveda encriptada.
"""
from pathlib import Path
from dotenv import dotenv_values
from security_vault import SecurityVault, CRYPTO_AVAILABLE


def main():
    base_dir = Path(__file__).resolve().parent
    env_file = base_dir / ".env"
    if not CRYPTO_AVAILABLE:
        print("[ERROR] Falta instalar 'cryptography'. Ejecutá iniciar.bat primero.")
        return
    if not env_file.exists():
        print("[ERROR] No se encontró el archivo .env en esta carpeta.")
        return

    values = {k: v for k, v in dotenv_values(env_file).items() if k and v is not None}
    if not values:
        print("[ERROR] El archivo .env está vacío.")
        return

    vault = SecurityVault(base_dir / "push_data")
    vault.save_json("env.enc", values)
    print(f"[OK] {len(values)} variables encriptadas en push_data/env.enc.")
    print("Ahora podés eliminar .env en texto plano si deseás máxima protección.")


if __name__ == "__main__":
    main()
