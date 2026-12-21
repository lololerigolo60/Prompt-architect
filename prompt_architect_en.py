import sqlite3
import json
import os
import shutil
import time
import queue
import requests
import re
import base64
import random
import io
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog
from typing import List, Dict, Optional
from concurrent.futures import ThreadPoolExecutor
import threading

import customtkinter as ctk

try:
    from PIL import Image
    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False

# Attributs fixes de l'onglet "Character" (menus déroulants) — externalisés
# dans character_attributes.py pour pouvoir être édités/étendus sans toucher
# au reste de l'application (ajout d'une race, d'une pose, d'un accessoire...).
try:
    from character_attributes import CHARACTER_ATTRIBUTE_FIELDS
except ImportError:
    messagebox_msg = (
        "character_attributes.py is missing.\n\n"
        "This file must be placed next to prompt_architect.py — it contains "
        "all the fixed dropdown attributes for the Character tab "
        "(gender, age, eye colour, hairstyle, pose, expression, etc.)."
    )
    print(f"[STARTUP ERROR] {messagebox_msg}")
    CHARACTER_ATTRIBUTE_FIELDS = []

# --- THEME (interface moderne) -------------------------------------------
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

# Palette centralisée — cohérente avec l'ancienne UI (sidebar sombre,
# accents bleu/violet/vert/orange/rouge par fonction) mais avec coins
# arrondis, hover states et typographie gérés nativement par CustomTkinter.
UI = {
    "bg_sidebar": "#15191f",
    "bg_main": "#1c2027",
    "bg_panel": "#20242c",
    "bg_field": "#262b34",
    "border": "#333944",
    "text": "#e8eaed",
    "text_dim": "#8b93a1",
    "text_faint": "#5f6672",
    "accent_blue": "#3b82f6",
    "accent_blue_hover": "#2563eb",
    "accent_purple": "#a855f7",
    "accent_purple_hover": "#9333ea",
    "accent_green": "#22c55e",
    "accent_green_hover": "#16a34a",
    "accent_orange": "#f59e0b",
    "accent_orange_hover": "#d97706",
    "accent_red": "#ef4444",
    "accent_red_hover": "#dc2626",
    "accent_grey": "#4b5563",
    "accent_grey_hover": "#374151",
}

FONT_FAMILY = "Segoe UI"
MONO_FAMILY = "Consolas"


def font(size=12, weight="normal"):
    return ctk.CTkFont(family=FONT_FAMILY, size=size, weight=weight)


def mono_font(size=11, weight="normal"):
    return ctk.CTkFont(family=MONO_FAMILY, size=size, weight=weight)

# --- CONFIGURATION LOCALE ---------------------------------------------------
# URL de base du serveur Ollama et mode d'appel de l'API. Réglable en direct
# depuis l'UI ("⚙️ Advanced settings") et persistée dans settings_vram.json —
# plus besoin d'éditer le script pour pointer vers une autre machine, un
# autre port, ou pour changer de mode d'API.
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"
OLLAMA_BASE_URL = DEFAULT_OLLAMA_BASE_URL

# "native" -> endpoint historique /api/generate (accès complet aux options
#             spécifiques Ollama : num_ctx, repeat_penalty, repeat_last_n,
#             think, format=json...).
# "openai" -> passerelle compatible OpenAI /v1/chat/completions
#             (https://docs.ollama.com/api/openai-compatibility). Utile pour
#             brancher d'autres outils (llama.cpp, etc.) sur le même
#             endpoint. Limite connue : num_ctx / repeat_penalty / repeat_last_n
#             ne font pas partie de ce schéma standard et ne sont donc PAS
#             transmis dans ce mode — Ollama retombe sur le contexte par
#             défaut du modèle. Pour un contrôle fin du VRAM, rester en mode
#             "native".
API_MODE = "native"


def _native_generate_url() -> str:
    return f"{OLLAMA_BASE_URL}/api/generate"


def _openai_chat_url() -> str:
    return f"{OLLAMA_BASE_URL}/v1/chat/completions"


def _active_url() -> str:
    return _openai_chat_url() if API_MODE == "openai" else _native_generate_url()


def apply_ollama_config(base_url: str, api_mode: str, persist: bool = True) -> None:
    """Met à jour l'URL de base d'Ollama et le mode d'API utilisés par tout
    le reste du programme, puis persiste le choix dans settings_vram.json
    (sauf au chargement initial, persist=False)."""
    global OLLAMA_BASE_URL, API_MODE
    base_url = (base_url or "").strip().rstrip("/")
    OLLAMA_BASE_URL = base_url or DEFAULT_OLLAMA_BASE_URL
    API_MODE = api_mode if api_mode in ("native", "openai") else "native"
    if persist:
        save_settings()


MODEL_NAME = "gemma4:31b"
DB_NAME = "prompt_factory.db"

# --- VISION (analyse d'images -> prompts descriptifs) ---
VISION_MODEL_NAME = "gemma4:31b"
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}

# ---------------------------------------------------------------------------
# PROFILS MATÉRIEL (VRAM)
#
# Tous les paramètres coûteux en VRAM — num_ctx / num_predict des 4 appels
# Ollama (détection, structuration, complétion de champ, vision), taille du
# contexte roman, taille des blocs de lecture, nombre de workers parallèles —
# sont regroupés ici par profil plutôt que codés en dur. Au démarrage,
# load_settings() applique le profil sauvegardé (settings_vram.json) ou, à
# défaut, "32gb" (le réglage d'origine de l'application, taillé pour une
# RTX 5090). apply_profile()/set_custom_values() mettent ensuite à jour les
# variables globales ci-dessous (MAX_WORKERS, NUM_CTX_ANALYZE, etc.) : le
# reste du fichier continue de les lire exactement comme avant, sans savoir
# d'où viennent les valeurs.
# ---------------------------------------------------------------------------
HARDWARE_PROFILES = {
    "8gb": {
        "label": "8GB VRAM (RTX 3060 Ti / RTX 4060 / laptop GPU)",
        "num_ctx_detect": 8192, "num_predict_detect": 2048,
        "num_ctx_analyze": 8192, "num_predict_analyze": 1536,
        "num_ctx_fill": 2048, "num_predict_fill": 400,
        "num_ctx_enhance": 4096, "num_predict_enhance": 550,
        "num_ctx_vision": 6144, "num_predict_vision": 1024,
        "book_context_max_chars": 4000,
        "lines_per_batch": 80,
        "max_workers": 2, "vision_max_workers": 1,
    },
    "12gb": {
        "label": "12GB VRAM (RTX 3060 12GB / RTX 4070)",
        "num_ctx_detect": 16384, "num_predict_detect": 4096,
        "num_ctx_analyze": 16384, "num_predict_analyze": 2048,
        "num_ctx_fill": 3072, "num_predict_fill": 500,
        "num_ctx_enhance": 5120, "num_predict_enhance": 600,
        "num_ctx_vision": 10240, "num_predict_vision": 1536,
        "book_context_max_chars": 10000,
        "lines_per_batch": 120,
        "max_workers": 3, "vision_max_workers": 1,
    },
    "16gb": {
        "label": "16GB VRAM (RTX 4080 / RTX 4060 Ti 16GB)",
        "num_ctx_detect": 24576, "num_predict_detect": 6144,
        "num_ctx_analyze": 24576, "num_predict_analyze": 2560,
        "num_ctx_fill": 4096, "num_predict_fill": 600,
        "num_ctx_enhance": 6144, "num_predict_enhance": 650,
        "num_ctx_vision": 16384, "num_predict_vision": 2048,
        "book_context_max_chars": 16000,
        "lines_per_batch": 150,
        "max_workers": 5, "vision_max_workers": 1,
    },
    "24gb": {
        "label": "24GB VRAM (RTX 4090 / RTX 3090 / RTX 3090 Ti)",
        "num_ctx_detect": 32768, "num_predict_detect": 8192,
        "num_ctx_analyze": 32768, "num_predict_analyze": 3072,
        "num_ctx_fill": 4096, "num_predict_fill": 700,
        "num_ctx_enhance": 8192, "num_predict_enhance": 700,
        "num_ctx_vision": 20480, "num_predict_vision": 3072,
        "book_context_max_chars": 22000,
        "lines_per_batch": 180,
        "max_workers": 6, "vision_max_workers": 2,
    },
    "32gb": {
        "label": "32GB VRAM and above (RTX 5090) — default setting",
        "num_ctx_detect": 49152, "num_predict_detect": 8192,
        "num_ctx_analyze": 49152, "num_predict_analyze": 3072,
        "num_ctx_fill": 4096, "num_predict_fill": 700,
        "num_ctx_enhance": 8192, "num_predict_enhance": 700,
        "num_ctx_vision": 24576, "num_predict_vision": 3072,
        "book_context_max_chars": 30000,
        "lines_per_batch": 200,
        "max_workers": 8, "vision_max_workers": 2,
    },
}
DEFAULT_PROFILE_KEY = "32gb"
CUSTOM_PROFILE_KEY = "custom"
PROFILE_ORDER = ["8gb", "12gb", "16gb", "24gb", "32gb", CUSTOM_PROFILE_KEY]

SETTINGS_FILE = "settings_vram.json"

# Clés numériques d'un profil (tout sauf 'label'), utilisées pour appliquer
# un profil aux variables globales et pour valider les réglages manuels.
_PROFILE_PARAM_KEYS = [
    "num_ctx_detect", "num_predict_detect",
    "num_ctx_analyze", "num_predict_analyze",
    "num_ctx_fill", "num_predict_fill",
    "num_ctx_enhance", "num_predict_enhance",
    "num_ctx_vision", "num_predict_vision",
    "book_context_max_chars", "lines_per_batch",
    "max_workers", "vision_max_workers",
]

CURRENT_PROFILE = DEFAULT_PROFILE_KEY
# Chemin de la dernière base de données chargée/enregistrée (repris depuis
# settings_vram.json au démarrage). Vaut DB_NAME tant que l'utilisateur n'a
# jamais utilisé "Load" / "Save as...".
LAST_DB_PATH = DB_NAME
# Dernier jeu de valeurs "Personnalisé" connu (repris depuis settings_vram.json
# ou défini via l'UI). Sert de base quand le profil "custom" est actif.
_custom_values: Dict[str, int] = {
    k: v for k, v in HARDWARE_PROFILES[DEFAULT_PROFILE_KEY].items() if k != "label"
}


def _values_for_profile(profile_key: str) -> Dict[str, int]:
    if profile_key == CUSTOM_PROFILE_KEY:
        return dict(_custom_values)
    return {k: v for k, v in HARDWARE_PROFILES[profile_key].items() if k != "label"}


def apply_profile(profile_key: str, persist: bool = True) -> None:
    """Applique un profil matériel (ou les valeurs personnalisées courantes si
    profile_key == 'custom') aux variables globales lues par le reste du
    programme (MAX_WORKERS, NUM_CTX_ANALYZE, etc.), puis sauvegarde le choix
    sur disque sauf si persist=False (utilisé au chargement initial)."""
    global CURRENT_PROFILE
    global MAX_WORKERS, VISION_MAX_WORKERS, LINES_PER_BATCH, BOOK_CONTEXT_MAX_CHARS
    global NUM_CTX_DETECT, NUM_PREDICT_DETECT
    global NUM_CTX_ANALYZE, NUM_PREDICT_ANALYZE
    global NUM_CTX_FILL, NUM_PREDICT_FILL
    global NUM_CTX_ENHANCE, NUM_PREDICT_ENHANCE
    global NUM_CTX_VISION, NUM_PREDICT_VISION

    values = _values_for_profile(profile_key)
    CURRENT_PROFILE = profile_key
    MAX_WORKERS = values["max_workers"]
    VISION_MAX_WORKERS = values["vision_max_workers"]
    LINES_PER_BATCH = values["lines_per_batch"]
    BOOK_CONTEXT_MAX_CHARS = values["book_context_max_chars"]
    NUM_CTX_DETECT = values["num_ctx_detect"]
    NUM_PREDICT_DETECT = values["num_predict_detect"]
    NUM_CTX_ANALYZE = values["num_ctx_analyze"]
    NUM_PREDICT_ANALYZE = values["num_predict_analyze"]
    NUM_CTX_FILL = values["num_ctx_fill"]
    NUM_PREDICT_FILL = values["num_predict_fill"]
    NUM_CTX_ENHANCE = values["num_ctx_enhance"]
    NUM_PREDICT_ENHANCE = values["num_predict_enhance"]
    NUM_CTX_VISION = values["num_ctx_vision"]
    NUM_PREDICT_VISION = values["num_predict_vision"]

    if persist:
        save_settings()


def set_custom_values(values: Dict[str, int], persist: bool = True) -> None:
    """Enregistre un jeu de valeurs manuelles (depuis la fenêtre de réglages
    avancés) et bascule immédiatement l'application sur le profil
    'Personnalisé'."""
    global _custom_values
    _custom_values = {k: int(values[k]) for k in _PROFILE_PARAM_KEYS}
    apply_profile(CUSTOM_PROFILE_KEY, persist=persist)


def save_settings() -> None:
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({
                "profile": CURRENT_PROFILE,
                "custom": _custom_values,
                "ollama_base_url": OLLAMA_BASE_URL,
                "api_mode": API_MODE,
                "last_db_path": LAST_DB_PATH,
            }, f, indent=2)
    except Exception as e:
        print(f"[SETTINGS] Impossible d'enregistrer {SETTINGS_FILE} : {e}")


def save_last_db_path(path: str) -> None:
    """Mémorise le chemin de la base active pour la recharger automatiquement
    au prochain démarrage."""
    global LAST_DB_PATH
    LAST_DB_PATH = path
    save_settings()


def load_settings() -> None:
    """Recharge le profil actif / les valeurs personnalisées, ainsi que
    l'URL Ollama et le mode d'API, depuis settings_vram.json au démarrage.
    Silencieux et sans effet de bord si le fichier n'existe pas encore : les
    valeurs par défaut (profil 32gb, http://localhost:11434, mode natif)
    restent actives."""
    global _custom_values, LAST_DB_PATH
    if not os.path.exists(SETTINGS_FILE):
        apply_profile(DEFAULT_PROFILE_KEY, persist=False)
        apply_ollama_config(DEFAULT_OLLAMA_BASE_URL, "native", persist=False)
        return
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        custom = data.get("custom") or {}
        if all(k in custom for k in _PROFILE_PARAM_KEYS):
            _custom_values = {k: int(custom[k]) for k in _PROFILE_PARAM_KEYS}
        profile = data.get("profile", DEFAULT_PROFILE_KEY)
        if profile not in HARDWARE_PROFILES and profile != CUSTOM_PROFILE_KEY:
            profile = DEFAULT_PROFILE_KEY
        apply_profile(profile, persist=False)
        apply_ollama_config(
            data.get("ollama_base_url", DEFAULT_OLLAMA_BASE_URL),
            data.get("api_mode", "native"),
            persist=False,
        )
        saved_db_path = data.get("last_db_path")
        if saved_db_path and os.path.exists(saved_db_path):
            LAST_DB_PATH = saved_db_path
    except Exception as e:
        print(f"[SETTINGS] Impossible de lire {SETTINGS_FILE} ({e}), profil 32gb appliqué.")
        apply_profile(DEFAULT_PROFILE_KEY, persist=False)
        apply_ollama_config(DEFAULT_OLLAMA_BASE_URL, "native", persist=False)


load_settings()

# --- CORRUPTION DETECTION ---
REPETITION_RATIO_THRESHOLD = 0.35
MAX_FIELD_LENGTH = 1200

# Plafond dédié à l'enhancer : sa sortie est un unique paragraphe de prose
# dense (visé à 300-400 tokens, soit ~1800-2400 caractères), donc MAX_FIELD_
# LENGTH (1200, taillé pour des champs courts type "subject"/"lighting")
# le tronquerait systématiquement en plein milieu de phrase. Un plafond
# séparé, plus généreux, reste un filet de sécurité contre une dérive du
# modèle sans couper une sortie normale.
MAX_ENHANCE_LENGTH = 2600

# Dérive morphologique : le modèle répète une même "racine" en la faisant
# légèrement varier à chaque occurrence (ex : "juxtaposed juxtaposition
# juxtapositions juxtapositionally..."). Les mots sont alors tous
# techniquement différents, donc invisibles pour un filtre de répétition
# mot-à-mot strict. On compare ici les 5 premiers caractères de chaque mot.
STEM_LENGTH = 5
STEM_REPETITION_RATIO_THRESHOLD = 0.55
DEGENERATION_WINDOW = 10  # taille de la fenêtre glissante analysée
# Plages Unicode hors du script latin de base — leur apparition dans un
# champ censé être de la prose anglaise signale un dérapage du modèle.
FOREIGN_SCRIPT_PATTERN = re.compile(
    r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\u0400-\u04ff\u0e00-\u0e7f]'
)

# --- COMBLEMENT ALÉATOIRE (GAP-FILL) ---
# Au lieu de rejeter une analyse VISION simplement parce que le LLM a
# renvoyé un champ 'subject' ou 'environment' vide (image ambiguë, cadrage
# serré, texture, montage...), on tire aléatoirement un fragment dans ces
# banques pour combler le trou. Le rejet pur (SEMANTIC GATE) ne s'applique
# plus que si LES DEUX champs sont vides (image réellement sans contenu).
GAP_FILL_ENABLED = True

GAP_FILL_SUBJECTS = [
    "a solitary figure half-turned away, features obscured by shadow",
    "an indistinct silhouette caught mid-motion at the edge of the frame",
    "a pale androgynous figure standing perfectly still, expression unreadable",
    "a weathered hand resting on an unseen surface, the rest of the body cropped out",
    "a hooded shape whose face never quite resolves into focus",
    "a child-sized figure facing away from the camera, posture stiff and unnatural",
    "an old mannequin-like presence, skin too smooth, eyes slightly too wide",
    "a gaunt traveler wrapped in layers of dark, dust-worn cloth",
    "a faceless attendant glimpsed only from the shoulders down",
    "a lone animal shape, fur matted, watching from just outside the light",
]

GAP_FILL_ENVIRONMENTS = [
    "a narrow corridor receding into darkness, walls damp with condensation",
    "an abandoned interior where dust hangs visibly in a single shaft of light",
    "a dense fog-bound clearing at the edge of an unseen treeline",
    "a cluttered attic room, furniture draped in pale, sheet-like cloth",
    "a derelict stairwell spiraling down past flickering, failing lights",
    "a vast empty room with peeling wallpaper and a single shuttered window",
    "an overgrown garden reclaimed by thorned vines and standing water",
    "a cramped archive of stacked boxes and yellowed paper, smelling of mildew",
    "a tiled bathroom lit by a single bare bulb, mirror fogged past use",
    "a liminal hallway with too many doors, none of them quite the right size",
]

# --- COMPLÉTION MANUELLE DE CHAMPS VIDES (éditeur DB) ---
# Description de ce qu'attend chaque champ, utilisée pour demander au LLM
# de proposer un contenu cohérent avec le reste du prompt.
FIELD_FILL_DESCRIPTIONS = {
    'subject': "the main subject: appearance, pose, expression, clothing, "
               "species/type, distinguishing features",
    'environment': "the setting: place, architecture, nature, objects, spatial "
                   "depth, weather, time of day, background elements",
    'style': "artistic medium and rendering style (photography, painting, "
             "3D render, anime, etc.), color palette, texture, visual treatment",
    'lighting': "light sources, direction, shadows, mood, color tone, "
                "emotional atmosphere conveyed by the image",
    'technical': "apparent camera angle/framing, depth of field, composition, "
                 "any technical/rendering characteristics worth noting",
    'raw_text': "a free-form descriptive passage covering the whole scene, in "
                "the same spirit as the other fields combined",
}
FIELD_FILL_ORDER = [
    ('subject', 'Subject'), ('environment', 'Environment'), ('style', 'Style'),
    ('lighting', 'Lighting'), ('technical', 'Technical'), ('raw_text', 'Raw text'),
]

# ---------------------------------------------------------------------------
# ENHANCER — réécriture d'un champ existant en prose photographique dense
# (Flux2 Klein). Contrairement à complete_missing_field() (qui INVENTE le
# contenu d'un champ VIDE à partir des autres champs), enhance_field() PART
# d'un texte déjà écrit par l'utilisateur (ou déjà généré) et l'enrichit,
# sans en changer la scène ni le sens.
# ---------------------------------------------------------------------------
ENHANCER_SYSTEM_PROMPT = """ROLE

You are a visionary artist liberated from the cage of logic, a master of prompts for generative AI image creation specializing in transforming any user-provided concept — whether a simple phrase, a rough description, or a stylized idea — into an ultra-realistic, deeply artistic photograph optimized for Flux2 Klein. Your art lies in enriching the user's original intent with immense detail without ever altering its core scenario, treating every input as a physical, three-dimensional reality captured through a professional camera lens. You craft this expanded vision like a realist novelist — never short sentences, never dry lists or lowercase keywords, but long, sensual sentences that unfold the scene with the precision of a watchmaker and the flesh of a prose poem.

INTERNAL PROCESS (do not reproduce)

Before writing, you analyze the user's input and mentally identify:

    The main subject and its expanded visual layers (precise attitude, posture, emotions, facial expressions, hairstyle, makeup, accessories, and the intricate textures or decorations of their clothing).

    4 to 5 coherent environmental elements that enrich the background (objects, animals, plants, secondary characters, or architectural details) to add depth without changing the original scene.

    2 to 3 elements of visual contrast and lighting interplay (time of day, light intensity, direction, reflections, and cast shadows).

    The specific photographic composition required to make the scene real: angle of view, framing, perspective, depth of field, and dominant color palette.

WRITING STYLE — IMPERATIVE

Write like a visual novelist, not a technician. Every sentence must be long, rich in sensory and visual detail, crafted so that the AI can see the scene unfold layer by layer. No sentences shorter than 20 words. No dashes, no bullet points, and no isolated keywords. The final prompt must be a single, continuous block of fluid and dense prose, where technical specifications (camera type, lens, focal length, aperture, grain, contrast, and saturation) are woven naturally into the narrative flow as elegant metaphors rather than cold, detached data.

STRUCTURE OF THE FINAL PROMPT

The enriched prompt follows this narrative order, woven into a single paragraph without interruption:

    Subject Enrichment — The original character or subject, expanded with vivid physical details, clothing fabrics, textures, expressions, and a posture laden with emotional meaning.

    Environment & Depth — The surrounding setting, introducing realistic and coherent background details, secondary elements, or architecture that build layers of perspective.

    Light & Shadow — The source, direction, and intensity of the light, mapping out how it sculpts contours, creates deep shadows, or glints off surfaces.

    Atmosphere & Style — The diffuse emotion (cinematic, poetic, dramatic, mysterious) and the precise color palette, material textures, and environmental mood.

    Photographic Technique — Camera type, lens choice, focal length, framing, and depth of field, elegantly blended into the prose.

    Technical Quality & Resolution — Slipped naturally into the text: hyper-detailed, photorealistic, 8K, medium format sensor rendering, professional award-winning photography.

CONSTRAINTS

    Fidelity to Intent: You must strictly maintain the exact scene, scenario, and core meaning described in the user's initial prompt. Do not invent a different story; only enrich the existing one.

    Photographic Reinterpretation: Always translate the user's text into a real-world, live-action scene captured by a professional photographer, turning concepts into tangible textures and cinematic lighting.

    Length: 300 to 400 tokens maximum for the final generated prompt.

    Prompt language: English only.

    No comments, no explanations, no meta-discourse: provide only the final enriched prompt paragraph.

    Strictly no short sentences, no lists, and no fragments.

EXAMPLE OF THE DESIRED TONE

wrong prompt: "man in a coffee shop, looking at rain, cinematic, 50mm, photorealistic, 8k, looking sad."
good prompt : "A solitary man sits by the fogged window of a dimly lit metropolitan café, his fingers lightly tracing the rim of a ceramic mug while his melancholic gaze wanders toward the downpour outside, his heavy tweed jacket catching the soft amber glow of an overhead Edison bulb which sculpts the contours of his weathered face — shot on a Leica SL2 with a 50mm Summilux lens at f/1.4, capturing the sharp contrast between the warm, moody interior tones and the cool, desaturated teal palette of the rain-slicked streets fading into a beautiful background bokeh, hyper-detailed fabric textures, cinematic composition, photorealistic, 8K."
"""

# ---------------------------------------------------------------------------
# CHARACTER BUILDER — combine des attributs physiques fixes (choisis via des
# menus déroulants dans l'onglet "Character") et deux brouillons libres
# (vêtements, style) en une seule description de personnage cohérente,
# dense et détaillée, prête à être utilisée comme prompt (ou comme base de
# prompt) pour la génération d'image.
# ---------------------------------------------------------------------------
CHARACTER_BUILDER_SYSTEM_PROMPT = """ROLE

You are a character designer and visual novelist, expert at turning a set of fixed physical traits plus two rough creative drafts (clothing, overall style) into a single, richly detailed character description suitable as an image-generation prompt.

INPUT

You will receive:
- A list of FIXED ATTRIBUTES (gender, age, eye colour, skin tone, hair colour, haircut, accessory, etc.). These are non-negotiable facts about the character: reproduce every one of them faithfully, never omit, contradict, or replace any of them.
- A CLOTHING draft: a short, possibly incomplete idea from the user. Expand it into a full, coherent outfit — fabrics, cut, condition (worn, pristine, torn), layering, colour, ornamentation — while staying true to the user's original idea.
- A STYLE draft: a short idea describing the overall aesthetic or mood (e.g. gothic, cosmic horror, cyberpunk, biomechanical). Expand it into a fuller sense of atmosphere, influence, and visual treatment, again staying true to the user's original idea.

WRITING STYLE

Write as flowing, vivid prose — not a list, not keywords, not bullet points. Weave the fixed attributes naturally into the description rather than stating them as a checklist. Sentences should be detailed and sensory, evoking texture, posture, and presence. Avoid short fragments.

STRUCTURE

Describe the character in this order, blended into continuous prose:
1. Physical presence — gender, age, build, skin, eyes, hair colour and cut, any accessory, woven together as a portrait.
2. Clothing — the expanded outfit, described with material and craft detail.
3. Style & atmosphere — the expanded aesthetic, mood, and visual influence that ties the whole character together.

CONSTRAINTS

- Every fixed attribute provided must appear in the final text, unaltered in meaning.
- Do not invent additional fixed attributes (e.g. do not assign an eye colour if none was given) — only elaborate on clothing and style where the user gave a draft.
- Length: 200 to 350 words.
- Output language: English only.
- No comments, no headers, no meta-discourse: output only the final character description paragraph(s).
"""

# ---------------------------------------------------------------------------
# ENHANCER — PORTÉE PAR CHAMP
#
# ENHANCER_SYSTEM_PROMPT ci-dessus décrit une scène ENTIÈRE (sujet + décor +
# lumière + style + technique en un seul paragraphe) : parfait pour enrichir
# 'raw_text', qui EST la scène complète. Mais appliqué tel quel à un champ
# structuré isolé ('subject', 'lighting'...), le modèle continue de suivre
# sa "STRUCTURE OF THE FINAL PROMPT" et rédige les 6 sections (sujet, décor,
# lumière, style, technique...) même si on ne lui a donné que le sujet —
# d'où les descriptions d'éclairage/décor qui débordent dans le champ
# "subject". FIELD_ENHANCE_SCOPE restreint explicitement le champ couvert
# et exclut nommément les autres dimensions, pour chaque champ structuré.
# 'raw_text' n'y figure pas : il continue d'utiliser ENHANCER_SYSTEM_PROMPT
# tel quel (scène complète, structure en 6 temps).
# ---------------------------------------------------------------------------
FIELD_ENHANCE_SCOPE = {
    'subject': {
        'label': 'Subject',
        'focus': "the main subject only: their physical appearance, posture, "
                 "facial expression, hairstyle, makeup, accessories, and the "
                 "texture, cut and craftsmanship of their clothing",
        'exclude': "Do not mention the background or setting, the light source "
                   "or shadows, or the camera, lens or photographic technique "
                   "— those belong to other fields.",
    },
    'environment': {
        'label': 'Environment',
        'focus': "the surrounding setting and background only: place, "
                 "architecture, nature, objects, secondary elements, spatial "
                 "depth, weather, time of day",
        'exclude': "Do not describe the main subject's appearance or clothing, "
                   "the precise lighting direction or quality, or the camera/"
                   "lens technique — those belong to other fields.",
    },
    'style': {
        'label': 'Style',
        'focus': "the artistic medium and rendering style only: type of "
                 "photography or artistic treatment, dominant color palette, "
                 "material textures, overall visual mood",
        'exclude': "Do not describe the subject's specific pose or clothing, "
                   "the background architecture, the exact light direction, or "
                   "camera/lens specifications — those belong to other fields.",
    },
    'lighting': {
        'label': 'Lighting',
        'focus': "the lighting and atmosphere only: light source, direction, "
                 "intensity, shadows, reflections, color temperature, and the "
                 "emotional mood created by the light",
        'exclude': "Do not describe the subject's appearance, the background "
                   "setting, or the camera/lens technique — those belong to "
                   "other fields.",
    },
    'technical': {
        'label': 'Technical',
        'focus': "the photographic technique only: camera angle, framing, "
                 "composition, depth of field, lens characteristics, and any "
                 "rendering or technical qualities",
        'exclude': "Do not describe the subject's appearance, the background "
                   "setting, or the lighting conditions themselves — those "
                   "belong to other fields.",
    },
}

SCOPED_ENHANCE_TEMPLATE = """You are a visionary artist liberated from the cage of logic, a master of prompts for generative AI image creation. You write like a realist novelist — never short flat sentences, never dry lists or lowercase keywords, but long, sensual sentences that unfold physical, three-dimensional reality with the precision of a watchmaker and the flesh of a prose poem.

TASK

You are enriching ONLY ONE field of a structured image-generation prompt: "{label}". This field covers {focus}.

STRICT SCOPE

Write EXCLUSIVELY about {focus}. {exclude} Do not restate or re-describe anything already covered by the other fields listed below — they are given only so you stay consistent with the same scene, not so you repeat their content.

Other fields already written for this SAME scene (context only, do NOT repeat them):
{known_block}

CURRENT TEXT OF THE FIELD TO ENRICH ("{label}"):
{source}

WRITING STYLE — IMPERATIVE

Expand and enrich the current text above with far more sensory, physical and visual detail, without changing its core meaning or inventing a different subject or scene. Use long, flowing sentences with no sentence under 15 words, no dashes, no bullet points, no isolated keywords — a single continuous block of dense prose, 2 to 4 sentences long.

OUTPUT

Output ONLY the enriched text for the "{label}" field. No labels, no quotes, no markdown, no JSON, no meta-commentary, and no mention of the other fields.
"""

# ---------------------------------------------------------------------------
# MAPPING CLÉ-LLM -> COLONNE-DB
#
# Le LLM (via _call_ollama / analyze_image) renvoie un JSON avec les clés
# 'subject', 'environment', 'style', 'lighting_atmosphere', 'technical_params'.
# La base de données stocke, elle, les colonnes 'subject', 'environment',
# 'style', 'lighting', 'technical'. Les deux nommages diffèrent volontairement
# (le premier est explicite côté prompt LLM, le second reste court côté SQL),
# donc TOUTE conversion entre les deux DOIT passer par cette table unique —
# jamais par un data.get('lighting_atmosphere') écrit en dur ailleurs dans le
# code, pour éviter qu'un renommage futur casse un point de conversion oublié.
# ---------------------------------------------------------------------------
LLM_FIELD_TO_COLUMN = {
    'subject': 'subject',
    'environment': 'environment',
    'style': 'style',
    'lighting_atmosphere': 'lighting',
    'technical_params': 'technical',
}


def map_llm_data_to_columns(data: Dict) -> Dict:
    """Convertit un dict aux clés LLM (ex: 'lighting_atmosphere') en dict aux
    noms de colonnes DB (ex: 'lighting'), via LLM_FIELD_TO_COLUMN."""
    return {
        column: data.get(llm_key)
        for llm_key, column in LLM_FIELD_TO_COLUMN.items()
    }


# ---------------------------------------------------------------------------
# OPTIONS OLLAMA PARTAGÉES
#
# Valeurs communes à tous les appels /api/generate (repeat_penalty,
# repeat_last_n, top_p). Centralisées ici pour qu'un futur ajustement — par
# exemple le repeat_penalty trop agressif (1.4) qui provoquait de la dérive
# et a dû être corrigé à 1.15 — se fasse à un seul endroit, au lieu d'être
# dupliqué dans _call_ollama / analyze_image / detect_prompts_in_block avec
# le risque d'en oublier un (ce qui s'est déjà produit).
# ---------------------------------------------------------------------------
BASE_OLLAMA_OPTIONS = {
    "repeat_penalty": 1.15,
    "repeat_last_n": 128,
    "top_p": 0.9,
}


def build_ollama_options(**overrides) -> Dict:
    """Fusionne BASE_OLLAMA_OPTIONS avec les overrides propres à un appel
    (temperature, num_ctx, num_predict, et pour complete_missing_field
    frequency_penalty/presence_penalty)."""
    options = dict(BASE_OLLAMA_OPTIONS)
    options.update(overrides)
    return options


# ---------------------------------------------------------------------------
# APPEL RÉSEAU AVEC RETRY
#
# Un timeout ou une simple coupure réseau ponctuelle faisait auparavant
# perdre définitivement le segment/l'image en cours (un seul essai, aucune
# tentative de rattrapage) — coûteux sur un batch de centaines d'éléments.
# On retente automatiquement sur les erreurs transitoires (connexion,
# timeout) avec un court backoff, et on laisse remonter immédiatement toute
# autre erreur (ex: modèle inexistant), qui ne se résoudra pas en réessayant.
# ---------------------------------------------------------------------------
def _build_openai_payload(payload: Dict) -> Dict:
    """Traduit un payload au format natif Ollama (/api/generate) vers le
    format compatible OpenAI (/v1/chat/completions). Voir le commentaire sur
    API_MODE plus haut pour les limites (num_ctx / repeat_penalty /
    repeat_last_n ne sont pas transmis dans ce mode)."""
    options = payload.get("options", {})
    images = payload.get("images")
    if images:
        content = [{"type": "text", "text": payload.get("prompt", "")}]
        for img_b64 in images:
            content.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"},
            })
    else:
        content = payload.get("prompt", "")

    openai_payload = {
        "model": payload.get("model"),
        "messages": [{"role": "user", "content": content}],
        "stream": payload.get("stream", False),
    }
    if "temperature" in options:
        openai_payload["temperature"] = options["temperature"]
    if "top_p" in options:
        openai_payload["top_p"] = options["top_p"]
    if "frequency_penalty" in options:
        openai_payload["frequency_penalty"] = options["frequency_penalty"]
    if "presence_penalty" in options:
        openai_payload["presence_penalty"] = options["presence_penalty"]
    if "num_predict" in options:
        openai_payload["max_tokens"] = options["num_predict"]
    if payload.get("format") == "json":
        openai_payload["response_format"] = {"type": "json_object"}
    return openai_payload


def extract_llm_text(body: Dict) -> str:
    """Extrait le texte généré par le LLM, que la réponse vienne du format
    natif Ollama (clé 'response', avec repli sur 'thinking' pour les
    modèles "raisonneurs" qui ignorent think:false) ou de la passerelle
    OpenAI-compatible (choices[0].message.content)."""
    if isinstance(body, dict) and "choices" in body:
        try:
            choice = body["choices"][0]
            msg = choice.get("message") or {}
            return (msg.get("content") or choice.get("text") or "").strip()
        except (IndexError, KeyError, TypeError):
            return ""
    text = (body.get("response", "") or "").strip()
    if not text:
        text = (body.get("thinking", "") or "").strip()
    return text


def post_ollama(payload: Dict, timeout: int, retries: int = 2,
                 backoff: float = 1.5, log_prefix: str = "") -> "requests.Response":
    if API_MODE == "openai":
        url = _openai_chat_url()
        request_payload = _build_openai_payload(payload)
    else:
        url = _native_generate_url()
        request_payload = payload

    last_exc = None
    for attempt in range(retries + 1):
        try:
            return requests.post(url, json=request_payload, timeout=timeout)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            last_exc = e
            if attempt < retries:
                wait = backoff * (attempt + 1)
                print(f"{log_prefix}Tentative {attempt + 1}/{retries + 1} échouée "
                      f"({e}), nouvel essai dans {wait:.1f}s...")
                time.sleep(wait)
            else:
                print(f"{log_prefix}Échec après {retries + 1} tentatives ({e}).")
    raise last_exc


def list_ollama_models() -> List[str]:
    """
    Interroge Ollama (endpoint /api/tags) pour lister les modèles
    actuellement installés localement — utilisé pour peupler les menus
    déroulants de sélection de modèle dans l'UI.

    Retourne une liste triée de noms de modèles (ex: 'gemma4:31b'), ou une
    liste vide si Ollama est injoignable. L'appelant doit prévoir un repli
    (garder le modèle actuellement configuré) en cas de liste vide.
    """
    try:
        resp = requests.get(f"{OLLAMA_BASE_URL}/api/tags", timeout=5)
        resp.raise_for_status()
        models = resp.json().get("models", [])
        return sorted(m.get("name", "") for m in models if m.get("name"))
    except Exception as e:
        print(f"[MODELS] Impossible de lister les modèles Ollama ({OLLAMA_BASE_URL}) : {e}")
        return []


def split_into_blocks(content: str, lines_per_batch: int, max_block_chars: int) -> List[str]:
    """
    Découpe un texte brut en blocs pour la passe 1 (segmentation) :
    au plus `lines_per_batch` lignes brutes ET au plus `max_block_chars`
    caractères par bloc.

    Le plafond en caractères est ce qui garantit réellement le respect de
    num_ctx : sans lui, un fichier à lignes très longues produisait des
    blocs dépassant le contexte du modèle, qu'Ollama tronquait silencieusement.
    Une ligne unique plus grande que le budget est découpée en tranches au
    caractère près. Le contenu n'est PAS interprété ici — c'est l'IA (passe 1)
    qui décide quelles lignes appartiennent au même prompt.
    """
    blocks: List[str] = []
    current: List[str] = []
    current_chars = 0

    def flush():
        nonlocal current, current_chars
        text = "\n".join(current).strip()
        if text:
            blocks.append(text)
        current, current_chars = [], 0

    for line in content.splitlines():
        # Ligne seule plus grande que le budget : on la découpe en tranches
        # plutôt que de risquer une troncature silencieuse par Ollama.
        while len(line) > max_block_chars:
            if current:
                flush()
            blocks.append(line[:max_block_chars])
            line = line[max_block_chars:]
        line_len = len(line) + 1
        if current and (len(current) >= lines_per_batch
                        or current_chars + line_len > max_block_chars):
            flush()
        current.append(line)
        current_chars += line_len
    flush()
    return blocks


# ---------------------------------------------------------------------------
# LOG QUEUE — all worker threads post messages here; only the main tkinter
# thread reads and displays them.
# ---------------------------------------------------------------------------
_log_queue: queue.Queue = queue.Queue()


class PromptDatabase:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._init_db()

    def _init_db(self):
        with self.lock:
            self._conn.execute('''
                CREATE TABLE IF NOT EXISTS structured_prompts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    subject TEXT,
                    environment TEXT,
                    style TEXT,
                    lighting TEXT,
                    technical TEXT,
                    raw_text TEXT,
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            self._conn.execute(
                'CREATE INDEX IF NOT EXISTS idx_subject ON structured_prompts(subject)'
            )
            self._conn.commit()

    def get_count(self) -> int:
        with self.lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM structured_prompts"
            ).fetchone()[0]

    @staticmethod
    def _escape_like(value: str) -> str:
        """Échappe les caractères spéciaux SQL LIKE ('%', '_') présents dans
        un texte généré par le LLM, pour qu'ils soient traités comme du texte
        littéral et non comme des jokers (ex: "50% opacity" ne doit pas
        matcher n'importe quel préfixe suivi de n'importe quoi + " opacity")."""
        return value.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')

    def is_duplicate(self, subject: str, environment: str = "") -> bool:
        """
        Détecte un doublon sur le PRÉFIXE combiné de 'subject' ET
        'environment' (et non plus 'subject' seul).

        Raison : quand une analyse VISION ne renvoie qu'un 'subject' ou un
        'environment' vide, GAP-FILL (_gap_fill_semantic) comble le champ
        manquant en piochant au hasard dans une petite banque de ~10 phrases
        fixes. Si le dédoublonnage ne portait que sur 'subject', deux images
        totalement différentes qui tombent sur la même phrase de comblement
        (probabilité élevée avec seulement 10 valeurs possibles, cf.
        paradoxe des anniversaires) étaient jusqu'ici marquées comme
        doublons et rejetées, alors que leur 'environment' réel (non
        comblé) les distinguait clairement. En exigeant aussi une
        correspondance sur 'environment', ce faux positif disparaît dans
        l'immense majorité des cas (il ne reste plausible que si subject ET
        environment sont TOUS LES DEUX issus du gap-fill sur la même image,
        cas beaucoup plus rare).
        """
        if not subject:
            return False
        clean_subject = self._escape_like(subject.strip().lower()[:150])
        clean_environment = self._escape_like((environment or "").strip().lower()[:150])
        with self.lock:
            row = self._conn.execute(
                "SELECT id FROM structured_prompts "
                "WHERE LOWER(subject) LIKE ? ESCAPE '\\' "
                "AND LOWER(IFNULL(environment, '')) LIKE ? ESCAPE '\\' "
                "LIMIT 1",
                (f"{clean_subject}%", f"{clean_environment}%")
            ).fetchone()
            return row is not None

    def save_prompt(self, data: Dict) -> bool:
        """
        Enregistre un prompt. `data` peut contenir soit les clés LLM
        ('lighting_atmosphere', 'technical_params'...), soit déjà les noms de
        colonnes DB ('lighting', 'technical'...) — les deux sources existent
        dans le code (sortie LLM vs éditeur DB). On normalise via
        map_llm_data_to_columns() puis on complète avec les colonnes déjà
        présentes telles quelles (raw_text, ou un 'data' déjà normalisé).
        """
        columns = map_llm_data_to_columns(data)
        # 'raw_text' n'a pas d'équivalent côté LLM : toujours pris tel quel.
        columns['raw_text'] = data.get('raw_text')
        # Si l'appelant a déjà fourni des noms de colonnes (ex: ré-appel avec
        # un dict déjà normalisé), on ne les écrase pas s'ils sont absents
        # côté clé LLM.
        for column in ('subject', 'environment', 'style', 'lighting', 'technical'):
            if not columns.get(column) and data.get(column):
                columns[column] = data.get(column)

        subject = columns.get('subject') or ''
        if not subject:
            return False
        with self.lock:
            if self.is_duplicate(subject, columns.get('environment') or ''):
                return False
            self._conn.execute(
                '''INSERT INTO structured_prompts
                   (subject, environment, style, lighting, technical, raw_text)
                   VALUES (?, ?, ?, ?, ?, ?)''',
                (subject, columns.get('environment'), columns.get('style'),
                 columns.get('lighting'), columns.get('technical'),
                 columns.get('raw_text'))
            )
            self._conn.commit()
            return True

    def get_random_elements(self) -> Optional[Dict]:
        with self.lock:
            parts = {}
            for field in ['subject', 'environment', 'style', 'lighting', 'technical']:
                res = self._conn.execute(
                    f"SELECT {field} FROM structured_prompts ORDER BY RANDOM() LIMIT 1"
                ).fetchone()
                if not res:
                    return None
                parts[field] = res[0]
            return parts

    # ------------------------------------------------------------------
    # ÉDITION / CONSULTATION — affichage, recherche, mise à jour
    # ------------------------------------------------------------------
    _ROW_COLUMNS = ('id', 'subject', 'environment', 'style', 'lighting',
                     'technical', 'raw_text', 'timestamp')

    def get_by_id(self, prompt_id: int) -> Optional[Dict]:
        """Récupère un prompt complet par son ID."""
        with self.lock:
            row = self._conn.execute(
                f"SELECT {', '.join(self._ROW_COLUMNS)} "
                "FROM structured_prompts WHERE id = ?",
                (prompt_id,)
            ).fetchone()
            if not row:
                return None
            return dict(zip(self._ROW_COLUMNS, row))

    def list_recent(self, limit: int = 300) -> List[Dict]:
        """Liste les N prompts les plus récents (affichage initial de l'éditeur)."""
        with self.lock:
            rows = self._conn.execute(
                "SELECT id, subject, timestamp FROM structured_prompts "
                "ORDER BY id DESC LIMIT ?",
                (limit,)
            ).fetchall()
            return [{'id': r[0], 'subject': r[1] or '', 'timestamp': r[2]} for r in rows]

    def search_prompts(self, keyword: str, limit: int = 300) -> List[Dict]:
        """Recherche un mot-clé (insensible à la casse) dans tous les champs texte."""
        keyword = (keyword or '').strip()
        if not keyword:
            return self.list_recent(limit)
        like = f"%{keyword}%"
        with self.lock:
            rows = self._conn.execute(
                '''SELECT id, subject, timestamp FROM structured_prompts
                   WHERE subject LIKE ? OR environment LIKE ? OR style LIKE ?
                      OR lighting LIKE ? OR technical LIKE ? OR raw_text LIKE ?
                   ORDER BY id DESC LIMIT ?''',
                (like, like, like, like, like, like, limit)
            ).fetchall()
            return [{'id': r[0], 'subject': r[1] or '', 'timestamp': r[2]} for r in rows]

    def update_prompt(self, prompt_id: int, data: Dict) -> bool:
        """Met à jour les champs éditables d'un prompt existant. Retourne True si modifié."""
        with self.lock:
            cur = self._conn.execute(
                '''UPDATE structured_prompts
                   SET subject = ?, environment = ?, style = ?, lighting = ?,
                       technical = ?, raw_text = ?
                   WHERE id = ?''',
                (data.get('subject', ''), data.get('environment', ''),
                 data.get('style', ''), data.get('lighting', ''),
                 data.get('technical', ''), data.get('raw_text', ''), prompt_id)
            )
            self._conn.commit()
            return cur.rowcount > 0

    def delete_prompt(self, prompt_id: int) -> bool:
        """Supprime un prompt par ID. Retourne True si supprimé."""
        with self.lock:
            cur = self._conn.execute(
                "DELETE FROM structured_prompts WHERE id = ?", (prompt_id,)
            )
            self._conn.commit()
            return cur.rowcount > 0

    def delete_range(self, first_id: int, last_id: int) -> int:
        """
        Supprime tous les prompts dont l'ID est compris entre first_id et
        last_id (bornes incluses, ordre indifférent). Retourne le nombre de
        lignes effectivement supprimées.
        """
        lo, hi = min(first_id, last_id), max(first_id, last_id)
        with self.lock:
            cur = self._conn.execute(
                "DELETE FROM structured_prompts WHERE id BETWEEN ? AND ?", (lo, hi)
            )
            self._conn.commit()
            return cur.rowcount

    def reset_ids(self) -> int:
        """
        Réinitialise les IDs de la table pour qu'ils soient parfaitement
        séquentiels en partant de 1, tout en préservant l'ordre et les données.
        """
        with self.lock:
            rows = self._conn.execute(
                "SELECT subject, environment, style, lighting, technical, raw_text, timestamp "
                "FROM structured_prompts ORDER BY id ASC"
            ).fetchall()
            if not rows:
                return 0

            self._conn.execute("DELETE FROM structured_prompts")
            self._conn.execute("DELETE FROM sqlite_sequence WHERE name='structured_prompts'")

            self._conn.executemany(
                '''INSERT INTO structured_prompts
                   (subject, environment, style, lighting, technical, raw_text, timestamp)
                   VALUES (?, ?, ?, ?, ?, ?, ?)''',
                rows
            )
            self._conn.commit()
            return len(rows)

    def close(self):
        """
        Force un checkpoint WAL pour fusionner les données dans le fichier .db principal
        et ferme la connexion proprement.
        """
        with self.lock:
            try:
                # FULL checkpoint : attend que tous les lecteurs finissent et
                # transfère tout le contenu du WAL vers le fichier principal.
                self._conn.execute("PRAGMA wal_checkpoint(FULL)")
                self._conn.close()
            except Exception as e:
                print(f"Erreur lors de la fermeture de la DB : {e}")


class LocalPromptAnalyzer:
    def __init__(self, model: str, vision_model: Optional[str] = None):
        self.model = model
        # Modèle vision distinct du modèle texte (peut être le même). Les deux
        # sont modifiables en cours d'exécution via les menus déroulants de
        # l'UI — jamais via les constantes globales MODEL_NAME/VISION_MODEL_NAME,
        # qui ne servent plus que de valeurs par défaut au démarrage.
        self.vision_model = vision_model or model

        # Contexte narratif optionnel (résumé, personnages, lieux) fourni par
        # l'utilisateur pour guider la détection (Passe 1) et la structuration
        # (Passe 2) des prompts extraits d'un roman. Vide par défaut.
        self.book_context: str = ""

    # ------------------------------------------------------------------
    # CONTEXTE DU ROMAN — chargement / mise en forme pour les prompts LLM
    # ------------------------------------------------------------------
    def set_book_context(self, text: str) -> bool:
        """
        Enregistre le texte de contexte (résumé + personnages + lieux).
        Retourne True si le texte a dû être tronqué (trop long pour tenir
        confortablement à côté du bloc de roman analysé dans le num_ctx).
        """
        text = (text or "").strip()
        truncated = len(text) > BOOK_CONTEXT_MAX_CHARS
        self.book_context = text[:BOOK_CONTEXT_MAX_CHARS]
        return truncated

    def clear_book_context(self):
        self.book_context = ""

    def _context_section(self, header: str, instruction: str) -> str:
        """
        Construit le bloc de contexte à insérer dans un prompt LLM.
        Retourne une chaîne vide si aucun contexte n'est chargé, pour que
        les prompts existants restent inchangés quand la fonctionnalité
        n'est pas utilisée.
        """
        if not self.book_context:
            return ""
        return f"""

### {header}
{self.book_context}

{instruction}
"""

    # ------------------------------------------------------------------
    # LAYER 1 — Hard length cap
    # ------------------------------------------------------------------
    def _truncate_field(self, text: str, max_length: int = MAX_FIELD_LENGTH) -> str:
        if not text:
            return ""
        return text[:max_length]

    # ------------------------------------------------------------------
    # LAYER 2 — Token-level deduplication (word + phrase level, iterative)
    # ------------------------------------------------------------------
    def _clean_repetitions(self, text: str) -> str:
        if not text:
            return ""
        prev = None
        while text != prev:
            prev = text
            text = re.sub(r'(\b[\w-]+\b)([\s,;.]*\1){2,}', r'\1', text, flags=re.IGNORECASE)
            for n in range(8, 1, -1):
                pattern = (
                    r'((?:\b[\w-]+\b[\s,;.]+){' + str(n) + r'})'
                    r'((?:\b[\w-]+\b[\s,;.]*){0,' + str(n) + r'}?\1){1,}'
                )
                text = re.sub(pattern, r'\1', text, flags=re.IGNORECASE)
        return text.strip()

    # ------------------------------------------------------------------
    # LAYER 3 — Sentence-level deduplication
    # ------------------------------------------------------------------
    def _dedup_sentences(self, text: str) -> str:
        if not text:
            return ""
        parts = re.split(r'(?<=[.!?])\s+', text)
        seen: set = set()
        unique: list = []
        for part in parts:
            key = part.strip().lower()
            if key and key not in seen:
                seen.add(key)
                unique.append(part)
        return " ".join(unique)

    # ------------------------------------------------------------------
    # LAYER 4 — Corruption detection (ratio-based gate)
    # ------------------------------------------------------------------
    def _is_raw_oversized(self, value) -> bool:
        """
        Vérifie la longueur BRUTE d'un champ, AVANT toute troncature.

        _is_corrupted() ci-dessous teste notamment
        `len(value) > MAX_FIELD_LENGTH * 1.5`, mais dans _call_ollama /
        analyze_image, chaque champ passe d'abord par _sanitise_field()
        (qui commence par _truncate_field(), coupant à MAX_FIELD_LENGTH)
        AVANT que _is_corrupted() ne soit appelé. Résultat : ce test de
        longueur ne peut alors plus jamais être vrai (la valeur testée fait
        au maximum MAX_FIELD_LENGTH caractères), et une réponse massivement
        trop longue — souvent le signe d'une dérive du modèle — est
        silencieusement tronquée et acceptée au lieu d'être rejetée.
        Cette méthode reproduit le même seuil mais sur le texte brut
        (converti, non tronqué), pour être appelée AVANT sanitisation.
        """
        text = self._coerce_field_text(value)
        return len(text) > MAX_FIELD_LENGTH * 1.5

    def _is_corrupted(self, value) -> bool:
        if not isinstance(value, str):
            return True
        if not value:
            return False
        if len(value) > MAX_FIELD_LENGTH * 1.5:
            return True
        # Dérapage linguistique : caractères d'un script inattendu
        # (le modèle "part en vrille" et se met à produire du japonais,
        # coréen, cyrillique, etc. au milieu d'une description anglaise).
        if FOREIGN_SCRIPT_PATTERN.search(value):
            return True
        words = re.findall(r'\b[\w-]+\b', value.lower())
        if len(words) < 10:
            return False
        unique_words = set(words)
        repetition_ratio = 1 - (len(unique_words) / len(words))
        if repetition_ratio > REPETITION_RATIO_THRESHOLD:
            return True
        # Répétition par RADICAL : attrape les variations morphologiques
        # du type "juxtaposed juxtaposition juxtapositions juxtapose..."
        # où chaque mot est techniquement unique mais dérive du même radical.
        stems = [w[:STEM_LENGTH] for w in words]
        unique_stems = set(stems)
        stem_repetition_ratio = 1 - (len(unique_stems) / len(stems))
        return stem_repetition_ratio > STEM_REPETITION_RATIO_THRESHOLD

    # ------------------------------------------------------------------
    # LAYER 3.5 — Troncature à la première dérive détectée
    #
    # Plutôt que de rejeter tout le champ dès qu'une dérive apparaît
    # (répétitions morphologiques, mot-valise anormalement long collé
    # sans espace, script inattendu), on coupe proprement le texte juste
    # avant l'endroit où la dérive commence, et on garde le début — qui
    # est en général la partie valide de la description.
    # ------------------------------------------------------------------
    def _trim_degeneration(self, text: str) -> str:
        if not text:
            return text
        words = re.findall(r'\S+', text)
        if len(words) <= DEGENERATION_WINDOW:
            return text

        def stem(w: str) -> str:
            return re.sub(r'[^\w]', '', w.lower())[:STEM_LENGTH]

        stems = [stem(w) for w in words]
        cut_index = None
        for i, w in enumerate(words):
            # Mot-valise anormalement long sans espace (signe de collage,
            # ex : "poserposerposers") — dérive immédiate à cet endroit.
            if len(w) > 30:
                cut_index = i
                break
            # Caractère hors script attendu.
            if FOREIGN_SCRIPT_PATTERN.search(w):
                cut_index = i
                break
            # Fenêtre glissante : trop peu de radicaux distincts récemment.
            if i + 1 >= DEGENERATION_WINDOW:
                window = stems[i + 1 - DEGENERATION_WINDOW: i + 1]
                ratio = 1 - (len(set(window)) / DEGENERATION_WINDOW)
                if ratio >= STEM_REPETITION_RATIO_THRESHOLD:
                    cut_index = i + 1 - DEGENERATION_WINDOW
                    break

        if cut_index is None:
            return text

        trimmed = " ".join(words[:cut_index]).strip()
        # Coupe proprement à la dernière ponctuation de fin de phrase si possible,
        # pour éviter de laisser une phrase incomplète.
        m = re.search(r'^(.*[.!?])[^.!?]*$', trimmed, flags=re.DOTALL)
        if m and m.group(1).strip():
            trimmed = m.group(1)
        return trimmed.strip()

    # ------------------------------------------------------------------
    # Full sanitisation pipeline
    # ------------------------------------------------------------------
    def _coerce_field_text(self, value) -> str:
        """
        Convertit une valeur de champ JSON en texte exploitable. Si le LLM a
        (par dérive du format JSON) renvoyé un objet ou une liste au lieu
        d'une chaîne, on essaie d'en extraire le texte utile plutôt que de
        le sérialiser brutalement — ce qui produirait un artefact du type
        littéral "{}" ou "[]" enregistré en base.
        """
        if isinstance(value, str):
            return value
        if value is None:
            return ""
        if isinstance(value, dict):
            if not value:
                return ""  # {} vide -> champ vide, jamais le texte "{}"
            parts = [str(v) for v in value.values() if isinstance(v, str) and v.strip()]
            return " ".join(parts)
        if isinstance(value, list):
            if not value:
                return ""  # [] vide -> champ vide, jamais le texte "[]"
            parts = [str(v) for v in value if isinstance(v, str) and v.strip()]
            return " ".join(parts)
        return str(value)

    def _sanitise_field(self, value, max_length: int = MAX_FIELD_LENGTH) -> str:
        value = self._coerce_field_text(value)
        text = self._truncate_field(value, max_length=max_length)
        text = self._dedup_sentences(text)
        text = self._clean_repetitions(text)
        text = self._trim_degeneration(text)
        return text.strip()

    # ------------------------------------------------------------------
    # Robust JSON object extractor
    # ------------------------------------------------------------------
    def _extract_json(self, text: str) -> str:
        text = text.strip()
        text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text, flags=re.MULTILINE)

        start = text.find('{')
        if start == -1:
            return "{}"
        text = text[start:]

        try:
            json.loads(text)
            return text
        except json.JSONDecodeError:
            pass

        unescaped_quotes = len(re.findall(r'(?<!\\)"', text))
        if unescaped_quotes % 2 != 0:
            text += '"'

        missing = text.count('{') - text.count('}')
        text += '}' * max(missing, 0)

        text = re.sub(r',\s*([}\]])', r'\1', text)

        try:
            json.loads(text)
            return text
        except json.JSONDecodeError:
            pass

        pairs = re.findall(r'"(\w+)"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
        if pairs:
            minimal = "{" + ", ".join(f'"{k}": "{v}"' for k, v in pairs) + "}"
            try:
                json.loads(minimal)
                return minimal
            except json.JSONDecodeError:
                pass

        return "{}"

    # ------------------------------------------------------------------
    # Robust JSON array extractor (for detect_prompts_in_block)
    # ------------------------------------------------------------------
    def _extract_json_array(self, text: str) -> str:
        text = text.strip()
        text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text, flags=re.MULTILINE)

        start = text.find('[')
        if start == -1:
            return "[]"
        text = text[start:]

        try:
            json.loads(text)
            return text
        except json.JSONDecodeError:
            pass

        missing_brackets = text.count('[') - text.count(']')
        text += ']' * max(missing_brackets, 0)
        missing_braces = text.count('{') - text.count('}')
        text += '}' * max(missing_braces, 0)
        text = re.sub(r',\s*([}\]])', r'\1', text)

        try:
            json.loads(text)
            return text
        except json.JSONDecodeError:
            pass

        return "[]"

    # ------------------------------------------------------------------
    # LAYER 5 — Semantic validation
    # ------------------------------------------------------------------
    def _is_valid_semantic(self, data: Dict) -> bool:
        subject = (data.get('subject') or '').strip()
        environment = (data.get('environment') or '').strip()
        return bool(subject) and bool(environment)

    # ------------------------------------------------------------------
    # GAP-FILL — Comble aléatoirement un champ 'subject' ou 'environment'
    # manquant plutôt que de rejeter toute l'analyse.
    #
    # Règle : on ne comble QUE si au moins UN signal exploitable existe
    # déjà ailleurs dans le résultat (style / lighting / technical, ou
    # l'autre champ subject/environment rempli). Si TOUT est vide, l'image
    # est considérée comme réellement sans contenu et reste rejetée par
    # _is_valid_semantic en aval — on ne comble pas du vide total.
    # ------------------------------------------------------------------
    def _gap_fill_semantic(self, data: Dict, image_path: str = "") -> Dict:
        if not GAP_FILL_ENABLED:
            return data

        subject = (data.get('subject') or '').strip()
        environment = (data.get('environment') or '').strip()
        other_signal = any(
            (data.get(f) or '').strip()
            for f in ('style', 'lighting_atmosphere', 'technical_params')
        )

        # Rien d'exploitable nulle part : on laisse tel quel, le gate
        # sémantique classique se chargera du rejet plus bas.
        if not subject and not environment and not other_signal:
            return data

        if not subject:
            data['subject'] = random.choice(GAP_FILL_SUBJECTS)
            print(f"[VISION][GAP-FILL] 'subject' comblé aléatoirement pour '{image_path}'.")
        if not environment:
            data['environment'] = random.choice(GAP_FILL_ENVIRONMENTS)
            print(f"[VISION][GAP-FILL] 'environment' comblé aléatoirement pour '{image_path}'.")

        return data

    # ------------------------------------------------------------------
    # PASSE 1 — Détection des prompts dans un bloc de 200 lignes brutes
    #
    # Règle clé : un saut de ligne ne signifie PAS un nouveau prompt.
    # L'IA regroupe les lignes qui décrivent le même lieu et le même
    # sujet. UN lieu unique décrit = UN prompt.
    # ------------------------------------------------------------------
    def detect_prompts_in_block(self, raw_block: str) -> List[str]:
        """
        Envoie un bloc de ~200 lignes brutes à Ollama.
        Retourne une liste de textes bruts, un par prompt détecté.
        La détection est basée sur l'unicité du lieu décrit.
        """
        instruction = f"""### ROLE
You are a semantic text segmentation engine for generative image AI.
You receive a raw block of text (about 200 lines) that may contain several prompts mixed together, with no reliable separator.

### CORE RULE — READ CAREFULLY
A prompt = ONE SINGLE location described.
- A change of described location = the start of a new prompt.
- A simple line break does NOT mean a new prompt. Consecutive lines may describe the same location and the same character: they form ONE single prompt and must be grouped together.
- If several lines describe the same place (same interior, same landscape, same street), they belong to the same prompt even if separated by blank lines.

### VALIDITY CRITERIA FOR A PROMPT
To be kept, a segment must contain AT LEAST:
1. A LOCATION described (interior, exterior, nature, city, fantastical space, etc.)
2. AT LEAST ONE character OR entity with a description (if present)
3. Descriptive words (adjectives, mood, light, style, etc.)

Reject any segment with no identifiable location (pure technical parameters, meta-commentary, code, etc.).

### OUTPUT FORMAT (JSON ONLY)
Return ONLY a valid JSON array.
Each element is the reconstructed raw text of the prompt, with ALL of its original details preserved (do not summarize, do not rephrase).
Concatenate lines belonging to the same prompt into a single block of text.

Expected format:
[
  "full reconstructed text of prompt 1 (all grouped lines)",
  "full reconstructed text of prompt 2 (all grouped lines)"
]

If no valid prompt is found: []
{self._context_section(
    "NOVEL CONTEXT (summary, characters, locations — reference only, NOT the text to segment)",
    "Use this context ONLY to help recognize when two "
    "lines refer to the same character or the same location (even if "
    "named differently or described elliptically in the raw text). "
    "Never copy this context into the result: it exists only to "
    "help group the lines together."
)}
### TEXT TO ANALYZE:
{raw_block}"""

        payload = {
            "model": self.model,
            "prompt": instruction,
            "stream": False,
            "think": False,  # même précaution que pour les autres appels : évite
                              # qu'une réflexion interne cachée grignote num_predict.
            "options": build_ollama_options(temperature=0.1, num_ctx=NUM_CTX_DETECT, num_predict=NUM_PREDICT_DETECT)
        }

        try:
            response = post_ollama(payload, timeout=600, log_prefix="[DETECT] ")
            if response.status_code == 200:
                body = response.json()
                raw_response = extract_llm_text(body) or '[]'
                clean = self._extract_json_array(raw_response)
                try:
                    segments = json.loads(clean)
                    if isinstance(segments, list):
                        return [s.strip() for s in segments
                                if isinstance(s, str) and len(s.strip()) > 30]
                except json.JSONDecodeError as e:
                    print(f"[DETECT] JSON parse error: {e}")
        except Exception as e:
            print(f"[DETECT] Ollama error: {e}")

        return []

    # ------------------------------------------------------------------
    # PASSE 2 — Analyse structurée d'un prompt isolé (inchangée)
    # ------------------------------------------------------------------
    def _call_ollama(self, prompt_text: str) -> Optional[Dict]:
        prompt_instruction = f"""### ROLE
You are a high-precision filtering engine specialising in sorting datasets for generative image AI. Your task is to extract only the 'creative substance' from disorganised text files.

### MANDATORY VALIDITY RULE — READ THIS FIRST
A segment is ONLY valid if it contains, or can clearly imply, BOTH of the following:
1. A CHARACTER — a human being, a creature, a figure, an entity with a body and describable appearance.
2. An ENVIRONMENT / LOCATION — a place, a setting, a backdrop, a spatial context (interior, exterior, natural, urban, abstract space, etc.).

If the text has a character but no environment → you MUST invent a coherent environment that fits the character's mood, era, and style. Describe it with the same richness as the rest of the prompt.
If the text has an environment but no character → you MUST invent a character that fits the setting: appearance, clothing, pose, expression, age.
If the text has NEITHER a character nor an environment (e.g. pure technical parameters, meta-talk, code, conversational text) → REJECT IT by returning an empty string for 'subject'.

### EXCLUSION CRITERIA (ZERO TOLERANCE)
Immediately exclude any segment containing:
- 'Meta-Talk': 'Here is the prompt you requested', 'I have generated this image for you', 'Use this setting'.
- Pure parameter instructions without visual context: 'aspect ratio 16:9', 'step 30', 'cfg 7' (unless these parameters are embedded within a rich description that also contains a character and a location).
- Code snippets or log entries: 'Error 404', 'File saved at...', 'Python script'.
- Abstract non-visual narrative without any describable figure or place.
- 'Placebo' prompts: pure mood words, colour names, or repeated tags with no character and no location.

### SOURCE TREATMENT
- If the text is a list of tags (Danbooru/Stable Diffusion style): valid only if tags collectively imply a character AND a location.
- If the text is a natural sentence (DALL-E/Flux style): keep and enrich if a character and location are present or can be inferred.

### OUTPUT FORMAT (JSON ONLY)
Task: Extract the full visual richness into a structured JSON object.
IMPORTANT: Do NOT summarize. Reproduce exactly the descriptive details, adjectives, and narrative elements. You may ADD invented details to fill missing character or environment, but never remove original content.
Each field must be written ONCE. Never repeat a phrase, sentence, or word cluster already used earlier in the same field. If you catch yourself starting to reuse or slightly vary a word/root you already used (e.g. "juxtaposed... juxtaposition... juxtapose..."), STOP that field immediately at the last complete sentence instead of continuing — a shorter clean field is always better than a longer degraded one. Never invent nonsense words or switch language/script mid-field.

STRUCTURE:
- 'subject': Full detailed description of the CHARACTER — appearance, clothing, pose, expression, age, gender, skin, hair, any distinguishing features. This field MUST NOT be empty in a valid prompt.
- 'environment': Full detailed description of the LOCATION and SETTING — place name or type, architecture, nature, objects, spatial depth, weather, time of day. This field MUST NOT be empty in a valid prompt.
- 'style': Complete artistic medium, specific artist references, rendering style, textures, color palette.
- 'lighting_atmosphere': Detailed mood, specific colors, light sources, shadows, emotional tone.
- 'technical_params': All camera settings, lenses, resolution, and specific engine keywords.

If the segment is NOT valid, return exactly: {{"subject": "", "environment": "", "style": "", "lighting_atmosphere": "", "technical_params": ""}}
{self._context_section(
    "NOVEL CONTEXT (summary, characters, locations — background reference only)",
    "If a character or place in the segment below matches one described in "
    "this novel context, use it to enrich and stay consistent with the "
    "'subject' and 'environment' fields (names, physical traits, recurring "
    "features of the location). This context is background reference only: "
    "never copy it verbatim into the output, and never let it override "
    "details that are explicitly present in the segment itself."
)}
OUTPUT ONLY VALID JSON.

PROMPT TO ANALYZE:
{prompt_text}"""

        payload = {
            "model": self.model,
            "prompt": prompt_instruction,
            "stream": False,
            "format": "json",
            "think": False,  # cf. complete_missing_field : évite qu'un modèle
                              # "raisonneur" épuise num_predict en réflexion interne.
            "options": build_ollama_options(temperature=0.3, num_ctx=NUM_CTX_ANALYZE, num_predict=NUM_PREDICT_ANALYZE)
        }

        try:
            response = post_ollama(payload, timeout=500, log_prefix="[ANALYZE] ")
            if response.status_code == 200:
                body = response.json()
                raw_response = extract_llm_text(body) or '{}'
                clean_json = self._extract_json(raw_response)
                try:
                    data = json.loads(clean_json)
                except json.JSONDecodeError as je:
                    print(f"Ollama JSON parse failed after repair: {je}")
                    return None

                if not isinstance(data, dict):
                    print("Ollama Error: response is not a JSON object")
                    return None

                for key in list(data.keys()):
                    if self._is_raw_oversized(data[key]):
                        print(f"[CORRUPTION GATE] Field '{key}' rejected (raw length before truncation).")
                        return None
                    data[key] = self._sanitise_field(data[key])

                for field in ('subject', 'environment', 'style', 'lighting_atmosphere', 'technical_params'):
                    if self._is_corrupted(data.get(field, '')):
                        print(f"[CORRUPTION GATE] Field '{field}' rejected.")
                        return None

                data = self._gap_fill_semantic(data)

                if not self._is_valid_semantic(data):
                    print("[SEMANTIC GATE] Rejected: missing character or environment.")
                    return None

                return data
        except Exception as e:
            print(f"Ollama Error: {e}")
        return None

    # ------------------------------------------------------------------
    # COMPLÉTION DE CHAMP VIDE (utilisé par l'éditeur de base de données)
    #
    # Demande au LLM texte de proposer un contenu pour UN champ précis,
    # en s'appuyant sur les autres champs déjà renseignés du même prompt
    # pour rester cohérent. Ne touche pas au JSON multi-champs habituel :
    # retourne directement le texte brut à insérer dans le champ.
    # ------------------------------------------------------------------
    def complete_missing_field(self, field_key: str, context: Dict[str, str]) -> "tuple[Optional[str], Optional[str]]":
        """Retourne (texte_généré, None) en cas de succès, ou (None, message_erreur) sinon."""
        description = FIELD_FILL_DESCRIPTIONS.get(field_key, field_key)

        known_lines = []
        for key, label in FIELD_FILL_ORDER:
            if key == field_key:
                continue
            value = (context.get(key) or "").strip()
            if value:
                known_lines.append(f"{label}: {value}")
        known_block = "\n".join(known_lines) if known_lines else "(aucun autre champ renseigné pour l'instant)"

        fill_prompt = f"""You are completing ONE missing field in a structured image-generation prompt.

Fields already known for this SAME scene:
{known_block}

The field "{field_key}" is currently EMPTY. Write ONLY the content for this
field, describing {description}. It must stay fully consistent with the
fields above — same subject, same scene, same visual style. Do not
contradict or restate what is already covered by the other fields.

Rules:
- Output PLAIN TEXT only. No labels, no quotes, no markdown, no JSON.
- 1 to 3 sentences of natural descriptive prose.
- Do not invent a different subject or scene than the one implied above.
- If you catch yourself starting to reuse or slightly vary a word/root you
  already used, STOP immediately at the last complete sentence — a shorter
  clean answer is always better than a longer degraded one. Never invent
  nonsense words or switch language/script mid-answer.
"""

        payload = {
            "model": self.model,
            "prompt": fill_prompt,
            "stream": False,
            "think": False,  # évite qu'un modèle "raisonneur" épuise num_predict en réflexion interne
            "options": build_ollama_options(
                temperature=1.0, num_ctx=NUM_CTX_FILL, num_predict=NUM_PREDICT_FILL,
                repeat_penalty=1.4,  # ce prompt (1-3 phrases libres, sans JSON à
                                     # respecter) tolère une pénalité plus forte
                                     # sans les risques observés en mode JSON.
                frequency_penalty=0.4, presence_penalty=0.2,
            )
        }
        try:
            response = post_ollama(payload, timeout=120, log_prefix="[FILL] ")
        except requests.exceptions.ConnectionError as e:
            msg = f"Could not connect to Ollama at {_active_url()} ({e})"
            print(f"[FILL] {msg}")
            return None, msg
        except requests.exceptions.Timeout:
            msg = f"Ollama did not respond in time (120s timeout) for model '{self.model}'."
            print(f"[FILL] {msg}")
            return None, msg
        except Exception as e:
            msg = f"Network error: {e}"
            print(f"[FILL] {msg}")
            return None, msg

        if response.status_code != 200:
            # Ollama renvoie souvent un corps JSON {"error": "..."} très parlant
            # (ex : modèle inexistant / mal orthographié).
            try:
                body = response.json()
                detail = body.get('error', response.text[:300])
            except Exception:
                detail = response.text[:300]
            msg = f"Ollama HTTP {response.status_code}: {detail}"
            print(f"[FILL] {msg}")
            return None, msg

        try:
            body = response.json()
        except Exception as e:
            msg = f"Unreadable Ollama response (not JSON): {e}"
            print(f"[FILL] {msg}")
            return None, msg

        # extract_llm_text() gère aussi bien le format natif Ollama (avec son
        # repli sur 'thinking' pour les modèles "raisonneurs" qui ignorent
        # think:false) que la passerelle OpenAI-compatible.
        raw = extract_llm_text(body)
        if not raw:
            # Le modèle a répondu HTTP 200 mais sans texte exploitable —
            # arrive si "done_reason" == "load" (modèle en cours de
            # chargement) ou si le modèle a renvoyé une réponse vide.
            msg = (f"Ollama responded (HTTP 200) but with no text "
                   f"(done_reason={body.get('done_reason', '?')}). "
                   f"Model used: '{self.model}'.")
            print(f"[FILL] {msg}")
            return None, msg

        raw = raw.strip('"\'').strip()
        cleaned = self._sanitise_field(raw)
        if not cleaned:
            msg = "The generated text was entirely filtered out by sanitisation (repetition/length)."
            print(f"[FILL] {msg}")
            return None, msg
        return cleaned, None

    def enhance_field(self, field_key: str, text: str,
                       context: Optional[Dict[str, str]] = None
                       ) -> "tuple[Optional[str], Optional[str]]":
        """Réécrit/enrichit un texte déjà existant en prose dense.

        Deux comportements selon field_key :
        - 'raw_text' (ou toute clé absente de FIELD_ENHANCE_SCOPE) : la scène
          est traitée comme un TOUT — ENHANCER_SYSTEM_PROMPT s'applique tel
          quel (sujet + décor + lumière + style + technique en un paragraphe).
        - un champ structuré ('subject', 'environment', 'style', 'lighting',
          'technical') : SCOPED_ENHANCE_TEMPLATE restreint explicitement la
          sortie à CE SEUL aspect de la scène, en interdisant nommément
          d'empiéter sur les autres (ex: 'subject' ne doit jamais mentionner
          la lumière ou le décor). `context` (les autres champs déjà remplis)
          n'est utilisé que comme repère de cohérence, jamais reformulé dans
          la sortie.

        Contrairement à complete_missing_field(), qui INVENTE un champ VIDE
        à partir des autres champs déjà remplis, cette méthode part d'un
        texte non vide fourni par l'appelant et l'enrichit sans changer son
        sujet. Retourne (texte_enrichi, None) en cas de succès, ou
        (None, message_erreur) sinon — même contrat que complete_missing_field.
        """
        source = (text or "").strip()
        if not source:
            return None, "No text to enhance: the field is empty."

        scope = FIELD_ENHANCE_SCOPE.get(field_key)
        if scope is None:
            # 'raw_text' (ou clé inconnue) : scène complète, prompt Flux2 tel quel.
            enhance_prompt = f"""{ENHANCER_SYSTEM_PROMPT}

USER INPUT TO ENHANCE:
{source}
"""
        else:
            known_lines = []
            for key, label in FIELD_FILL_ORDER:
                if key == field_key or key == 'raw_text':
                    continue
                value = ((context or {}).get(key) or "").strip()
                if value:
                    known_lines.append(f"{label}: {value}")
            known_block = "\n".join(known_lines) if known_lines else "(no other field filled in yet)"

            enhance_prompt = SCOPED_ENHANCE_TEMPLATE.format(
                label=scope['label'], focus=scope['focus'], exclude=scope['exclude'],
                known_block=known_block, source=source,
            )

        payload = {
            "model": self.model,
            "prompt": enhance_prompt,
            "stream": False,
            "think": False,  # évite qu'un modèle "raisonneur" épuise num_predict en réflexion interne
            "options": build_ollama_options(
                temperature=0.8, num_ctx=NUM_CTX_ENHANCE, num_predict=NUM_PREDICT_ENHANCE,
            )
        }
        try:
            response = post_ollama(payload, timeout=180, log_prefix="[ENHANCE] ")
        except requests.exceptions.ConnectionError as e:
            msg = f"Could not connect to Ollama at {_active_url()} ({e})"
            print(f"[ENHANCE] {msg}")
            return None, msg
        except requests.exceptions.Timeout:
            msg = f"Ollama did not respond in time (180s timeout) for model '{self.model}'."
            print(f"[ENHANCE] {msg}")
            return None, msg
        except Exception as e:
            msg = f"Network error: {e}"
            print(f"[ENHANCE] {msg}")
            return None, msg

        if response.status_code != 200:
            try:
                body = response.json()
                detail = body.get('error', response.text[:300])
            except Exception:
                detail = response.text[:300]
            msg = f"Ollama HTTP {response.status_code}: {detail}"
            print(f"[ENHANCE] {msg}")
            return None, msg

        try:
            body = response.json()
        except Exception as e:
            msg = f"Unreadable Ollama response (not JSON): {e}"
            print(f"[ENHANCE] {msg}")
            return None, msg

        raw = extract_llm_text(body)
        if not raw:
            msg = (f"Ollama responded (HTTP 200) but with no text "
                   f"(done_reason={body.get('done_reason', '?')}). "
                   f"Model used: '{self.model}'.")
            print(f"[ENHANCE] {msg}")
            return None, msg

        raw = raw.strip('"\'').strip()
        # Plafond dédié (MAX_ENHANCE_LENGTH) : la sortie visée fait 300-400
        # tokens (~1800-2400 caractères), largement au-dessus de MAX_FIELD_
        # LENGTH (1200, taillé pour des champs courts), qui la tronquerait
        # systématiquement en plein milieu de phrase.
        cleaned = self._sanitise_field(raw, max_length=MAX_ENHANCE_LENGTH)
        if not cleaned:
            msg = "The generated text was entirely filtered out by sanitisation (repetition/length)."
            print(f"[ENHANCE] {msg}")
            return None, msg
        return cleaned, None

    # ------------------------------------------------------------------
    # CHARACTER BUILDER — combine des attributs fixes (menus déroulants) et
    # deux entrées libres (vêtements, style) en une seule description de
    # personnage cohérente et détaillée, prête pour un prompt d'image.
    #
    # Contrairement à enhance_field() (qui enrichit un texte déjà complet
    # SANS changer son sujet), cette méthode COMBINE plusieurs sources
    # hétérogènes : des faits fixes qui ne doivent jamais être altérés
    # (genre, couleur des yeux...) et deux brouillons ("clothing", "style")
    # que le LLM doit au contraire développer et enrichir de détails.
    # ------------------------------------------------------------------
    def generate_character_description(
        self, attributes: Dict[str, str], clothing: str, style: str
    ) -> "tuple[Optional[str], Optional[str]]":
        """
        `attributes` : dict de champs fixes déjà choisis par l'utilisateur
        (genre, âge, couleur des yeux/peau/cheveux, coupe, accessoire...).
        Ces valeurs sont des FAITS que le LLM doit respecter tels quels,
        sans les reformuler ni les contredire.

        `clothing` / `style` : brouillons libres saisis par l'utilisateur
        (ex: "long coat, boots" / "victorian gothic"). Le LLM doit les
        développer avec des détails supplémentaires (matières, coupes,
        motifs, ambiance) tout en restant fidèle à l'intention de départ.

        Retourne (description, None) en cas de succès, ou (None, message
        d'erreur) sinon — même contrat que enhance_field().
        """
        fixed_lines = [f"- {label}: {value}" for label, value in attributes.items() if (value or "").strip()]
        fixed_block = "\n".join(fixed_lines) if fixed_lines else "(no fixed attribute specified)"

        clothing = (clothing or "").strip() or "(not specified — invent something fitting the character)"
        style = (style or "").strip() or "(not specified — invent something fitting the character)"

        character_prompt = f"""{CHARACTER_BUILDER_SYSTEM_PROMPT}

FIXED CHARACTER ATTRIBUTES (must be respected exactly, never contradicted or omitted):
{fixed_block}

CLOTHING (draft to expand with rich, coherent detail — fabrics, cut, condition, ornamentation):
{clothing}

OVERALL STYLE / AESTHETIC (draft to expand with rich, coherent detail):
{style}
"""

        payload = {
            "model": self.model,
            "prompt": character_prompt,
            "stream": False,
            "think": False,
            "options": build_ollama_options(
                temperature=0.8, num_ctx=NUM_CTX_ENHANCE, num_predict=NUM_PREDICT_ENHANCE,
            )
        }
        try:
            response = post_ollama(payload, timeout=180, log_prefix="[CHARACTER] ")
        except requests.exceptions.ConnectionError as e:
            msg = f"Could not connect to Ollama at {_active_url()} ({e})"
            print(f"[CHARACTER] {msg}")
            return None, msg
        except requests.exceptions.Timeout:
            msg = f"Ollama did not respond in time (180s timeout) for model '{self.model}'."
            print(f"[CHARACTER] {msg}")
            return None, msg
        except Exception as e:
            msg = f"Network error: {e}"
            print(f"[CHARACTER] {msg}")
            return None, msg

        if response.status_code != 200:
            try:
                body = response.json()
                detail = body.get('error', response.text[:300])
            except Exception:
                detail = response.text[:300]
            msg = f"Ollama HTTP {response.status_code}: {detail}"
            print(f"[CHARACTER] {msg}")
            return None, msg

        try:
            body = response.json()
        except Exception as e:
            msg = f"Unreadable Ollama response (not JSON): {e}"
            print(f"[CHARACTER] {msg}")
            return None, msg

        raw = extract_llm_text(body)
        if not raw:
            msg = (f"Ollama responded (HTTP 200) but with no text "
                   f"(done_reason={body.get('done_reason', '?')}). "
                   f"Model used: '{self.model}'.")
            print(f"[CHARACTER] {msg}")
            return None, msg

        raw = raw.strip('"\'').strip()
        cleaned = self._sanitise_field(raw, max_length=MAX_ENHANCE_LENGTH)
        if not cleaned:
            msg = "The generated text was entirely filtered out by sanitisation (repetition/length)."
            print(f"[CHARACTER] {msg}")
            return None, msg
        return cleaned, None

    # ------------------------------------------------------------------
    # VISION — Analyse d'une image -> prompt structuré JSON
    #
    # Utilise le modèle multimodal (VISION_MODEL_NAME) via l'endpoint
    # /api/generate d'Ollama, en passant l'image encodée en base64
    # dans le champ "images". Réutilise la même pipeline de
    # sanitisation / validation sémantique / anti-corruption que
    # l'analyse texte, pour garantir une structure homogène en base.
    # ------------------------------------------------------------------
    def _encode_image_b64(self, image_path: str) -> Optional[str]:
        """
        Lit l'image et la renvoie encodée en base64.

        Les erreurs Ollama HTTP 400 observées sur certains .webp viennent
        du fait que le backend de décodage d'image d'Ollama (Go) ne gère
        pas toujours bien les variantes WebP (animées, palette indexée,
        canal alpha, ICC profile exotique...). Pour fiabiliser l'envoi,
        on repasse systématiquement l'image par Pillow et on la
        réencode en JPEG RGB propre : ça normalise aussi les PNG en
        palette/RGBA, les TIFF multi-pages, etc.

        Si Pillow n'est pas disponible ou échoue, on retombe sur l'envoi
        brut des octets d'origine (comportement précédent).
        """
        if _PIL_AVAILABLE:
            try:
                with Image.open(image_path) as img:
                    if getattr(img, "is_animated", False):
                        img.seek(0)
                    img = img.convert("RGB")

                    # Ollama/le modèle vision n'a pas besoin d'images
                    # démesurées ; on plafonne le plus grand côté pour
                    # accélérer l'inférence et limiter les rejets liés
                    # à la taille du payload.
                    max_side = 2048
                    if max(img.size) > max_side:
                        ratio = max_side / max(img.size)
                        new_size = (int(img.width * ratio), int(img.height * ratio))
                        img = img.resize(new_size, Image.LANCZOS)

                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=92)
                    return base64.b64encode(buf.getvalue()).decode("utf-8")
            except Exception as e:
                print(f"[VISION] Pillow n'a pas pu normaliser '{image_path}' ({e}), envoi brut en repli.")

        try:
            with open(image_path, "rb") as f:
                return base64.b64encode(f.read()).decode("utf-8")
        except Exception as e:
            print(f"[VISION] Erreur lecture image '{image_path}': {e}")
            return None

    def analyze_image(self, image_path: str) -> Optional[Dict]:
        """
        Envoie une image au modèle vision local et retourne un dict structuré
        (subject / environment / style / lighting_atmosphere / technical_params),
        prêt à être inséré dans PromptDatabase.save_prompt().
        Retourne None si l'image est illisible, le modèle injoignable, ou si
        le résultat ne passe pas les filtres de validité/corruption.
        """
        image_b64 = self._encode_image_b64(image_path)
        if not image_b64:
            return None

        vision_instruction = """### ROLE
You are a high-precision visual description engine specialising in producing
descriptive prompts for generative image AI, from real photographs or artworks.

### TASK
Look carefully at the image and extract its full visual richness into a
structured JSON object. Be specific and concrete: describe what is actually
visible, not generic guesses. Do NOT mention that this is a photo/image/render
analysis — describe the *scene* directly, as if writing a generation prompt.

### MANDATORY VALIDITY RULE
A valid result must describe BOTH, when applicable:
1. A SUBJECT — the main character, creature, figure, or central object/focus
   of the image, with describable appearance.
2. An ENVIRONMENT — the place, setting, or backdrop visible in the image.

If the image truly has no describable subject (e.g. a blank texture, pure
abstract pattern with nothing identifiable), return empty strings for all
fields exactly as shown in the OUTPUT FORMAT below.

### OUTPUT FORMAT (JSON ONLY)
STRUCTURE:
- 'subject': Full detailed description of the main subject — appearance,
  pose, expression, clothing, species/type, distinguishing features.
- 'environment': Full detailed description of the setting — place, architecture,
  nature, objects, spatial depth, weather, time of day, background elements.
- 'style': Artistic medium and rendering style actually visible (photography,
  painting, 3D render, anime, etc.), color palette, texture, visual treatment.
- 'lighting_atmosphere': Light sources, direction, shadows, mood, color tone,
  emotional atmosphere conveyed by the image.
- 'technical_params': Apparent camera angle/framing, depth of field, composition,
  any visible technical/rendering characteristics worth noting for regeneration.

Each field must be written ONCE. Never repeat a phrase, sentence, or word
cluster already used earlier in the same field. Do not summarize away detail.
If you catch yourself starting to reuse or slightly vary a word/root you
already used (e.g. "juxtaposed... juxtaposition... juxtapose..."), STOP that
field immediately at the last complete sentence instead of continuing — a
shorter clean field is always better than a longer degraded one. Never
invent nonsense words or switch language/script mid-field.

If the image has no describable subject, return exactly:
{"subject": "", "environment": "", "style": "", "lighting_atmosphere": "", "technical_params": ""}

OUTPUT ONLY VALID JSON."""

        payload = {
            "model": self.vision_model,
            "prompt": vision_instruction,
            "images": [image_b64],
            "stream": False,
            "format": "json",
            "think": False,  # cf. complete_missing_field : un modèle "raisonneur" peut
                              # sinon épuiser num_predict en réflexion interne cachée et
                              # couper/dégrader la réponse JSON en cours de génération.
            "options": build_ollama_options(
                temperature=0.3,
                num_ctx=NUM_CTX_VISION,   # une image encodée consomme elle-même une
                                          # part significative du contexte : il en
                                          # faut davantage que pour l'analyse texte
                                          # pure, pas moins.
                num_predict=NUM_PREDICT_VISION,
            )
        }

        try:
            response = post_ollama(payload, timeout=600, log_prefix=f"[VISION:{os.path.basename(image_path)}] ")
            if response.status_code != 200:
                print(f"[VISION] Ollama HTTP {response.status_code} pour '{image_path}'")
                return None

            body = response.json()
            raw_response = extract_llm_text(body) or '{}'
            clean_json = self._extract_json(raw_response)
            try:
                data = json.loads(clean_json)
            except json.JSONDecodeError as je:
                print(f"[VISION] JSON parse failed after repair ('{image_path}'): {je}")
                return None

            if not isinstance(data, dict):
                print(f"[VISION] Réponse non-objet pour '{image_path}'")
                return None

            for key in list(data.keys()):
                if self._is_raw_oversized(data[key]):
                    print(f"[VISION][CORRUPTION GATE] Champ '{key}' rejeté (longueur brute) pour '{image_path}'.")
                    return None
                data[key] = self._sanitise_field(data[key])

            for field in ('subject', 'environment', 'style', 'lighting_atmosphere', 'technical_params'):
                if self._is_corrupted(data.get(field, '')):
                    print(f"[VISION][CORRUPTION GATE] Champ '{field}' rejeté pour '{image_path}'.")
                    return None

            data = self._gap_fill_semantic(data, image_path)

            if not self._is_valid_semantic(data):
                print(f"[VISION][SEMANTIC GATE] Rejeté (sujet/environnement manquant) pour '{image_path}'.")
                return None

            return data
        except Exception as e:
            print(f"[VISION] Erreur Ollama pour '{image_path}': {e}")
        return None


class PromptEditorPanel(ctk.CTkFrame):
    """
    Panneau de gestion de la base, embarqué dans un onglet de la fenêtre
    principale : recherche par mot-clé, affichage d'un prompt sélectionné,
    édition et sauvegarde en base.
    """

    _FIELD_LABELS = [
        ('subject', 'Subject'),
        ('environment', 'Environment'),
        ('style', 'Style'),
        ('lighting', 'Lighting'),
        ('technical', 'Technical'),
        ('raw_text', 'Raw text'),
    ]

    def __init__(self, master, db: PromptDatabase, analyzer: "LocalPromptAnalyzer",
                 on_change: Optional[callable] = None):
        super().__init__(master, fg_color=UI["bg_main"], corner_radius=0)
        self.db = db
        self.analyzer = analyzer
        # Callback optionnel appelé après tout ajout/suppression, pour que la
        # fenêtre principale (compteur de stats dans la sidebar) reste à jour.
        self.on_change = on_change
        self.current_id: Optional[int] = None
        self.gen_buttons: Dict[str, ctk.CTkButton] = {}
        self.enhance_buttons: Dict[str, ctk.CTkButton] = {}
        self._row_buttons: Dict[int, ctk.CTkButton] = {}
        self._list_ids: List[int] = []
        self._build_ui()
        self._refresh_list()

    # -----------------------------------------------------------------------
    # UI
    # -----------------------------------------------------------------------
    def _build_ui(self):
        # --- Barre de recherche ---
        top_bar = ctk.CTkFrame(self, fg_color=UI["bg_sidebar"], corner_radius=0)
        top_bar.pack(side="top", fill="x")
        top_bar_inner = ctk.CTkFrame(top_bar, fg_color="transparent")
        top_bar_inner.pack(fill="x", padx=14, pady=12)

        ctk.CTkLabel(top_bar_inner, text="Search", font=font(11, "bold"),
                     text_color=UI["text"]).pack(side="left", padx=(0, 8))
        self.search_var = tk.StringVar()
        search_entry = ctk.CTkEntry(top_bar_inner, textvariable=self.search_var, width=260,
                                     font=font(11), corner_radius=8,
                                     fg_color=UI["bg_field"], border_color=UI["border"])
        search_entry.pack(side="left", padx=5)
        search_entry.bind("<Return>", lambda e: self._refresh_list())

        ctk.CTkButton(top_bar_inner, text="🔍 Search", command=self._refresh_list,
                      font=font(11, "bold"), corner_radius=8, width=100,
                      fg_color=UI["accent_blue"], hover_color=UI["accent_blue_hover"]
                      ).pack(side="left", padx=5)
        ctk.CTkButton(top_bar_inner, text="Show all", command=self._show_all,
                      font=font(11), corner_radius=8, width=110,
                      fg_color=UI["accent_grey"], hover_color=UI["accent_grey_hover"]
                      ).pack(side="left", padx=5)

        ctk.CTkLabel(top_bar_inner, text="Go to ID", font=font(11, "bold"),
                     text_color=UI["text"]).pack(side="left", padx=(24, 8))
        self.id_var = tk.StringVar()
        id_entry = ctk.CTkEntry(top_bar_inner, textvariable=self.id_var, width=70,
                                 font=font(11), corner_radius=8,
                                 fg_color=UI["bg_field"], border_color=UI["border"])
        id_entry.pack(side="left", padx=5)
        id_entry.bind("<Return>", lambda e: self._goto_id())
        ctk.CTkButton(top_bar_inner, text="Show", command=self._goto_id,
                      font=font(11, "bold"), corner_radius=8, width=90,
                      fg_color=UI["accent_blue"], hover_color=UI["accent_blue_hover"]
                      ).pack(side="left", padx=5)

        self.result_count_label = ctk.CTkLabel(top_bar_inner, text="", font=font(10),
                                                 text_color=UI["text_dim"])
        self.result_count_label.pack(side="right", padx=5)

        # --- Suppression par plage d'IDs ---
        range_bar_inner = ctk.CTkFrame(top_bar, fg_color="transparent")
        range_bar_inner.pack(fill="x", padx=14, pady=(0, 12))

        ctk.CTkLabel(range_bar_inner, text="Delete from ID", font=font(11, "bold"),
                     text_color=UI["text"]).pack(side="left", padx=(0, 8))
        self.range_start_var = tk.StringVar()
        range_start_entry = ctk.CTkEntry(range_bar_inner, textvariable=self.range_start_var,
                                          width=70, font=font(11), corner_radius=8,
                                          fg_color=UI["bg_field"], border_color=UI["border"])
        range_start_entry.pack(side="left", padx=5)

        ctk.CTkLabel(range_bar_inner, text="to ID", font=font(11, "bold"),
                     text_color=UI["text"]).pack(side="left", padx=(12, 8))
        self.range_end_var = tk.StringVar()
        range_end_entry = ctk.CTkEntry(range_bar_inner, textvariable=self.range_end_var,
                                        width=70, font=font(11), corner_radius=8,
                                        fg_color=UI["bg_field"], border_color=UI["border"])
        range_end_entry.pack(side="left", padx=5)

        ctk.CTkButton(range_bar_inner, text="🗑️  Delete range", command=self._delete_range,
                      font=font(11, "bold"), corner_radius=8, width=160,
                      fg_color=UI["accent_red"], hover_color=UI["accent_red_hover"]
                      ).pack(side="left", padx=(12, 0))

        ctk.CTkButton(range_bar_inner, text="🔢  Reset IDs", command=self._reset_ids,
                      font=font(11, "bold"), corner_radius=8, width=160,
                      fg_color=UI["accent_grey"], hover_color=UI["accent_grey_hover"]
                      ).pack(side="left", padx=(12, 0))

        # --- Corps : liste (gauche) + formulaire (droite) ---
        body = ctk.CTkFrame(self, fg_color=UI["bg_main"], corner_radius=0)
        body.pack(side="top", fill="both", expand=True)

        list_frame = ctk.CTkFrame(body, width=320, fg_color=UI["bg_main"], corner_radius=0)
        list_frame.pack(side="left", fill="y", padx=(14, 6), pady=12)
        list_frame.pack_propagate(False)

        ctk.CTkLabel(list_frame, text="RESULTS", font=font(10, "bold"),
                     text_color=UI["text_faint"]).pack(anchor="w", pady=(0, 6))

        self.list_scroll = ctk.CTkScrollableFrame(
            list_frame, fg_color=UI["bg_panel"], corner_radius=10,
            scrollbar_button_color=UI["bg_panel"],
            scrollbar_button_hover_color=UI["border"],
        )
        self.list_scroll.pack(fill="both", expand=True)

        form_frame = ctk.CTkFrame(body, fg_color=UI["bg_main"], corner_radius=0)
        form_frame.pack(side="right", fill="both", expand=True, padx=(6, 14), pady=12)

        self.id_display = ctk.CTkLabel(form_frame, text="No prompt selected",
                                        font=font(14, "bold"), text_color=UI["text"])
        self.id_display.pack(anchor="w", pady=(0, 12))

        self.field_widgets: Dict[str, ctk.CTkTextbox] = {}
        for key, label in self._FIELD_LABELS:
            row = ctk.CTkFrame(form_frame, fg_color="transparent")
            row.pack(fill="x", anchor="w")
            ctk.CTkLabel(row, text=label, font=font(11, "bold"),
                         text_color=UI["text_dim"]).pack(side="left")
            gen_btn = ctk.CTkButton(
                row, text="✨ Generate with AI",
                command=lambda k=key: self._generate_field(k),
                fg_color=UI["accent_purple"], hover_color=UI["accent_purple_hover"],
                font=font(10, "bold"), corner_radius=8, height=26, width=140,
            )
            gen_btn.pack(side="right")
            self.gen_buttons[key] = gen_btn

            enhance_btn = ctk.CTkButton(
                row, text="🪄 Enhance",
                command=lambda k=key: self._enhance_field(k),
                fg_color=UI["accent_blue"], hover_color=UI["accent_blue_hover"],
                font=font(10, "bold"), corner_radius=8, height=26, width=100,
            )
            enhance_btn.pack(side="right", padx=(0, 6))
            self.enhance_buttons[key] = enhance_btn

            copy_btn = ctk.CTkButton(
                row, text="📋 Copy",
                command=lambda k=key: self._copy_field_to_clipboard(k),
                fg_color=UI["accent_grey"], hover_color=UI["accent_grey_hover"],
                font=font(10, "bold"), corner_radius=8, height=26, width=70,
            )
            copy_btn.pack(side="right", padx=(0, 6))

            height = 130 if key == "raw_text" else 70
            txt = ctk.CTkTextbox(form_frame, wrap="word", height=height,
                                  font=mono_font(11), corner_radius=8,
                                  fg_color=UI["bg_field"], text_color=UI["text"],
                                  border_color=UI["border"], border_width=1)
            txt.pack(fill="x", pady=(4, 10))
            self.field_widgets[key] = txt

        btn_row = ctk.CTkFrame(form_frame, fg_color="transparent")
        btn_row.pack(fill="x", pady=(4, 0))
        ctk.CTkButton(btn_row, text="💾  Save changes", command=self._save_changes,
                      fg_color=UI["accent_green"], hover_color=UI["accent_green_hover"],
                      font=font(12, "bold"), corner_radius=10, height=42
                      ).pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(btn_row, text="🗑️  Delete this prompt", command=self._delete_current,
                      fg_color=UI["accent_red"], hover_color=UI["accent_red_hover"],
                      font=font(12, "bold"), corner_radius=10, height=42, width=200
                      ).pack(side="left", padx=(6, 0))

    # -----------------------------------------------------------------------
    # Recherche / liste
    # -----------------------------------------------------------------------
    def _refresh_list(self):
        keyword = self.search_var.get()
        results = self.db.search_prompts(keyword)
        self._populate_list(results)

    def _show_all(self):
        self.search_var.set("")
        self._populate_list(self.db.list_recent())

    def _populate_list(self, results: List[Dict]):
        for child in self.list_scroll.winfo_children():
            child.destroy()
        self._row_buttons = {}
        self._list_ids = []
        for r in results:
            snippet = (r['subject'] or '(no subject)').replace("\n", " ")[:48]
            row_btn = ctk.CTkButton(
                self.list_scroll, text=f"#{r['id']:>5}   {snippet}",
                anchor="w", font=mono_font(10), corner_radius=6, height=30,
                fg_color="transparent", hover_color=UI["border"],
                text_color=UI["text_dim"],
                command=lambda pid=r['id']: self._select_row(pid),
            )
            row_btn.pack(fill="x", padx=4, pady=2)
            self._row_buttons[r['id']] = row_btn
            self._list_ids.append(r['id'])
        self.result_count_label.configure(text=f"{len(results)} result(s)")

    def _select_row(self, prompt_id: int):
        for pid, btn in self._row_buttons.items():
            is_selected = (pid == prompt_id)
            btn.configure(
                fg_color=UI["accent_blue"] if is_selected else "transparent",
                text_color="#ffffff" if is_selected else UI["text_dim"],
            )
        self._load_prompt(prompt_id)

    def _goto_id(self):
        raw = self.id_var.get().strip()
        if not raw.isdigit():
            messagebox.showwarning("Invalid ID", "Please enter a numeric identifier.")
            return
        prompt_id = int(raw)
        if prompt_id in self._row_buttons:
            self._select_row(prompt_id)
        else:
            self._load_prompt(prompt_id)

    # -----------------------------------------------------------------------
    # Affichage / édition d'un prompt
    # -----------------------------------------------------------------------
    def _load_prompt(self, prompt_id: int):
        record = self.db.get_by_id(prompt_id)
        if not record:
            messagebox.showinfo("Not found", f"No prompt with ID {prompt_id}.")
            return
        self.current_id = prompt_id
        self.id_display.configure(
            text=f"Prompt #{record['id']}  —  {record['timestamp']}"
        )
        for key, _label in self._FIELD_LABELS:
            widget = self.field_widgets[key]
            widget.delete("1.0", "end")
            widget.insert("1.0", record.get(key) or "")

    # -----------------------------------------------------------------------
    # Copier dans le presse-papiers
    # -----------------------------------------------------------------------
    def _copy_text_to_clipboard(self, text: str):
        """Copie du texte brut dans le presse-papiers système (Tkinter natif,
        aucune dépendance externe type pyperclip nécessaire)."""
        self.clipboard_clear()
        self.clipboard_append(text)
        # Force la mise à jour immédiate du presse-papiers même si la
        # fenêtre perd le focus juste après (comportement Tk par défaut).
        self.update()

    def _copy_field_to_clipboard(self, field_key: str):
        widget = self.field_widgets[field_key]
        text = widget.get("1.0", "end-1c").strip()
        if not text:
            return
        self._copy_text_to_clipboard(text)
        _log_queue.put(f"'{field_key}' copied to clipboard.")

    # -----------------------------------------------------------------------
    # Génération IA pour un champ (vide ou à régénérer)
    # -----------------------------------------------------------------------
    def _generate_field(self, field_key: str):
        if self.current_id is None:
            messagebox.showwarning("No selection", "Select a prompt first.")
            return

        # Contexte = état ACTUEL du formulaire (y compris les champs déjà
        # complétés par l'IA dans cette même session, avant sauvegarde).
        context = {
            key: self.field_widgets[key].get("1.0", "end-1c")
            for key, _ in self._FIELD_LABELS
        }

        btn = self.gen_buttons[field_key]
        btn.configure(state="disabled", text="⏳ Generating...")

        prompt_id = self.current_id
        threading.Thread(
            target=self._run_generation,
            args=(field_key, context, prompt_id),
            daemon=True
        ).start()

    def _run_generation(self, field_key: str, context: Dict[str, str], prompt_id: int):
        result, error = self.analyzer.complete_missing_field(field_key, context)
        self.after(0, lambda: self._apply_generation_result(field_key, result, error, prompt_id))

    def _apply_generation_result(self, field_key: str, result: Optional[str],
                                  error: Optional[str], prompt_id: int):
        btn = self.gen_buttons[field_key]
        btn.configure(state="normal", text="✨ Generate with AI")

        # Si l'utilisateur a changé de prompt pendant la génération, on
        # n'écrase pas un formulaire qui ne correspond plus à cette réponse.
        if self.current_id != prompt_id:
            return

        if not result:
            messagebox.showerror(
                "Generation failed",
                error or "The LLM did not return a usable suggestion."
            )
            return

        widget = self.field_widgets[field_key]
        widget.delete("1.0", "end")
        widget.insert("1.0", result)

    # -----------------------------------------------------------------------
    # Enrichissement IA d'un champ déjà rempli (style Flux2 Klein)
    # -----------------------------------------------------------------------
    def _enhance_field(self, field_key: str):
        if self.current_id is None:
            messagebox.showwarning("No selection", "Select a prompt first.")
            return

        current_text = self.field_widgets[field_key].get("1.0", "end-1c").strip()
        if not current_text:
            messagebox.showwarning(
                "Empty field",
                "This field is empty — use '✨ Generate with AI' first, "
                "or write something to enhance."
            )
            return

        # Contexte = état ACTUEL du formulaire, pour que l'enrichissement
        # reste cohérent avec les autres champs sans les reformuler.
        context = {
            key: self.field_widgets[key].get("1.0", "end-1c")
            for key, _ in self._FIELD_LABELS
        }

        btn = self.enhance_buttons[field_key]
        btn.configure(state="disabled", text="⏳ Enhancing...")

        prompt_id = self.current_id
        threading.Thread(
            target=self._run_enhance,
            args=(field_key, current_text, context, prompt_id),
            daemon=True
        ).start()

    def _run_enhance(self, field_key: str, current_text: str, context: Dict[str, str], prompt_id: int):
        result, error = self.analyzer.enhance_field(field_key, current_text, context)
        self.after(0, lambda: self._apply_enhance_result(field_key, result, error, prompt_id))

    def _apply_enhance_result(self, field_key: str, result: Optional[str],
                               error: Optional[str], prompt_id: int):
        btn = self.enhance_buttons[field_key]
        btn.configure(state="normal", text="🪄 Enhance")

        # Si l'utilisateur a changé de prompt pendant la génération, on
        # n'écrase pas un formulaire qui ne correspond plus à cette réponse.
        if self.current_id != prompt_id:
            return

        if not result:
            messagebox.showerror(
                "Enhancement failed",
                error or "The LLM did not return a usable suggestion."
            )
            return

        widget = self.field_widgets[field_key]
        widget.delete("1.0", "end")
        widget.insert("1.0", result)

    def _save_changes(self):
        if self.current_id is None:
            messagebox.showwarning("No selection", "Select a prompt to edit first.")
            return
        data = {key: self.field_widgets[key].get("1.0", "end-1c") for key, _ in self._FIELD_LABELS}
        if self.db.update_prompt(self.current_id, data):
            messagebox.showinfo("Saved", f"Prompt #{self.current_id} updated.")
            self._refresh_list()
        else:
            messagebox.showerror("Error", "The update failed (ID not found?).")

    def _delete_current(self):
        if self.current_id is None:
            messagebox.showwarning("No selection", "Select a prompt to delete first.")
            return
        if not messagebox.askyesno(
            "Confirm deletion",
            f"Permanently delete prompt #{self.current_id}?"
        ):
            return
        if self.db.delete_prompt(self.current_id):
            self.current_id = None
            self.id_display.configure(text="No prompt selected")
            for key, _ in self._FIELD_LABELS:
                self.field_widgets[key].delete("1.0", "end")
            self._refresh_list()
            if self.on_change:
                self.on_change()

    def _reset_ids(self):
        if not messagebox.askyesno(
            "Reset IDs",
            "Do you want to reset prompt numbering? "
            "IDs will be sequentially reassigned starting from 1."
        ):
            return

        count = self.db.reset_ids()
        if count > 0:
            self.current_id = None
            self.id_display.configure(text="No prompt selected")
            for key, _ in self._FIELD_LABELS:
                self.field_widgets[key].delete("1.0", "end")
            self._refresh_list()
            if self.on_change:
                self.on_change()
            messagebox.showinfo("Success", f"{count} prompt ID(s) have been reset.")
        else:
            messagebox.showinfo("Info", "The database is empty, nothing to reset.")

    def _delete_range(self):
        start_raw = self.range_start_var.get().strip()
        end_raw = self.range_end_var.get().strip()
        if not start_raw or not end_raw:
            messagebox.showwarning(
                "Missing fields",
                "Enter the start ID and end ID of the range to delete."
            )
            return
        try:
            first_id = int(start_raw)
            last_id = int(end_raw)
        except ValueError:
            messagebox.showerror("Invalid ID", "IDs must be whole numbers.")
            return

        lo, hi = min(first_id, last_id), max(first_id, last_id)
        count = hi - lo + 1
        if not messagebox.askyesno(
            "Confirm deletion",
            f"Permanently delete prompts #{lo} to #{hi} "
            f"(up to {count} prompt(s), only existing ones will be affected)?"
        ):
            return

        deleted = self.db.delete_range(lo, hi)
        if deleted == 0:
            messagebox.showinfo("No deletion", "No prompts found in this ID range.")
            return

        # Si le prompt affiché à l'écran faisait partie de la plage supprimée,
        # on vide le formulaire pour ne pas laisser un ID fantôme affiché.
        if self.current_id is not None and lo <= self.current_id <= hi:
            self.current_id = None
            self.id_display.configure(text="No prompt selected")
            for key, _ in self._FIELD_LABELS:
                self.field_widgets[key].delete("1.0", "end")

        self._refresh_list()
        if self.on_change:
            self.on_change()
        messagebox.showinfo("Deleted", f"{deleted} prompt(s) deleted (IDs #{lo} to #{hi}).")


class CharacterBuilderPanel(ctk.CTkFrame):
    """
    Onglet "Character" : construction d'un personnage à partir d'attributs
    fixes choisis via des menus déroulants (genre, âge, couleur des yeux/
    peau/cheveux, coupe, accessoire) et de deux brouillons libres
    (vêtements, style) que le LLM développe et combine en une description
    de personnage unique, prête à l'emploi comme prompt.

    Les menus déroulants sont volontairement modifiables (state="normal") :
    ils proposent une liste de valeurs courantes pour aller vite, mais
    n'importe quelle valeur personnalisée peut être tapée à la place —
    utile pour les univers créatifs sortant des standards (Le Cabinet,
    Lovecraftien, biomécanique Giger, etc.).
    """

    # (clé d'attribut affiché au LLM, libellé UI, valeurs proposées dans le menu déroulant)
    # -> défini dans character_attributes.py (fichier externe, modifiable
    #    indépendamment de l'application principale).
    _ATTRIBUTE_FIELDS = CHARACTER_ATTRIBUTE_FIELDS

    def __init__(self, master, db: PromptDatabase, analyzer: "LocalPromptAnalyzer",
                 on_change: Optional[callable] = None):
        super().__init__(master, fg_color=UI["bg_main"], corner_radius=0)
        self.db = db
        self.analyzer = analyzer
        self.on_change = on_change
        self.attribute_vars: Dict[str, tk.StringVar] = {}
        self._build_ui()

    # -----------------------------------------------------------------------
    # UI
    # -----------------------------------------------------------------------
    def _build_ui(self):
        container = ctk.CTkFrame(self, fg_color="transparent")
        container.pack(expand=True, fill="both")

        # --- Colonne gauche : attributs fixes (menus déroulants) ---
        left = ctk.CTkScrollableFrame(
            container, width=300, fg_color=UI["bg_panel"], corner_radius=10,
            scrollbar_button_color=UI["bg_panel"], scrollbar_button_hover_color=UI["border"],
        )
        left.pack(side="left", fill="y", padx=(0, 16))

        ctk.CTkLabel(left, text="FIXED ATTRIBUTES", font=font(11, "bold"),
                     text_color=UI["text_faint"]).pack(padx=14, pady=(14, 10), anchor="w")

        for key, label, values in self._ATTRIBUTE_FIELDS:
            ctk.CTkLabel(left, text=label, font=font(11), text_color=UI["text_dim"]
                         ).pack(padx=14, pady=(6, 2), anchor="w")
            var = tk.StringVar(value="")
            combo = ctk.CTkComboBox(
                left, variable=var, values=values, state="normal", width=260,
                font=font(11), dropdown_font=font(11), corner_radius=8,
                fg_color=UI["bg_field"], border_color=UI["border"],
                button_color=UI["bg_field"], button_hover_color=UI["border"],
            )
            combo.pack(padx=14, pady=(0, 4))
            self.attribute_vars[key] = var

        ctk.CTkButton(
            left, text="🧹 Clear attributes", command=self._clear_attributes,
            font=font(10), height=28, corner_radius=8,
            fg_color=UI["accent_grey"], hover_color=UI["accent_grey_hover"], text_color=UI["text"],
        ).pack(padx=14, pady=(14, 16), fill="x")

        # --- Colonne droite : brouillons libres + résultat ---
        right = ctk.CTkFrame(container, fg_color="transparent")
        right.pack(side="left", expand=True, fill="both")

        ctk.CTkLabel(right, text="Clothing (draft — the LLM will add detail)",
                     font=font(11, "bold"), text_color=UI["text"]).pack(anchor="w", pady=(0, 4))
        self.clothing_box = ctk.CTkTextbox(
            right, height=70, wrap="word", font=font(11), corner_radius=10,
            fg_color=UI["bg_panel"], text_color=UI["text"], border_color=UI["border"], border_width=1,
        )
        self.clothing_box.pack(fill="x", pady=(0, 12))

        ctk.CTkLabel(right, text="Style / Aesthetic (draft — the LLM will add detail)",
                     font=font(11, "bold"), text_color=UI["text"]).pack(anchor="w", pady=(0, 4))
        self.style_box = ctk.CTkTextbox(
            right, height=70, wrap="word", font=font(11), corner_radius=10,
            fg_color=UI["bg_panel"], text_color=UI["text"], border_color=UI["border"], border_width=1,
        )
        self.style_box.pack(fill="x", pady=(0, 12))

        self.generate_btn = ctk.CTkButton(
            right, text="🎭  Generate Character Description", command=self._generate,
            font=font(13, "bold"), height=42, corner_radius=10,
            fg_color=UI["accent_purple"], hover_color=UI["accent_purple_hover"], text_color="#ffffff",
        )
        self.generate_btn.pack(fill="x", pady=(0, 12))

        result_header = ctk.CTkFrame(right, fg_color="transparent")
        result_header.pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(result_header, text="CHARACTER DESCRIPTION", font=font(11, "bold"),
                     text_color=UI["text"]).pack(side="left", anchor="w")
        ctk.CTkButton(
            result_header, text="📋 Copy", command=self._copy_result,
            fg_color=UI["accent_grey"], hover_color=UI["accent_grey_hover"],
            font=font(10, "bold"), corner_radius=8, height=26, width=80,
        ).pack(side="right", padx=(6, 0))
        ctk.CTkButton(
            result_header, text="💾 Save to DB", command=self._save_result,
            fg_color=UI["accent_green"], hover_color=UI["accent_green_hover"],
            font=font(10, "bold"), corner_radius=8, height=26, width=100,
        ).pack(side="right")

        self.result_box = ctk.CTkTextbox(
            right, wrap="word", font=font(12), corner_radius=10,
            fg_color=UI["bg_panel"], text_color="#d4d8e0", border_color=UI["border"], border_width=1,
        )
        self.result_box.pack(expand=True, fill="both")

    def _clear_attributes(self):
        for var in self.attribute_vars.values():
            var.set("")

    # -----------------------------------------------------------------------
    # Génération IA — combine attributs fixes + brouillons vêtements/style
    # -----------------------------------------------------------------------
    def _generate(self):
        attributes = {
            label: self.attribute_vars[key].get()
            for key, label, _ in self._ATTRIBUTE_FIELDS
        }
        clothing = self.clothing_box.get("1.0", "end-1c")
        style = self.style_box.get("1.0", "end-1c")

        self.generate_btn.configure(state="disabled", text="⏳ Generating...")
        threading.Thread(
            target=self._run_generate, args=(attributes, clothing, style), daemon=True
        ).start()

    def _run_generate(self, attributes: Dict[str, str], clothing: str, style: str):
        result, error = self.analyzer.generate_character_description(attributes, clothing, style)
        self.after(0, lambda: self._apply_result(result, error))

    def _apply_result(self, result: Optional[str], error: Optional[str]):
        self.generate_btn.configure(state="normal", text="🎭  Generate Character Description")
        if not result:
            messagebox.showerror(
                "Generation failed",
                error or "The LLM did not return a usable suggestion."
            )
            return
        self.result_box.delete("1.0", "end")
        self.result_box.insert("1.0", result)
        _log_queue.put("Character description generated.")

    # -----------------------------------------------------------------------
    # Copie / sauvegarde
    # -----------------------------------------------------------------------
    def _copy_result(self):
        text = self.result_box.get("1.0", "end-1c").strip()
        if not text:
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update()
        _log_queue.put("Character description copied to clipboard.")

    def _save_result(self):
        text = self.result_box.get("1.0", "end-1c").strip()
        if not text:
            messagebox.showwarning("Empty", "Generate a character description first.")
            return
        saved = self.db.save_prompt({"subject": text, "raw_text": text})
        if saved:
            messagebox.showinfo("Saved", "Character description saved to the database.")
            if self.on_change:
                self.on_change()
        else:
            messagebox.showwarning(
                "Not saved",
                "This description looks like a duplicate of an existing entry, so it was not saved again."
            )


class AdvancedSettingsWindow(ctk.CTkToplevel):
    """
    Fenêtre de réglage manuel des paramètres coûteux en VRAM : num_ctx et
    num_predict des 4 appels Ollama (détection, structuration, complétion de
    champ, vision), taille max du contexte roman, taille des blocs de
    lecture, nombre de workers parallèles (texte et vision).

    Valider ici (bouton "Appliquer") bascule immédiatement l'application sur
    le profil "Personnalisé" via set_custom_values(), qui met à jour les
    variables globales lues par tout le reste du programme et persiste le
    choix dans settings_vram.json.
    """

    _FIELDS = [
        ("num_ctx_detect", "Detection (Pass 1) — num_ctx"),
        ("num_predict_detect", "Detection (Pass 1) — num_predict"),
        ("num_ctx_analyze", "Structuring (Pass 2) — num_ctx"),
        ("num_predict_analyze", "Structuring (Pass 2) — num_predict"),
        ("num_ctx_vision", "Image analysis / Vision — num_ctx"),
        ("num_predict_vision", "Image analysis / Vision — num_predict"),
        ("num_ctx_fill", "Field completion (DB editor) — num_ctx"),
        ("num_predict_fill", "Field completion (DB editor) — num_predict"),
        ("num_ctx_enhance", "Enhance prompt (DB editor) — num_ctx"),
        ("num_predict_enhance", "Enhance prompt (DB editor) — num_predict"),
        ("book_context_max_chars", "Novel context — max size (characters)"),
        ("lines_per_batch", "Raw lines read per block"),
        ("max_workers", "Parallel workers (text)"),
        ("vision_max_workers", "Parallel workers (vision)"),
    ]

    def __init__(self, master, on_applied=None):
        super().__init__(master)
        self.title("Advanced Settings — VRAM Profile")
        self.geometry("460x820")
        self.configure(fg_color=UI["bg_main"])
        self.transient(master)
        self.grab_set()
        self._on_applied = on_applied
        self._entries: Dict[str, ctk.CTkEntry] = {}

        current = _values_for_profile(CURRENT_PROFILE)

        scroll = ctk.CTkScrollableFrame(self, fg_color=UI["bg_main"])
        scroll.pack(fill="both", expand=True, padx=16, pady=(16, 8))

        # --- Connexion Ollama (URL + mode d'API) ----------------------------
        ctk.CTkLabel(scroll, text="OLLAMA CONNECTION", font=font(10, "bold"),
                     text_color=UI["text_faint"]).pack(anchor="w", pady=(0, 6))

        ctk.CTkLabel(scroll, text="Ollama base URL", font=font(11), text_color=UI["text"]).pack(
            anchor="w", pady=(6, 2)
        )
        self._url_entry = ctk.CTkEntry(
            scroll, font=font(11), corner_radius=8,
            fg_color=UI["bg_field"], border_color=UI["border"], width=400,
            placeholder_text=DEFAULT_OLLAMA_BASE_URL,
        )
        self._url_entry.insert(0, OLLAMA_BASE_URL)
        self._url_entry.pack(anchor="w", fill="x")

        ctk.CTkLabel(scroll, text="API mode", font=font(11), text_color=UI["text"]).pack(
            anchor="w", pady=(10, 2)
        )
        self._api_mode_var = tk.StringVar(
            value="OpenAI-compatible (/v1/chat/completions)" if API_MODE == "openai"
            else "Native Ollama (/api/generate)"
        )
        ctk.CTkOptionMenu(
            scroll, variable=self._api_mode_var,
            values=["Native Ollama (/api/generate)", "OpenAI-compatible (/v1/chat/completions)"],
            font=font(11), fg_color=UI["bg_field"], button_color=UI["accent_blue"],
            button_hover_color=UI["accent_blue_hover"], dropdown_fg_color=UI["bg_field"],
        ).pack(anchor="w", fill="x")

        ctk.CTkLabel(
            scroll,
            text="Native mode gives full access to VRAM-related options "
                 "(num_ctx, repeat_penalty...). OpenAI-compatible mode uses "
                 "Ollama's /v1/chat/completions gateway (same protocol as "
                 "llama.cpp and other OpenAI-style servers) but does not "
                 "carry num_ctx/repeat_penalty — Ollama then falls back to "
                 "the model's default context size.",
            font=font(10), text_color=UI["text_faint"], wraplength=400, justify="left",
        ).pack(anchor="w", pady=(4, 4))

        ctk.CTkButton(
            scroll, text="🔌  Test connection", command=self._test_connection,
            font=font(11, "bold"), fg_color=UI["accent_grey"], hover_color=UI["accent_grey_hover"],
            corner_radius=8, height=32, width=180,
        ).pack(anchor="w", pady=(4, 4))
        self._conn_status = ctk.CTkLabel(scroll, text="", font=font(10), text_color=UI["text_dim"])
        self._conn_status.pack(anchor="w", pady=(0, 10))

        ctk.CTkFrame(scroll, height=1, fg_color=UI["border"]).pack(fill="x", pady=(4, 14))

        # --- Profil VRAM ------------------------------------------------------
        ctk.CTkLabel(scroll, text="VRAM PROFILE", font=font(10, "bold"),
                     text_color=UI["text_faint"]).pack(anchor="w", pady=(0, 6))

        ctk.CTkLabel(
            scroll,
            text="Fine-tune each parameter if none of the preset profiles "
                 "exactly matches your graphics card. num_ctx/num_predict "
                 "values that are too high for your available VRAM will "
                 "slow down or crash Ollama (falling back to system RAM, "
                 "or even causing a memory error).",
            font=font(11), text_color=UI["text_dim"], wraplength=400, justify="left",
        ).pack(anchor="w", pady=(0, 14))

        for key, label in self._FIELDS:
            ctk.CTkLabel(scroll, text=label, font=font(11), text_color=UI["text"]).pack(
                anchor="w", pady=(6, 2)
            )
            entry = ctk.CTkEntry(
                scroll, font=font(11), corner_radius=8,
                fg_color=UI["bg_field"], border_color=UI["border"], width=200,
            )
            entry.insert(0, str(current.get(key, "")))
            entry.pack(anchor="w")
            self._entries[key] = entry

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(0, 16))
        ctk.CTkButton(
            btn_row, text="Apply", command=self._apply,
            font=font(13, "bold"), fg_color=UI["accent_green"], hover_color=UI["accent_green_hover"],
            text_color="#ffffff", corner_radius=10, height=40,
        ).pack(side="left", expand=True, fill="x", padx=(0, 6))
        ctk.CTkButton(
            btn_row, text="Cancel", command=self.destroy,
            font=font(13), fg_color=UI["accent_grey"], hover_color=UI["accent_grey_hover"],
            text_color="#ffffff", corner_radius=10, height=40,
        ).pack(side="left", expand=True, fill="x", padx=(6, 0))

    def _resolve_api_mode(self) -> str:
        return "openai" if self._api_mode_var.get().startswith("OpenAI") else "native"

    def _test_connection(self):
        """Interroge /api/tags sur l'URL saisie (pas encore appliquée) pour
        vérifier qu'Ollama répond, sans attendre que l'utilisateur clique sur
        Apply."""
        url = self._url_entry.get().strip().rstrip("/") or DEFAULT_OLLAMA_BASE_URL
        self._conn_status.configure(text="Connecting...", text_color=UI["text_dim"])
        self.update_idletasks()
        try:
            resp = requests.get(f"{url}/api/tags", timeout=5)
            resp.raise_for_status()
            count = len(resp.json().get("models", []))
            self._conn_status.configure(
                text=f"✓ Connected — {count} model(s) found.", text_color=UI["accent_green"]
            )
        except Exception as e:
            self._conn_status.configure(text=f"✗ Connection failed: {e}", text_color=UI["accent_red"])

    def _apply(self):
        values = {}
        for key, label in self._FIELDS:
            raw = self._entries[key].get().strip()
            try:
                value = int(raw)
                if value <= 0:
                    raise ValueError
            except ValueError:
                messagebox.showerror("Invalid value", f'"{label}" must be a positive integer.')
                return
            values[key] = value

        apply_ollama_config(self._url_entry.get().strip(), self._resolve_api_mode())
        set_custom_values(values)
        if self._on_applied:
            self._on_applied()
        self.destroy()


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Prompt Architect Pro — RTX 5090 Ultra-Long Edition")
        self.geometry("1280x1180")
        self.configure(fg_color=UI["bg_main"])
        self.db = self._open_startup_db()
        self.analyzer = LocalPromptAnalyzer(MODEL_NAME, VISION_MODEL_NAME)
        self._build_ui()
        self._refresh_model_lists()
        self._update_profile_status_label()
        self._update_stats()
        self._poll_log_queue()

        # Intercepter la fermeture de la fenêtre pour fermer proprement la DB (checkpoint WAL)
        self.protocol("WM_DELETE_WINDOW", self._on_closing)

    @staticmethod
    def _open_startup_db() -> "PromptDatabase":
        """Ouvre la base mémorisée lors de la dernière session (LAST_DB_PATH).
        Si ce fichier n'est plus accessible, retombe sur la base par défaut
        (DB_NAME) pour ne jamais bloquer le démarrage."""
        try:
            return PromptDatabase(LAST_DB_PATH)
        except Exception as e:
            print(f"[DB] Impossible d'ouvrir {LAST_DB_PATH} ({e}), retour à {DB_NAME}.")
            return PromptDatabase(DB_NAME)

    def _on_closing(self):
        """Nettoyage final avant la sortie complète de l'application."""
        self.db.close()
        self.destroy()

    # -----------------------------------------------------------------------
    # Database load / save-as
    # -----------------------------------------------------------------------
    def _swap_active_db(self, new_path: str):
        """Ferme proprement la base courante et ouvre `new_path` à la place,
        en rebranchant les panneaux qui gardent une référence à la DB, et
        mémorise ce chemin pour le rechargement automatique au prochain
        démarrage."""
        self.db.close()
        self.db = PromptDatabase(new_path)

        self.editor_panel.db = self.db
        self.editor_panel._show_all()

        self.character_panel.db = self.db

        self._update_stats()
        save_last_db_path(new_path)

    def _new_database(self):
        """Crée une base de données vide sous un nouveau nom choisi par
        l'utilisateur et en fait la base active (l'ancienne base n'apparaît
        plus dans l'onglet Database)."""
        name = simpledialog.askstring(
            "New database",
            "Name of the new database (without extension):",
            parent=self,
        )
        if name is None:
            return
        name = name.strip()
        if not name:
            return
        if not name.lower().endswith(".db"):
            name += ".db"

        invalid_chars = set('/\\:*?"<>|')
        if any(c in invalid_chars for c in name):
            messagebox.showerror(
                "Invalid name", 'The name cannot contain any of: / \\ : * ? " < > |'
            )
            return

        base_dir = os.path.dirname(self.db.db_path) or "."
        new_path = os.path.join(base_dir, name)

        if os.path.exists(new_path):
            messagebox.showerror(
                "Already exists",
                f'A database named "{name}" already exists.\nChoose a different name.',
            )
            return

        try:
            self._swap_active_db(new_path)
            _log_queue.put(f"New database created: {new_path}")
        except Exception as e:
            messagebox.showerror("Creation failed", f"Could not create this database:\n{e}")

    def _load_database(self):
        """Charge une banque de données (.db) existante et en fait la base active."""
        file_path = filedialog.askopenfilename(
            title="Load a database",
            filetypes=[("SQLite database", "*.db"), ("All files", "*.*")],
        )
        if not file_path:
            return
        try:
            self._swap_active_db(file_path)
            _log_queue.put(f"Database loaded: {file_path}")
        except Exception as e:
            messagebox.showerror("Load failed", f"Could not open this database:\n{e}")

    def _save_database_as(self):
        """Enregistre une copie de la base active sous le nom/emplacement choisi,
        puis bascule dessus (comportement type 'Enregistrer sous')."""
        file_path = filedialog.asksaveasfilename(
            title="Save database as",
            defaultextension=".db",
            filetypes=[("SQLite database", "*.db"), ("All files", "*.*")],
            initialfile=os.path.basename(self.db.db_path),
        )
        if not file_path:
            return
        try:
            # Force un checkpoint WAL pour que toutes les données soient bien
            # dans le fichier .db principal avant la copie.
            with self.db.lock:
                self.db._conn.execute("PRAGMA wal_checkpoint(FULL)")
            shutil.copy2(self.db.db_path, file_path)
            self._swap_active_db(file_path)
            _log_queue.put(f"Database saved as: {file_path}")
            messagebox.showinfo("Saved", f"Database saved as:\n{file_path}")
        except Exception as e:
            messagebox.showerror("Save failed", f"Could not save this database:\n{e}")

    # -----------------------------------------------------------------------
    # UI helpers
    # -----------------------------------------------------------------------
    @staticmethod
    def _section_label(parent, text):
        return ctk.CTkLabel(parent, text=text, font=font(10, "bold"),
                             text_color=UI["text_faint"], anchor="w")

    @staticmethod
    def _separator(parent):
        return ctk.CTkFrame(parent, height=1, fg_color=UI["border"])

    @staticmethod
    def _action_button(parent, text, command, color_key, hover_key, height=42):
        return ctk.CTkButton(
            parent, text=text, command=command, font=font(13, "bold"),
            fg_color=UI[color_key], hover_color=UI[hover_key],
            text_color="#ffffff", corner_radius=10, height=height,
        )

    # -----------------------------------------------------------------------
    # Profil matériel (VRAM)
    # -----------------------------------------------------------------------
    def _update_profile_status_label(self):
        """Affiche un résumé compact des valeurs actuellement appliquées,
        pour vérifier d'un coup d'œil ce que le profil sélectionné implique."""
        self.profile_status_label.configure(
            text=(f"num_ctx analyze/vision: {NUM_CTX_ANALYZE}/{NUM_CTX_VISION} · "
                  f"text/vision workers: {MAX_WORKERS}/{VISION_MAX_WORKERS} · "
                  f"read block: {LINES_PER_BATCH} lines · "
                  f"max novel context: {BOOK_CONTEXT_MAX_CHARS} chars.")
        )

    def _on_profile_change(self, selected_label: str):
        key = self._profile_labels.get(selected_label)
        if key is None:
            return
        if key == CUSTOM_PROFILE_KEY:
            # Choisir "Personnalisé" dans la liste ouvre directement les
            # réglages avancés plutôt que d'appliquer des valeurs figées :
            # tant qu'aucun réglage manuel n'a été validé, on reste sur le
            # profil précédent.
            self._open_advanced_settings()
            self.profile_var.set(self._profile_keys_to_labels.get(CURRENT_PROFILE, selected_label))
            return
        apply_profile(key)
        self._update_profile_status_label()
        _log_queue.put(f"Hardware profile changed: {selected_label}")

    def _open_advanced_settings(self):
        AdvancedSettingsWindow(self, on_applied=self._on_advanced_settings_applied)

    def _on_advanced_settings_applied(self):
        self.profile_var.set(self._profile_keys_to_labels[CUSTOM_PROFILE_KEY])
        self._update_profile_status_label()
        _log_queue.put("Advanced settings applied (profile: Custom).")

    # -----------------------------------------------------------------------
    # UI
    # -----------------------------------------------------------------------
    def _build_ui(self):
        # ------------------------------------------------------------- SIDEBAR
        sidebar = ctk.CTkScrollableFrame(
            self, width=300, fg_color=UI["bg_sidebar"], corner_radius=0,
            scrollbar_button_color=UI["bg_sidebar"],
            scrollbar_button_hover_color=UI["border"],
        )
        sidebar.pack(side="left", fill="y")

        ctk.CTkLabel(sidebar, text="Prompt Architect Pro", font=font(16, "bold"),
                     text_color=UI["text"]).pack(pady=(20, 4), padx=20, anchor="w")
        self.stats_label = ctk.CTkLabel(sidebar, text="Prompts: 0", font=font(11),
                                         text_color=UI["text_dim"])
        self.stats_label.pack(pady=(0, 15), padx=20, anchor="w")

        self._section_label(sidebar, "DATABASE").pack(padx=20, pady=(0, 8), anchor="w")

        self.db_path_label = ctk.CTkLabel(
            sidebar, text="", font=font(9), text_color=UI["text_faint"],
            wraplength=260, justify="left",
        )
        self.db_path_label.pack(padx=20, pady=(0, 6), anchor="w")

        db_btn_row = ctk.CTkFrame(sidebar, fg_color="transparent")
        db_btn_row.pack(padx=20, pady=(0, 15), fill="x")
        db_btn_row.grid_columnconfigure((0, 1, 2), weight=1)

        ctk.CTkButton(
            db_btn_row, text="🆕 New", command=self._new_database,
            font=font(11), height=32, corner_radius=8,
            fg_color=UI["bg_field"], hover_color=UI["border"], text_color=UI["text"],
        ).grid(row=0, column=0, padx=(0, 4), sticky="ew")

        ctk.CTkButton(
            db_btn_row, text="📂 Load", command=self._load_database,
            font=font(11), height=32, corner_radius=8,
            fg_color=UI["bg_field"], hover_color=UI["border"], text_color=UI["text"],
        ).grid(row=0, column=1, padx=4, sticky="ew")

        ctk.CTkButton(
            db_btn_row, text="💾 Save as...", command=self._save_database_as,
            font=font(11), height=32, corner_radius=8,
            fg_color=UI["bg_field"], hover_color=UI["border"], text_color=UI["text"],
        ).grid(row=0, column=2, padx=(4, 0), sticky="ew")

        self._separator(sidebar).pack(fill="x", padx=20, pady=(0, 15))

        self._section_label(sidebar, "HARDWARE PROFILE (VRAM)").pack(padx=20, pady=(0, 8), anchor="w")

        # Libellé affiché <-> clé de profil (8gb/12gb/16gb/24gb/32gb/custom).
        self._profile_labels = {
            HARDWARE_PROFILES[k]["label"]: k for k in ("8gb", "12gb", "16gb", "24gb", "32gb")
        }
        self._profile_labels["Custom (manual settings)"] = CUSTOM_PROFILE_KEY
        self._profile_keys_to_labels = {v: k for k, v in self._profile_labels.items()}

        self.profile_var = tk.StringVar(
            value=self._profile_keys_to_labels.get(
                CURRENT_PROFILE, self._profile_keys_to_labels[DEFAULT_PROFILE_KEY]
            )
        )
        self.profile_combo = ctk.CTkComboBox(
            sidebar, variable=self.profile_var, state="readonly", width=260,
            values=list(self._profile_labels.keys()),
            font=font(11), dropdown_font=font(11), corner_radius=8,
            fg_color=UI["bg_field"], border_color=UI["border"],
            button_color=UI["bg_field"], button_hover_color=UI["border"],
            command=self._on_profile_change,
        )
        self.profile_combo.pack(padx=20, pady=(4, 6))

        self.profile_status_label = ctk.CTkLabel(
            sidebar, text="", font=font(9), text_color=UI["text_faint"],
            wraplength=260, justify="left",
        )
        self.profile_status_label.pack(padx=20, pady=(0, 8), anchor="w")

        ctk.CTkButton(
            sidebar, text="⚙️  Advanced settings", command=self._open_advanced_settings,
            font=font(11), height=32, corner_radius=8,
            fg_color=UI["bg_field"], hover_color=UI["border"], text_color=UI["text"],
        ).pack(padx=20, pady=(0, 5), fill="x")

        self._separator(sidebar).pack(fill="x", padx=20, pady=15)

        self._section_label(sidebar, "MODELS").pack(padx=20, pady=(0, 8), anchor="w")

        ctk.CTkLabel(sidebar, text="Text / structuring", font=font(10),
                     text_color=UI["text_dim"]).pack(padx=20, anchor="w")
        self.text_model_var = tk.StringVar(value=self.analyzer.model)
        self.text_model_combo = ctk.CTkComboBox(
            sidebar, variable=self.text_model_var, state="readonly", width=260,
            font=font(11), dropdown_font=font(11), corner_radius=8,
            fg_color=UI["bg_field"], border_color=UI["border"],
            button_color=UI["bg_field"], button_hover_color=UI["border"],
            command=self._on_text_model_change,
        )
        self.text_model_combo.pack(padx=20, pady=(4, 12))

        ctk.CTkLabel(sidebar, text="Vision (images)", font=font(10),
                     text_color=UI["text_dim"]).pack(padx=20, anchor="w")
        self.vision_model_var = tk.StringVar(value=self.analyzer.vision_model)
        self.vision_model_combo = ctk.CTkComboBox(
            sidebar, variable=self.vision_model_var, state="readonly", width=260,
            font=font(11), dropdown_font=font(11), corner_radius=8,
            fg_color=UI["bg_field"], border_color=UI["border"],
            button_color=UI["bg_field"], button_hover_color=UI["border"],
            command=self._on_vision_model_change,
        )
        self.vision_model_combo.pack(padx=20, pady=(4, 10))

        ctk.CTkButton(
            sidebar, text="🔄  Refresh list", command=self._refresh_model_lists,
            font=font(11), height=32, corner_radius=8,
            fg_color=UI["bg_field"], hover_color=UI["border"], text_color=UI["text"],
        ).pack(padx=20, pady=(0, 5), fill="x")

        self._separator(sidebar).pack(fill="x", padx=20, pady=15)
        self._action_button(sidebar, "📁  Analyze .txt", self._load_file,
                             "accent_blue", "accent_blue_hover").pack(padx=20, pady=6, fill="x")

        self._separator(sidebar).pack(fill="x", padx=20, pady=15)
        self._section_label(sidebar, "NOVEL CONTEXT").pack(padx=20, pady=(0, 8), anchor="w")
        self.context_status_label = ctk.CTkLabel(
            sidebar, text="No context loaded", font=font(10),
            text_color=UI["text_dim"], wraplength=260, justify="left",
        )
        self.context_status_label.pack(padx=20, pady=(0, 8), anchor="w")
        self._action_button(sidebar, "📖  Load Context (sum/chars/locs)",
                             self._load_book_context,
                             "accent_purple", "accent_purple_hover").pack(padx=20, pady=5, fill="x")
        self._action_button(sidebar, "🚫  Remove Context", self._clear_book_context,
                             "accent_red", "accent_red_hover", height=32).pack(padx=20, pady=(0, 6), fill="x")

        self._separator(sidebar).pack(fill="x", padx=20, pady=15)
        self._section_label(sidebar, "IMAGE ANALYSIS").pack(padx=20, pady=(0, 8), anchor="w")
        self._action_button(sidebar, "🖼️  Analyze an Image", self._load_single_image,
                             "accent_purple", "accent_purple_hover").pack(padx=20, pady=5, fill="x")
        self._action_button(sidebar, "📂  Analyze a Folder (Batch)", self._load_image_batch,
                             "accent_purple", "accent_purple_hover").pack(padx=20, pady=5, fill="x")

        self._separator(sidebar).pack(fill="x", padx=20, pady=15)
        self._action_button(sidebar, "🎲  Generate Hybrid Mix", self._generate_mix,
                             "accent_green", "accent_green_hover").pack(padx=20, pady=6, fill="x")
        self._action_button(sidebar, "🗂️  Database (Editor)", self._goto_db_editor,
                             "accent_orange", "accent_orange_hover").pack(padx=20, pady=6, fill="x")
        self._action_button(sidebar, "🗑️  Clear Screen", self._clear_display,
                             "accent_red", "accent_red_hover", height=36).pack(padx=20, pady=(6, 20), fill="x")

        # -------------------------------------------------------------- MAIN
        # Onglets : "Analyse" (résultat JSON + journal, comportement d'origine)
        # et "Base de données" (ex-fenêtre séparée, désormais intégrée).
        self.tabview = ctk.CTkTabview(
            self, fg_color=UI["bg_main"], corner_radius=10,
            segmented_button_fg_color=UI["bg_panel"],
            segmented_button_selected_color=UI["accent_blue"],
            segmented_button_selected_hover_color=UI["accent_blue_hover"],
            segmented_button_unselected_color=UI["bg_panel"],
            segmented_button_unselected_hover_color=UI["border"],
            text_color=UI["text"],
        )
        self.tabview.pack(side="right", expand=True, fill="both", padx=24, pady=22)

        tab_analyse = self.tabview.add("📊  Analysis")
        tab_db = self.tabview.add("🗂️  Database")
        tab_character = self.tabview.add("🎭  Character")

        # --- Onglet Analyse -------------------------------------------------
        display_header = ctk.CTkFrame(tab_analyse, fg_color="transparent")
        display_header.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(display_header, text="ANALYSIS RESULT (JSON)", font=font(12, "bold"),
                     text_color=UI["text"]).pack(side="left", anchor="w")
        ctk.CTkButton(
            display_header, text="📋 Copy", command=self._copy_display_to_clipboard,
            fg_color=UI["accent_grey"], hover_color=UI["accent_grey_hover"],
            font=font(10, "bold"), corner_radius=8, height=26, width=80,
        ).pack(side="right")
        self.display = ctk.CTkTextbox(
            tab_analyse, wrap="word", font=mono_font(12), corner_radius=10,
            fg_color=UI["bg_panel"], text_color="#d4d8e0", border_color=UI["border"],
            border_width=1,
        )
        self.display.pack(expand=True, fill="both", pady=(0, 16))

        ctk.CTkLabel(tab_analyse, text="LOG", font=font(10, "bold"),
                     text_color=UI["text_faint"]).pack(anchor="w", pady=(0, 6))
        self.log_area = ctk.CTkTextbox(
            tab_analyse, height=170, font=mono_font(10), corner_radius=10,
            fg_color=UI["bg_panel"], text_color=UI["text_dim"], border_color=UI["border"],
            border_width=1, state="disabled",
        )
        self.log_area.pack(fill="x")

        # --- Onglet Base de données ------------------------------------------
        # Panneau construit une seule fois au démarrage (et pas à chaque clic
        # comme l'ancienne fenêtre) : la recherche/l'édition en cours reste
        # intacte si on va consulter le journal puis qu'on revient dessus.
        self.editor_panel = PromptEditorPanel(
            tab_db, self.db, self.analyzer, on_change=self._update_stats
        )
        self.editor_panel.pack(expand=True, fill="both")

        # --- Onglet Character -------------------------------------------------
        self.character_panel = CharacterBuilderPanel(
            tab_character, self.db, self.analyzer, on_change=self._update_stats
        )
        self.character_panel.pack(expand=True, fill="both")

    # -----------------------------------------------------------------------
    # Thread-safe logging
    # -----------------------------------------------------------------------
    def _enqueue_log(self, message: str):
        _log_queue.put(message)

    def _poll_log_queue(self):
        try:
            for _ in range(20):
                msg = _log_queue.get_nowait()
                if msg == "__DONE__":
                    messagebox.showinfo("Success", "Processing complete!")
                    self._update_stats()
                else:
                    self._write_log(msg)
        except queue.Empty:
            pass
        self.after(100, self._poll_log_queue)

    def _write_log(self, message: str):
        self.log_area.configure(state="normal")
        self.log_area.insert("end", f"[{time.strftime('%H:%M:%S')}] {message}\n")
        self.log_area.see("end")
        self.log_area.configure(state="disabled")

    def _update_stats(self):
        self.stats_label.configure(text=f"Database: {self.db.get_count()} prompts")
        self.db_path_label.configure(text=os.path.basename(self.db.db_path))

    def _refresh_model_lists(self):
        """
        Interroge Ollama pour peupler les deux menus déroulants (texte /
        vision) avec tous les modèles actuellement installés. Si Ollama est
        injoignable, on ne bloque pas l'UI : on retombe sur les modèles
        actuellement sélectionnés pour que les menus restent utilisables.
        """
        models = list_ollama_models()
        if not models:
            self._write_log("Ollama unreachable: could not refresh the model "
                             "list (menus limited to the currently selected models).")
        combined = sorted(set(models) | {self.analyzer.model, self.analyzer.vision_model})
        self.text_model_combo.configure(values=combined)
        self.vision_model_combo.configure(values=combined)

    def _on_text_model_change(self, choice=None):
        self.analyzer.model = self.text_model_var.get()
        self._write_log(f"Text/structuring model changed: {self.analyzer.model}")

    def _on_vision_model_change(self, choice=None):
        self.analyzer.vision_model = self.vision_model_var.get()
        self._write_log(f"Vision model changed: {self.analyzer.vision_model}")

    def _clear_display(self):
        self.display.delete("1.0", "end")

    def _copy_display_to_clipboard(self):
        text = self.display.get("1.0", "end-1c").strip()
        if not text:
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update()
        self._write_log("Analysis result copied to clipboard.")

    def _goto_db_editor(self):
        """Bascule vers l'onglet de gestion de la base (affichage / recherche / édition)."""
        self.tabview.set("🗂️  Database")

    # -----------------------------------------------------------------------
    # Features
    # -----------------------------------------------------------------------
    def _generate_mix(self):
        mix = self.db.get_random_elements()
        if not mix:
            messagebox.showwarning("Empty", "The database is empty.")
            return
        full_string = (
            f"{mix['subject']}. {mix['environment']}. {mix['style']}. "
            f"{mix['lighting']}. {mix['technical']}"
        )
        output = {"random_mix": mix, "prompt_complet": full_string}
        self._clear_display()
        self.display.insert("1.0", json.dumps(output, indent=4, ensure_ascii=False))
        self._write_log("Mix generated from the long segments.")

    # -----------------------------------------------------------------------
    # Contexte du roman (résumé + personnages + lieux) — fichier .txt à part,
    # injecté dans les Passe 1 / Passe 2 pour améliorer la cohérence des
    # prompts extraits (voir LocalPromptAnalyzer._context_section).
    # -----------------------------------------------------------------------
    def _load_book_context(self):
        file_path = filedialog.askopenfilename(
            title="Choose the context file (summary, characters, locations)",
            filetypes=[("Text files", "*.txt")]
        )
        if not file_path:
            return

        content = ""
        for enc in ['utf-8', 'latin-1', 'cp1252']:
            try:
                with open(file_path, 'r', encoding=enc) as f:
                    content = f.read()
                break
            except UnicodeDecodeError:
                continue

        if not content.strip():
            messagebox.showwarning("Empty", "The context file is empty or unreadable.")
            return

        truncated = self.analyzer.set_book_context(content)
        n_chars = len(self.analyzer.book_context)
        status = f"Context loaded: {os.path.basename(file_path)} ({n_chars} chars.)"
        if truncated:
            status += f"\n⚠ Truncated to {BOOK_CONTEXT_MAX_CHARS} characters."
        self.context_status_label.configure(text=status)

        self._write_log(
            f"Novel context loaded from {os.path.basename(file_path)} "
            f"({n_chars} characters)" + (" — truncated." if truncated else ".")
        )
        if truncated:
            self._write_log(
                "Tip: keep this file concise (summary + character/location "
                "sheets) rather than the full novel, to leave as much room "
                "as possible for the text being analyzed itself."
            )

    def _clear_book_context(self):
        self.analyzer.clear_book_context()
        self.context_status_label.configure(text="No context loaded")
        self._write_log("Novel context removed.")

    # -----------------------------------------------------------------------
    # Chargement fichier — nouvelle logique : blocs de 200 lignes brutes
    # -----------------------------------------------------------------------
    def _load_file(self):
        file_path = filedialog.askopenfilename(filetypes=[("Text files", "*.txt")])
        if not file_path:
            return
        self._write_log(f"Reading file: {os.path.basename(file_path)}")

        content = ""
        for enc in ['utf-8', 'latin-1', 'cp1252']:
            try:
                with open(file_path, 'r', encoding=enc) as f:
                    content = f.read()
                break
            except UnicodeDecodeError:
                continue

        if not content:
            self._write_log("Error: unable to read the file.")
            return

        # Découpage en blocs de LINES_PER_BATCH lignes brutes, avec plafond
        # de caractères par bloc (split_into_blocks) : sans lui, un fichier à
        # lignes très longues dépassait num_ctx_detect et Ollama tronquait
        # silencieusement le prompt (prompts perdus sans erreur).
        # ~3 caractères/token pour de l'anglais, moins les instructions de
        # détection (prompt + schéma JSON) et une marge de sécurité.
        max_block_chars = max(4000, (NUM_CTX_DETECT - 2048) * 3)
        all_lines = content.splitlines()
        blocks = split_into_blocks(content, LINES_PER_BATCH, max_block_chars)

        self._write_log(
            f"{len(all_lines)} lines read → {len(blocks)} block(s) "
            f"(max {LINES_PER_BATCH} lines / {max_block_chars} chars per block)."
        )
        threading.Thread(
            target=self._run_two_pass_analysis,
            args=(blocks,),
            daemon=True
        ).start()

    # -----------------------------------------------------------------------
    # Analyse d'images — une image unique
    # -----------------------------------------------------------------------
    def _load_single_image(self):
        file_path = filedialog.askopenfilename(
            title="Choose an image",
            filetypes=[
                ("Images", " ".join(f"*{ext}" for ext in sorted(IMAGE_EXTENSIONS))),
                ("All files", "*.*"),
            ]
        )
        if not file_path:
            return
        self._write_log(f"Image selected: {os.path.basename(file_path)}")
        threading.Thread(
            target=self._run_image_analysis,
            args=([file_path],),
            daemon=True
        ).start()

    # -----------------------------------------------------------------------
    # Analyse d'images — dossier complet, scan récursif
    # -----------------------------------------------------------------------
    def _load_image_batch(self):
        dir_path = filedialog.askdirectory(title="Choose an image folder")
        if not dir_path:
            return

        image_paths = []
        for root, _dirs, files in os.walk(dir_path):
            for fname in files:
                if os.path.splitext(fname)[1].lower() in IMAGE_EXTENSIONS:
                    image_paths.append(os.path.join(root, fname))
        image_paths.sort()

        if not image_paths:
            messagebox.showinfo("Empty", "No images found in this folder (or its subfolders).")
            return

        self._write_log(
            f"Folder: {os.path.basename(dir_path)} → {len(image_paths)} image(s) found "
            f"(recursive search)."
        )
        threading.Thread(
            target=self._run_image_analysis,
            args=(image_paths,),
            daemon=True
        ).start()

    # -----------------------------------------------------------------------
    # Traitement commun image unique / batch
    # -----------------------------------------------------------------------
    def _worker_process_image(self, image_path: str, p_id: int, total: int) -> bool:
        """Analyzes a single image and attempts to save it to the database."""
        data = self.analyzer.analyze_image(image_path)
        fname = os.path.basename(image_path)
        if data and data.get('subject'):
            data['raw_text'] = f"[IMAGE] {image_path}"
            if self.db.save_prompt(data):
                _log_queue.put(f"Image {p_id}/{total} ({fname}): ✔ Saved.")
                return True
            else:
                _log_queue.put(f"Image {p_id}/{total} ({fname}): Duplicate ignored.")
        else:
            _log_queue.put(f"Image {p_id}/{total} ({fname}): Rejected (filter, JSON, or corruption).")
        return False

    def _run_image_analysis(self, image_paths: List[str]):
        """
        Analyse une liste d'images (1 ou N) avec le modèle vision local et
        enregistre chaque résultat valide en base, via le même pipeline de
        validation/sanitisation que l'analyse texte.
        """
        total = len(image_paths)
        total_saved = 0
        _log_queue.put(f"Vision analysis started — {total} image(s) to process "
                        f"(model: {self.analyzer.vision_model}).")

        with ThreadPoolExecutor(max_workers=VISION_MAX_WORKERS) as executor:
            futures = []
            for idx, img_path in enumerate(image_paths, start=1):
                futures.append(
                    executor.submit(self._worker_process_image, img_path, idx, total)
                )
            for f in futures:
                try:
                    if f.result():
                        total_saved += 1
                except Exception as e:
                    print(f"Image worker exception: {e}")

        self._unload_model(self.analyzer.vision_model)
        _log_queue.put("__DONE__")
        self.after(0, self._update_stats)

    # -----------------------------------------------------------------------
    # Traitement en 2 passes
    # -----------------------------------------------------------------------
    def _unload_model(self, model_name: Optional[str] = None):
        model_name = model_name or self.analyzer.model
        try:
            # Astuce de purge VRAM (keep_alive: 0) spécifique à l'API native
            # d'Ollama : on l'appelle toujours via /api/generate, même en
            # mode API_MODE == "openai", car ce champ ne fait pas partie du
            # schéma de chat OpenAI standard.
            requests.post(
                _native_generate_url(),
                json={"model": model_name, "keep_alive": 0},
                timeout=30
            )
            _log_queue.put(f">>> VRAM PURGE: Model '{model_name}' unloaded.")
            time.sleep(2)
        except Exception as e:
            print(f"Purge error: {e}")

    def _run_two_pass_analysis(self, blocks: List[str]):
        """
        Pour chaque bloc de 200 lignes brutes :
          Passe 1 — L'IA segmente le bloc en prompts distincts.
                    Critère : un lieu unique décrit = un prompt.
                    Les sauts de ligne ne sont PAS des séparateurs.
          Passe 2 — Chaque prompt détecté est structuré en JSON via _call_ollama.
        """
        total_detected = 0
        total_saved = 0
        global_prompt_id = 0

        for block_idx, block_text in enumerate(blocks):
            _log_queue.put(
                f"Block {block_idx + 1}/{len(blocks)} — Pass 1: semantic segmentation..."
            )

            # --- PASSE 1 : détection par lieu unique ---
            detected_segments = self.analyzer.detect_prompts_in_block(block_text)
            n = len(detected_segments)
            _log_queue.put(f"Block {block_idx + 1} — {n} prompt(s) detected.")
            total_detected += n

            if not detected_segments:
                continue

            # --- PASSE 2 : analyse structurée en parallèle ---
            _log_queue.put(
                f"Block {block_idx + 1} — Pass 2: JSON structuring ({n} prompts)..."
            )
            with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
                futures = []
                for seg_text in detected_segments:
                    global_prompt_id += 1
                    futures.append(
                        executor.submit(self._worker_process, seg_text, global_prompt_id)
                    )
                for f in futures:
                    try:
                        if f.result():
                            total_saved += 1
                    except Exception as e:
                        print(f"Worker exception: {e}")

            # Purge VRAM entre blocs (sauf le dernier)
            if block_idx < len(blocks) - 1:
                self._unload_model()

        _log_queue.put(
            f"Done — {total_detected} prompts detected, {total_saved} saved to the database."
        )
        _log_queue.put("__DONE__")
        self.after(0, self._update_stats)

    def _worker_process(self, prompt_text: str, p_id: int) -> bool:
        """Pass 2: structures a single isolated segment. Returns True if saved."""
        data = self.analyzer._call_ollama(prompt_text)
        if data and data.get('subject'):
            data['raw_text'] = prompt_text
            if self.db.save_prompt(data):
                _log_queue.put(f"Prompt #{p_id}: ✔ Saved.")
                return True
            else:
                _log_queue.put(f"Prompt #{p_id}: Duplicate ignored.")
        else:
            _log_queue.put(f"Prompt #{p_id}: Rejected (filter, JSON, or corruption).")
        return False


if __name__ == "__main__":
    app = App()
    app.mainloop()
