CLAN ARGA - PORTAL WEB EXTERNO + APP MOVIL (PWA)
================================================

REQUISITOS
----------
- Python 3.10 o superior

CONFIGURACIÓN INICIAL
--------------------------------------------------
1. Copiá el archivo ".env.example" y renombralo a ".env".
2. Completá tus variables en ".env" (URL de la instancia, base de datos, usuario, API Key y, opcionalmente, GEMINI_API_KEY).
3. Ejecutá "iniciar.bat" en Windows (o en Linux: python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt && python3 app.py).
4. eliminar el ".env" en texto plano, ejecutá:
     venv\Scripts\python.exe encriptar_env.py
   Esto guarda tus credenciales encriptadas con Fernet (AES-128 + HMAC-SHA256) en push_data/env.enc.
