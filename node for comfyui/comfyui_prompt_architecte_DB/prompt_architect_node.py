"""
ComfyUI Custom Node — Prompt Architect Random
=============================================
Reproduit la logique de prompt_architect.py dans un node ComfyUI.

Fonctionnalités :
  - Chargement d'une base SQLite (prompt_factory.db) via widget chemin
  - Choix du modèle Ollama
  - Mode "random_mix"  : pioche subject/style/lighting/technical de 4 prompts différents (mix hybride)
  - Mode "full_prompt" : retourne un prompt complet aléatoire tel quel
  - Sortie STRING (JSON) + STRING (prompt_complet) à chaque Run
  - Node "Analyze & Save" séparé pour alimenter la BDD depuis ComfyUI
"""

import sqlite3
import json
import os
import re
import random
import threading
import time
import requests
from typing import Optional, Dict, List

# ---------------------------------------------------------------------------
# Constantes
# ---------------------------------------------------------------------------
DEFAULT_OLLAMA_URL  = "http://localhost:11434/api/generate"
DEFAULT_DB_PATH     = "prompt_factory.db"
DEFAULT_MODEL       = "gemma4:31b"

REPETITION_RATIO_THRESHOLD = 0.35
MAX_FIELD_LENGTH           = 1200

# Dérive morphologique : le modèle répète une même "racine" en la faisant
# légèrement varier à chaque occurrence (ex : "juxtaposed juxtaposition
# juxtapositions juxtapositionally..."). On compare les 5 premiers
# caractères de chaque mot pour l'attraper.
STEM_LENGTH = 5
STEM_REPETITION_RATIO_THRESHOLD = 0.55
DEGENERATION_WINDOW = 10  # taille de la fenêtre glissante analysée

# Plages Unicode hors du script latin de base — leur apparition dans un
# champ censé être de la prose anglaise signale un dérapage du modèle.
FOREIGN_SCRIPT_PATTERN = re.compile(
    r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\u0400-\u04ff\u0e00-\u0e7f]'
)

# --- COMBLEMENT ALÉATOIRE (GAP-FILL) ---
# Au lieu de rejeter une analyse simplement parce que 'subject' ou
# 'environment' est vide, on tire aléatoirement un fragment dans ces
# banques pour combler le trou. Le rejet pur ne s'applique que si TOUS
# les champs sont vides (contenu réellement sans substance).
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

# ---------------------------------------------------------------------------
# PromptDatabase — identique à l'original, thread-safe
# ---------------------------------------------------------------------------
class PromptDatabase:
    _instances: Dict[str, "PromptDatabase"] = {}
    _lock = threading.Lock()

    @classmethod
    def get(cls, db_path: str) -> "PromptDatabase":
        """Singleton par chemin de fichier."""
        abs_path = os.path.abspath(db_path)
        with cls._lock:
            if abs_path not in cls._instances:
                cls._instances[abs_path] = cls(abs_path)
        return cls._instances[abs_path]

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
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    subject     TEXT,
                    style       TEXT,
                    lighting    TEXT,
                    technical   TEXT,
                    environment TEXT,
                    raw_text    TEXT,
                    timestamp   DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            self._conn.execute(
                'CREATE INDEX IF NOT EXISTS idx_subject ON structured_prompts(subject)'
            )
            # Migration : si la base existait déjà sans la colonne 'environment'
            existing_cols = {row[1] for row in self._conn.execute(
                "PRAGMA table_info(structured_prompts)"
            ).fetchall()}
            if 'environment' not in existing_cols:
                self._conn.execute(
                    'ALTER TABLE structured_prompts ADD COLUMN environment TEXT'
                )
            self._conn.commit()

    def get_count(self) -> int:
        with self.lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM structured_prompts"
            ).fetchone()[0]

    def is_duplicate(self, subject: str) -> bool:
        if not subject:
            return False
        clean = subject.strip().lower()[:150]
        with self.lock:
            row = self._conn.execute(
                'SELECT id FROM structured_prompts WHERE LOWER(subject) LIKE ? LIMIT 1',
                (f"{clean}%",)
            ).fetchone()
            return row is not None

    def save_prompt(self, data: Dict) -> bool:
        subject = data.get('subject', '')
        if not subject:
            return False
        with self.lock:
            if self.is_duplicate(subject):
                return False
            self._conn.execute(
                '''INSERT INTO structured_prompts
                   (subject, style, lighting, technical, environment, raw_text)
                   VALUES (?, ?, ?, ?, ?, ?)''',
                (
                    subject,
                    data.get('style'),
                    data.get('lighting_atmosphere'),
                    data.get('technical_params'),
                    data.get('environment'),
                    data.get('raw_text'),
                )
            )
            self._conn.commit()
            return True

    # ------------------------------------------------------------------
    # Mode MIX HYBRIDE — chaque champ est tiré aléatoirement et
    # indépendamment, comme dans get_random_elements() de l'original.
    # ------------------------------------------------------------------
    def get_random_mix(self) -> Optional[Dict]:
        with self.lock:
            parts = {}
            for field in ['subject', 'environment', 'style', 'lighting', 'technical']:
                res = self._conn.execute(
                    f"SELECT {field} FROM structured_prompts "
                    f"WHERE {field} IS NOT NULL AND {field} != '' "
                    f"ORDER BY RANDOM() LIMIT 1"
                ).fetchone()
                if not res:
                    return None
                parts[field] = res[0]
            return parts

    # ------------------------------------------------------------------
    # Mode FULL PROMPT — retourne une ligne entière aléatoire.
    # ------------------------------------------------------------------
    def get_random_full(self) -> Optional[Dict]:
        with self.lock:
            res = self._conn.execute(
                "SELECT id, subject, environment, style, lighting, technical, raw_text "
                "FROM structured_prompts ORDER BY RANDOM() LIMIT 1"
            ).fetchone()
            if not res:
                return None
            return {
                'id':          res[0],
                'subject':     res[1] or '',
                'environment': res[2] or '',
                'style':       res[3] or '',
                'lighting':    res[4] or '',
                'technical':   res[5] or '',
                'raw_text':    res[6] or '',
            }

    # ------------------------------------------------------------------
    # Mode PAR ID — permet de récupérer un prompt précis pour pouvoir
    # naviguer manuellement (précédent / suivant / saisie directe) dans
    # le node ComfyUI.
    # ------------------------------------------------------------------
    def get_by_id(self, prompt_id: int) -> Optional[Dict]:
        with self.lock:
            res = self._conn.execute(
                "SELECT id, subject, environment, style, lighting, technical, raw_text "
                "FROM structured_prompts WHERE id = ?",
                (prompt_id,)
            ).fetchone()
            if not res:
                return None
            return {
                'id':          res[0],
                'subject':     res[1] or '',
                'environment': res[2] or '',
                'style':       res[3] or '',
                'lighting':    res[4] or '',
                'technical':   res[5] or '',
                'raw_text':    res[6] or '',
            }

    def get_min_max_id(self) -> Optional[tuple]:
        with self.lock:
            res = self._conn.execute(
                "SELECT MIN(id), MAX(id) FROM structured_prompts"
            ).fetchone()
            if not res or res[0] is None:
                return None
            return (res[0], res[1])

    def get_nearest_id(self, prompt_id: int) -> Optional[int]:
        """Retourne l'id existant le plus proche de prompt_id (utile si l'id
        demandé a été supprimé de la base — évite un blocage sec)."""
        with self.lock:
            res = self._conn.execute(
                "SELECT id FROM structured_prompts "
                "ORDER BY ABS(id - ?) ASC LIMIT 1",
                (prompt_id,)
            ).fetchone()
            return res[0] if res else None


# ---------------------------------------------------------------------------
# LocalPromptAnalyzer — identique à l'original (sanitisation + Ollama)
# ---------------------------------------------------------------------------
class LocalPromptAnalyzer:
    def __init__(self, model: str, ollama_url: str = DEFAULT_OLLAMA_URL):
        self.model      = model
        self.ollama_url = ollama_url

    def _truncate_field(self, text: str) -> str:
        return text[:MAX_FIELD_LENGTH] if text else ""

    def _clean_repetitions(self, text: str) -> str:
        if not text:
            return ""
        prev = None
        while text != prev:
            prev = text
            text = re.sub(
                r'(\b[\w-]+\b)([\s,;.]*\1){2,}', r'\1', text, flags=re.IGNORECASE
            )
            for n in range(8, 1, -1):
                pattern = (
                    r'((?:\b[\w-]+\b[\s,;.]+){' + str(n) + r'})'
                    r'((?:\b[\w-]+\b[\s,;.]*){0,' + str(n) + r'}?\1){1,}'
                )
                text = re.sub(pattern, r'\1', text, flags=re.IGNORECASE)
        return text.strip()

    def _dedup_sentences(self, text: str) -> str:
        if not text:
            return ""
        parts = re.split(r'(?<=[.!?])\s+', text)
        seen, unique = set(), []
        for part in parts:
            key = part.strip().lower()
            if key and key not in seen:
                seen.add(key)
                unique.append(part)
        return " ".join(unique)

    def _is_corrupted(self, value) -> bool:
        if not isinstance(value, str):
            return True
        if not value:
            return False
        if len(value) > MAX_FIELD_LENGTH * 1.5:
            return True
        # Dérapage linguistique : caractères d'un script inattendu.
        if FOREIGN_SCRIPT_PATTERN.search(value):
            return True
        words = re.findall(r'\b[\w-]+\b', value.lower())
        if len(words) < 10:
            return False
        unique_words = set(words)
        repetition_ratio = 1 - (len(unique_words) / len(words))
        if repetition_ratio > REPETITION_RATIO_THRESHOLD:
            return True
        # Répétition par RADICAL (dérive morphologique).
        stems = [w[:STEM_LENGTH] for w in words]
        unique_stems = set(stems)
        stem_repetition_ratio = 1 - (len(unique_stems) / len(stems))
        return stem_repetition_ratio > STEM_REPETITION_RATIO_THRESHOLD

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
            if len(w) > 30:
                cut_index = i
                break
            if FOREIGN_SCRIPT_PATTERN.search(w):
                cut_index = i
                break
            if i + 1 >= DEGENERATION_WINDOW:
                window = stems[i + 1 - DEGENERATION_WINDOW: i + 1]
                ratio = 1 - (len(set(window)) / DEGENERATION_WINDOW)
                if ratio >= STEM_REPETITION_RATIO_THRESHOLD:
                    cut_index = i + 1 - DEGENERATION_WINDOW
                    break

        if cut_index is None:
            return text

        trimmed = " ".join(words[:cut_index]).strip()
        m = re.search(r'^(.*[.!?])[^.!?]*$', trimmed, flags=re.DOTALL)
        if m and m.group(1).strip():
            trimmed = m.group(1)
        return trimmed.strip()

    def _coerce_field_text(self, value) -> str:
        if isinstance(value, str):
            return value
        if value is None:
            return ""
        if isinstance(value, dict):
            if not value:
                return ""
            parts = [str(v) for v in value.values() if isinstance(v, str) and v.strip()]
            return " ".join(parts)
        if isinstance(value, list):
            if not value:
                return ""
            parts = [str(v) for v in value if isinstance(v, str) and v.strip()]
            return " ".join(parts)
        return str(value)

    def _sanitise_field(self, value) -> str:
        value = self._coerce_field_text(value)
        text = self._truncate_field(value)
        text = self._dedup_sentences(text)
        text = self._clean_repetitions(text)
        text = self._trim_degeneration(text)
        return text.strip()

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

    def _is_valid_semantic(self, data: Dict) -> bool:
        subject = (data.get('subject') or '').strip()
        environment = (data.get('environment') or '').strip()
        return bool(subject) and bool(environment)

    def _gap_fill_semantic(self, data: Dict, source_label: str = "") -> Dict:
        if not GAP_FILL_ENABLED:
            return data

        subject = (data.get('subject') or '').strip()
        environment = (data.get('environment') or '').strip()
        other_signal = any(
            (data.get(f) or '').strip()
            for f in ('style', 'lighting_atmosphere', 'technical_params')
        )

        if not subject and not environment and not other_signal:
            return data

        if not subject:
            data['subject'] = random.choice(GAP_FILL_SUBJECTS)
            print(f"[GAP-FILL] 'subject' comblé aléatoirement pour '{source_label}'.")
        if not environment:
            data['environment'] = random.choice(GAP_FILL_ENVIRONMENTS)
            print(f"[GAP-FILL] 'environment' comblé aléatoirement pour '{source_label}'.")

        return data

    def analyze(self, prompt_text: str) -> Optional[Dict]:
        """Envoie prompt_text à Ollama et retourne le dict structuré.
        Pipeline identique à _call_ollama() de prompt_architect.py :
        extraction JSON robuste -> sanitisation/anti-dérive par champ ->
        gate anti-corruption -> gap-fill -> gate sémantique (subject + environment)."""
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

OUTPUT ONLY VALID JSON.

PROMPT TO ANALYZE:
{prompt_text}"""

        payload = {
            "model":  self.model,
            "prompt": prompt_instruction,
            "stream": False,
            "format": "json",
            "options": {
                "temperature":   0.3,
                "num_ctx":       16384,
                "num_predict":   3072,
                "repeat_penalty": 1.4,
                "repeat_last_n": 256,
                "top_p":         0.9,
            },
        }
        try:
            resp = requests.post(self.ollama_url, json=payload, timeout=500)
            if resp.status_code == 200:
                raw   = resp.json().get('response', '{}')
                clean = self._extract_json(raw)
                try:
                    data = json.loads(clean)
                except json.JSONDecodeError as je:
                    print(f"Ollama JSON parse failed after repair: {je}")
                    return None

                if not isinstance(data, dict):
                    print("Ollama Error: response is not a JSON object")
                    return None

                for key in list(data.keys()):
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
            print(f"[PromptArchitect] Ollama error: {e}")
        return None


# ===========================================================================
# NODE 1 — PromptArchitectRandom
# Retourne un prompt aléatoire depuis la BDD à chaque Run.
# ===========================================================================
class PromptArchitectRandom:
    """
    Picks a random prompt from a SQLite database built by Prompt Architect.
    Outputs a JSON string and the assembled full prompt string.
    """

    CATEGORY    = "Prompt Architect"
    FUNCTION    = "run"
    RETURN_TYPES  = ("STRING", "STRING", "INT")
    RETURN_NAMES  = ("json_output", "prompt_complet", "prompt_id")
    OUTPUT_NODE   = True

    # Ordre d'assemblage du prompt final. Chaque entrée correspond à une
    # clé du dict `parts` renvoyé par get_random_mix() / get_random_full().
    FIELD_ORDER = ["subject", "environment", "style", "lighting", "technical"]

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "db_path": ("STRING", {
                    "default": DEFAULT_DB_PATH,
                    "multiline": False,
                    "tooltip":   "Chemin vers le fichier prompt_factory.db",
                }),
                "mode": (["random_mix", "full_prompt", "by_id"], {
                    "default": "random_mix",
                    "tooltip": (
                        "random_mix : mélange hybride (chaque champ vient d'un prompt différent). "
                        "full_prompt : un seul prompt complet aléatoire. "
                        "by_id : récupère le prompt dont l'ID est précisé ci-dessous "
                        "(flèches ▲▼ pour +1/-1, ou saisie directe du numéro)."
                    ),
                }),
                "prompt_id": ("INT", {
                    "default": 1,
                    "min": 1,
                    "max": 2147483647,
                    "step": 1,
                    "control_after_generate": True,
                    "tooltip": (
                        "ID du prompt à utiliser en mode 'by_id'. Cliquez sur les "
                        "flèches ▲▼ du widget pour naviguer prompt par prompt "
                        "(avant/arrière), ou tapez directement un numéro. "
                        "Le menu déroulant en dessous (fixed / increment / "
                        "decrement / randomize) permet de faire défiler "
                        "automatiquement les prompts d'un batch à l'autre."
                    ),
                }),
                "seed": ("INT", {
                    "default": 0,
                    "min": 0,
                    "max": 0xFFFFFFFF,
                    "tooltip": "Graine aléatoire (0 = vraiment aléatoire à chaque run, ignoré en mode by_id)",
                }),
            },
            "optional": {
                "use_subject": ("BOOLEAN", {
                    "default": True,
                    "tooltip": "Inclure le champ 'subject' dans le prompt complet et le JSON.",
                }),
                "use_environment": ("BOOLEAN", {
                    "default": True,
                    "tooltip": "Inclure le champ 'environment' dans le prompt complet et le JSON.",
                }),
                "use_style": ("BOOLEAN", {
                    "default": True,
                    "tooltip": "Inclure le champ 'style' dans le prompt complet et le JSON.",
                }),
                "use_lighting": ("BOOLEAN", {
                    "default": True,
                    "tooltip": "Inclure le champ 'lighting' dans le prompt complet et le JSON.",
                }),
                "use_technical": ("BOOLEAN", {
                    "default": True,
                    "tooltip": "Inclure le champ 'technical' dans le prompt complet et le JSON.",
                }),
            },
        }

    # ComfyUI appelle IS_CHANGED à chaque queue pour décider si re-exécuter.
    # On renvoie time.time() pour forcer l'exécution à chaque Run.
    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return time.time()

    def run(
        self,
        db_path: str,
        mode: str,
        prompt_id: int = 1,
        seed: int = 0,
        use_subject: bool = True,
        use_environment: bool = True,
        use_style: bool = True,
        use_lighting: bool = True,
        use_technical: bool = True,
    ):
        if seed != 0:
            random.seed(seed)

        if not os.path.isfile(db_path):
            err = json.dumps({"error": f"Base introuvable : {db_path}"}, ensure_ascii=False)
            return (err, "", 0)

        db = PromptDatabase.get(db_path)
        id_used = None
        id_note = None

        if mode == "random_mix":
            parts = db.get_random_mix()
        elif mode == "by_id":
            parts = db.get_by_id(prompt_id)
            if parts is None:
                # L'ID demandé n'existe pas (supprimé, ou hors plage) :
                # on bascule sur l'id existant le plus proche plutôt que
                # de bloquer le pipeline, et on le signale dans le JSON.
                nearest = db.get_nearest_id(prompt_id)
                if nearest is not None:
                    parts = db.get_by_id(nearest)
                    id_note = (
                        f"ID {prompt_id} introuvable — prompt le plus proche "
                        f"utilisé à la place (ID {nearest})."
                    )
            if parts is not None:
                id_used = parts.get('id')
        else:
            parts = db.get_random_full()
            if parts is not None:
                id_used = parts.get('id')

        if not parts:
            id_range = db.get_min_max_id()
            hint = f" (IDs disponibles : {id_range[0]} à {id_range[1]})" if id_range else " (base vide)"
            err = json.dumps(
                {"error": f"Aucun prompt trouvé pour l'ID {prompt_id}." + hint},
                ensure_ascii=False
            )
            return (err, "", 0)

        # Table des toggles, indexée par nom de champ.
        toggles = {
            "subject":     use_subject,
            "environment": use_environment,
            "style":       use_style,
            "lighting":    use_lighting,
            "technical":   use_technical,
        }

        # On ne garde dans `fields` que les clés activées (le JSON de sortie
        # reflète exactement ce qui a été utilisé pour construire le prompt).
        active_fields = {
            field: parts.get(field, "")
            for field in self.FIELD_ORDER
            if toggles.get(field, True)
        }

        prompt_complet = ". ".join(
            active_fields[field].strip(" .")
            for field in self.FIELD_ORDER
            if field in active_fields and active_fields[field]
        ).strip(". ")

        output = {
            "mode":           mode,
            "prompt_id":      id_used,
            "active_fields":  list(active_fields.keys()),
            "fields":         active_fields,
            "prompt_complet": prompt_complet,
            "db_count":       db.get_count(),
        }
        if id_note:
            output["note"] = id_note

        return (
            json.dumps(output, indent=2, ensure_ascii=False),
            prompt_complet,
            id_used if id_used is not None else 0,
        )


# ===========================================================================
# NODE 2 — PromptArchitectAnalyze
# Analyse un texte brut via Ollama et l'enregistre dans la BDD.
# ===========================================================================
class PromptArchitectAnalyze:
    """
    Sends raw text to Ollama, structures it, and saves it to the database.
    Returns the structured JSON.
    """

    CATEGORY    = "Prompt Architect"
    FUNCTION    = "run"
    RETURN_TYPES  = ("STRING",)
    RETURN_NAMES  = ("json_result",)
    OUTPUT_NODE   = True

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "raw_prompt": ("STRING", {
                    "default":   "",
                    "multiline": True,
                    "tooltip":   "Texte brut à analyser et structurer.",
                }),
                "db_path": ("STRING", {
                    "default": DEFAULT_DB_PATH,
                    "multiline": False,
                }),
                "ollama_model": ("STRING", {
                    "default": DEFAULT_MODEL,
                    "multiline": False,
                    "tooltip":  "Nom du modèle Ollama (ex: gemma4:31b, llama3:8b)",
                }),
                "ollama_url": ("STRING", {
                    "default": DEFAULT_OLLAMA_URL,
                    "multiline": False,
                }),
            },
        }

    def run(self, raw_prompt: str, db_path: str, ollama_model: str, ollama_url: str):
        if not raw_prompt.strip():
            return (json.dumps({"error": "Texte vide."}, ensure_ascii=False),)

        analyzer = LocalPromptAnalyzer(model=ollama_model, ollama_url=ollama_url)
        data = analyzer.analyze(raw_prompt)

        if not data or not data.get('subject'):
            return (json.dumps({"status": "rejected", "reason": "Filtre ou JSON invalide."}, ensure_ascii=False),)

        data['raw_text'] = raw_prompt
        db = PromptDatabase.get(db_path)
        saved = db.save_prompt(data)

        result = {
            "status":    "saved" if saved else "duplicate",
            "db_count":  db.get_count(),
            "structured": data,
        }
        return (json.dumps(result, indent=2, ensure_ascii=False),)


# ===========================================================================
# NODE 3 — PromptArchitectStats
# Affiche les statistiques de la BDD.
# ===========================================================================
class PromptArchitectStats:
    """Shows database statistics."""

    CATEGORY    = "Prompt Architect"
    FUNCTION    = "run"
    RETURN_TYPES  = ("STRING",)
    RETURN_NAMES  = ("stats",)
    OUTPUT_NODE   = True

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "db_path": ("STRING", {
                    "default": DEFAULT_DB_PATH,
                    "multiline": False,
                }),
            },
        }

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return time.time()

    def run(self, db_path: str):
        if not os.path.isfile(db_path):
            return (f"Base introuvable : {db_path}",)
        db = PromptDatabase.get(db_path)
        count = db.get_count()
        info  = {
            "db_path":       os.path.abspath(db_path),
            "total_prompts": count,
            "db_size_kb":    round(os.path.getsize(db_path) / 1024, 1),
        }
        return (json.dumps(info, indent=2, ensure_ascii=False),)


# ===========================================================================
# Enregistrement ComfyUI
# ===========================================================================
NODE_CLASS_MAPPINGS = {
    "PromptArchitectRandom":  PromptArchitectRandom,
    "PromptArchitectAnalyze": PromptArchitectAnalyze,
    "PromptArchitectStats":   PromptArchitectStats,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "PromptArchitectRandom":  "🎲 Prompt Architect — Random",
    "PromptArchitectAnalyze": "🔬 Prompt Architect — Analyze & Save",
    "PromptArchitectStats":   "📊 Prompt Architect — Stats",
}

