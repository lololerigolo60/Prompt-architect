@echo off
setlocal enabledelayedexpansion

REM ============================================================
REM  run.bat - Lance prompt_architect.py dans un venv dedie
REM  - Cree le venv s'il n'existe pas
REM  - Verifie les dependances et les installe si besoin
REM  - Lance l'application
REM ============================================================

set "SCRIPT_DIR=%~dp0"
cd /d "%SCRIPT_DIR%"

set "VENV_DIR=%SCRIPT_DIR%venv"
set "PYTHON_EXE=%VENV_DIR%\Scripts\python.exe"
set "APP_FILE=%SCRIPT_DIR%prompt_architect_en.py"

echo ============================================
echo   Prompt Architect - Lanceur
echo ============================================
echo.

REM --- Verifie que le fichier principal existe ---
if not exist "%APP_FILE%" (
    echo [ERREUR] Fichier introuvable: %APP_FILE%
    echo Placez run.bat dans le meme dossier que prompt_architect.py
    pause
    exit /b 1
)

REM --- Verifie que Python est installe ---
where python >nul 2>&1
if errorlevel 1 (
    echo [ERREUR] Python n'est pas installe ou pas dans le PATH.
    echo Installez Python depuis https://www.python.org/downloads/
    pause
    exit /b 1
)

REM --- Cree le venv s'il n'existe pas ---
if not exist "%PYTHON_EXE%" (
    echo [INFO] Environnement virtuel introuvable, creation en cours...
    python -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo [ERREUR] Echec de la creation du venv.
        pause
        exit /b 1
    )
    echo [OK] Venv cree dans: %VENV_DIR%
) else (
    echo [OK] Venv existant detecte.
)

echo.
echo [INFO] Mise a jour de pip...
"%PYTHON_EXE%" -m pip install --upgrade pip --quiet

echo.
echo [INFO] Verification des dependances...

REM --- Liste des packages requis (nom_import:nom_pip) ---
set "PACKAGES=customtkinter:customtkinter requests:requests PIL:Pillow"

for %%P in (%PACKAGES%) do (
    for /f "tokens=1,2 delims=:" %%A in ("%%P") do (
        call :check_and_install "%%A" "%%B"
    )
)

echo.
echo [OK] Toutes les dependances sont pretes.
echo.
echo ============================================
echo   Lancement de Prompt Architect...
echo ============================================
echo.

"%PYTHON_EXE%" "%APP_FILE%"

if errorlevel 1 (
    echo.
    echo [ERREUR] L'application s'est terminee avec une erreur.
    pause
    exit /b 1
)

pause
exit /b 0

REM ============================================================
REM  Fonction: verifie un import, installe le package pip si absent
REM  %1 = nom du module a importer (ex: PIL)
REM  %2 = nom du package pip a installer (ex: Pillow)
REM ============================================================
:check_and_install
set "IMPORT_NAME=%~1"
set "PIP_NAME=%~2"

"%PYTHON_EXE%" -c "import %IMPORT_NAME%" >nul 2>&1
if errorlevel 1 (
    echo   - %PIP_NAME% manquant, installation...
    "%PYTHON_EXE%" -m pip install %PIP_NAME% --quiet
    if errorlevel 1 (
        echo   [ERREUR] Echec de l'installation de %PIP_NAME%
        pause
        exit /b 1
    ) else (
        echo   [OK] %PIP_NAME% installe.
    )
) else (
    echo   - %PIP_NAME% : OK
)
exit /b 0
