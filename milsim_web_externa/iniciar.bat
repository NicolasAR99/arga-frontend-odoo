@echo off
chcp 65001 >nul
echo ==========================================
echo   Iniciando Portal Web Externo Clan ArgA
echo ==========================================

if not exist ".env" if not exist "push_data\env.enc" (
    echo [AVISO] No se encontro ".env" ni "push_data\env.enc".
    echo Copia ".env.example" como ".env" y completa tus credenciales antes de iniciar.
    pause
    exit /b 1
)

where py >nul 2>nul
if %errorlevel%==0 (
    set PYTHON_CMD=py
) else (
    where python >nul 2>nul
    if %errorlevel%==0 (
        set PYTHON_CMD=python
    ) else (
        echo [ERROR] No se encontro Python instalado en Windows.
        echo Descargalo desde https://www.python.org/downloads/ y marca "Add Python to PATH".
        pause
        exit /b 1
    )
)

if not exist "venv" (
    echo Creando entorno virtual...
    %PYTHON_CMD% -m venv venv
)

echo Activando entorno virtual e instalando dependencias...
call venv\Scripts\activate.bat
pip install -q -r requirements.txt

echo.
echo Inicio:         http://127.0.0.1:5000/unidad
echo Misiones:       http://127.0.0.1:5000/unidad/despliegues
echo Entrenamientos: http://127.0.0.1:5000/unidad/entrenamientos
echo Estructura:     http://127.0.0.1:5000/unidad/estructura
echo Calendario:     http://127.0.0.1:5000/unidad/calendario
echo Campanas:       http://127.0.0.1:5000/unidad/campanas
echo Servidores:     http://127.0.0.1:5000/unidad/servidores
echo Presiona Ctrl+C para detenerlo.
echo.
python app.py
pause
