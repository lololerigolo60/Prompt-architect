@echo off
chcp 65001 > nul
title Lanceur Local LLM Document Summarizer

echo ====================================================
echo   Vérification des dépendances pour l'application
echo ====================================================
echo.

where python >nul 2>nul
if %errorlevel% neq 0 (
    echo [ERREUR] Python n'est pas installé ou n'est pas ajouté au PATH.
    pause
    exit /b
)

:: Liste des modules à vérifier et installer
set "modules=customtkinter ollama pypdf docx2txt striprtf ebooklib beautifulsoup4"

for %%m in (%modules%) do (
    echo Vérification de %%m...
    python -c "import %%m" >nul 2>nul
    if %errorlevel% neq 0 (
        echo [INFO] %%m est manquant. Installation...
        python -m pip install %%m
    ) else (
        echo [OK] %%m est déjà installé.
    )
)

echo.
echo Lancement de l'application en cours...
echo ====================================================

if exist "app.py" (
    start pythonw app.py
) else (
    echo [ERREUR] Le fichier 'app.py' est introuvable.
    pause
)