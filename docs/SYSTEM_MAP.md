# System Map — Prompt Architect

Carte de référence du projet `D:\prompt architect`. Elle décrit ce que le code fait aujourd'hui, pas ce que les noms ou les anciennes documentations laissent croire.

**État décrit :** dossier `D:\prompt architect` en date du 2026-12-21.
**Versionnement :** le dossier local **est un dépôt git** (initialisé le 2026-12-21) qui suit `main` sur <https://github.com/lololerigolo60/Prompt-architect>. GitHub a été synchronisé avec l'état de travail le 2026-12-21 : correctifs de bugs, cette carte, les manuels français et le renommage `node pour comfyui` ont été poussés ; les fichiers runtime sont exclus par `.gitignore` (`venv/`, `__pycache__/`, `*.db`, `settings_vram.json`). REL-01 est résolu.
**Aucun mot de passe, clé, jeton ou donnée personnelle** n'est reproduit dans cette carte. Le seul chemin machine présent est `last_db_path` dans `settings_vram.json` (un chemin de fichier local, sans donnée sensible).

Fichiers principaux :

| Fichier | Rôle | Taille |
|---|---|---|
| `prompt_architect_en.py` | Application de bureau complète (GUI + base + appels LLM) | 3641 lignes |
| `character_attributes.py` | Données des menus déroulants de l'onglet Character | ~100 lignes |
| `run.bat` | Lanceur : crée le venv, installe les dépendances, lance l'app | ~120 lignes |
| `settings_vram.json` | Réglages persistés (profil VRAM, URL Ollama, mode API, dernière base) | 644 o |
| `prompt_factory.db` | Base SQLite par défaut (vide : 0 ligne au 2026-12-21) | 16 Ko |
| `node pour comfyui/comfyui_prompt_architecte_DB/prompt_architect_node.py` | 3 nodes ComfyUI lisant la même base | 840 lignes |
| `tools/résumé un texte littéraire/app.py` | Outil annexe : résumé / personnages / environnements d'un document | 304 lignes |

---

## 0. Garder cette carte à jour

| Si tu changes… | Mets à jour… |
|---|---|
| Un écran, un bouton, un onglet | §5 (surface de commande) + §6 (fonctionnalités) + les boîtes correspondantes dans `system-map.html` |
| Le schéma de la base ou `PromptDatabase` | §4, §8 (index des données) + nœud `promptdb`/`prompts-table` |
| Les prompts LLM ou les filtres anti-dérive | §6 (chaîne d'analyse) + nœud `analyzer`/`sanitizers` |
| Les profils VRAM ou les réglages persistés | §4 (infrastructure partagée) |
| Le node ComfyUI ou l'outil résumé | §6 + §10 (points d'entrée) |
| Un bug trouvé ou corrigé | §12 (registre) — un bug corrigé reste listé, marqué « fixed » avec le commit |
| Une décision de sécurité | §3 + onglet Security de la page HTML |
| anything else | §13 (non vérifié) si tu ne peux pas confirmer |

Pour l'historique git des fichiers : exécuter `node docs/tools/update-map-history.js` (le dossier local est un dépôt git depuis le 2026-12-21) ou `--repo <chemin-d'un-dépôt-git>` pour un autre dépôt. Le script met à jour le tableau de l'§13 ici et le bloc `map-history` dans la page HTML.

---

## 1. Architecture en un coup d'œil

**Qu'est-ce que c'est ?** Prompt Architect Pro est une application de bureau Windows (Python + CustomTkinter) qui transforme du texte brut ou des images en **prompts structurés pour la génération d'images**, via un serveur **Ollama** local (LLM), et les range dans une **base SQLite**. Un port ComfyUI permet de piocher dans la même base directement dans les workflows de génération d'images.

| Partie | Technologie | Où |
|---|---|---|
| GUI | Python 3 + CustomTkinter (thème sombre, palette `UI` dans `prompt_architect_en.py:48-69`) | `prompt_architect_en.py` |
| IA | Serveur Ollama local (HTTP), mode natif `/api/generate` ou mode compatible OpenAI `/v1/chat/completions` | `prompt_architect_en.py:87-113` |
| Stockage | SQLite (WAL), table `structured_prompts` | `prompt_architect_en.py:788-1031` |
| Réglages | JSON plat `settings_vram.json` à côté du script | `prompt_architect_en.py:210, 285-340` |
| Lancement | `run.bat` (venv dédié + installation auto des dépendances) | `run.bat` |
| Port ComfyUI | 3 nodes Python natifs ComfyUI | `node pour comfyui/comfyui_prompt_architecte_DB/` |
| Outil annexe | App Tkinter séparée (résumé map-reduce via le client Python `ollama`) | `tools/résumé un texte littéraire/app.py` |

**Hébergement :** rien en ligne. Tout est local. La seule sortie réseau est vers le serveur Ollama configuré (par défaut `http://localhost:11434`).

**Modèles par défaut :** `gemma4:31b` pour le texte comme pour la vision (`prompt_architect_en.py:128,132`). Confirmé installé sur cette machine (`ollama list`, 2026-12-21 : 19 Go).

---

## 2. La chaîne la plus critique

C'est le chemin dont tout le reste dépend : **du texte brut en base, puis de la base aux images**.

1. `run.bat` crée le venv s'il manque, installe `customtkinter`, `requests`, `Pillow`, puis lance `prompt_architect_en.py` (`run.bat:75-85`).
2. Au démarrage, `App.__init__` (`prompt_architect_en.py:2884-2898`) : ouvre la base mémorisée (`_open_startup_db`, :2900), crée l'`LocalPromptAnalyzer` (:1033), construit l'UI, recharge la liste des modèles depuis Ollama (`_refresh_model_lists`, :3309).
3. L'utilisateur clique « Load prompts file » → `_load_file` (:3417) lit le `.txt`, le découpe en blocs de `LINES_PER_BATCH` lignes (:3439-3444), lance un thread → `_run_two_pass_analysis` (:3570).
4. **Passe 1** — `detect_prompts_in_block` (:1383) envoie chaque bloc à Ollama avec le prompt de segmentation (`PROMPT_SYSTEM`/instruction :1389-1428) et récupère une liste JSON de segments brute.
5. **Passe 2** — pour chaque segment, `_worker_process` (:3624) → `LocalPromptAnalyzer._call_ollama` (:1460) demande du JSON `{subject, environment, style, lighting, technical}`, avec contexte roman optionnel (:1499-1506).
6. Chaque sortie passe par les filtres : `_sanitise_field` (:1249) → troncature, suppression répétitions, `_trim_degeneration` (:1181), `_is_corrupted` (:1145), `_is_raw_oversized` (:1126), extraction JSON `_extract_json` (:1260), validation sémantique `_is_valid_semantic` (:1336), gap-fill aléatoire `_gap_fill_semantic` (:1351).
7. `PromptDatabase.save_prompt` (:863) normalise les clés via `map_llm_data_to_columns` (:636), refuse les doublons (`is_duplicate`, :830 — préfixe 150 caractères de `subject`+`environment`) et insère dans `structured_prompts`.
8. Entre deux blocs, `_unload_model` (:3553) purge la VRAM (`keep_alive: 0`) pour libérer la mémoire.
9. En aval : l'onglet Database édite/supprime (`PromptEditorPanel`, :2057), le bouton « Get random elements » du mix pioche 4 champs de 4 prompts différents (`get_random_elements`, :899 ; `_generate_mix`, :3351), et le node ComfyUI `PromptArchitectRandom` (`prompt_architect_node.py:542-725`) rejoue le même mix pour alimenter CLIP/KSampler.

**Si cette chaîne casse, tout casse.** Les maillons les plus sensibles : le format JSON exigé du LLM (si le modèle ne respecte pas le format, `_extract_json` renvoie `None` et le prompt est rejeté), et les filtres anti-dérive (trop sévères = tout rejeté, trop laxces = base polluée).

---

## 3. Carte de sécurité

| Zone | Contrôle existant | Où | État |
|---|---|---|---|
| Injections SQL | Requêtes 100 % paramétrées ; jokers LIKE (`%`, `_`, `\`) échappés via `_escape_like` + `ESCAPE '\'` | `prompt_architect_en.py:822-828`, toutes les requêtes de `PromptDatabase` | Bon (vérifié lecture par lecture) |
| Authentification | Aucun | toute l'app | None — acceptable : app mono-utilisateur locale, sans exposition réseau |
| Exposition réseau | Aucune entrée réseau ; seules des sorties HTTP client vers l'URL Ollama configurable | `prompt_architect_en.py:736-759`, `:2846-2861` | None par conception |
| Exfiltration possible | L'URL Ollama est modifiable dans l'UI : texte d'analyse, contexte roman et images (base64) partent vers l'URL choisie | `AdvancedSettingsWindow` :2754-2781, `post_ollama` :736 | À savoir : ne pas pointer vers un serveur distant non fiable |
| Secrets / clés | Aucun secret dans le code ni dans `settings_vram.json` (chemins et valeurs de réglage seulement) | inspecté | Bon |
| Accès fichiers | Chemins choisis par l'utilisateur via dialogs natifs (fichiers, dossiers, base) ; le node ComfyUI accepte n'importe quel chemin `.db` fourni par le workflow | `filedialog` partout ; `prompt_architect_node.py:559-624` | None (local only) — pas de sandbox, cohérent pour un outil local |
| Intégrité base | WAL + `RLock` (un seul verrou pour tous les threads), fermeture propre au quitte (`WM_DELETE_WINDOW` → `db.close()`) | `:789-795`, `:2911-2914`, `:1018-1031` | Bon |
| Dépendances | Installées non épinglées par `run.bat` (voir REL-03) ; l'outil résumé installe dans le Python système | `run.bat:55-60` ; `tools/.../run.bat` | Risque d'supply chain mineur, usage local |

---

## 4. Infrastructure partagée

### Démarrage
- `run.bat` : vérifie Python, crée `venv\`, met pip à jour (réseau à chaque lancement), installe `customtkinter`/`requests`/`Pillow` si absents, lance l'app (`run.bat:36-85`).
- `load_settings()` (`prompt_architect_en.py:307-340`) : lit `settings_vram.json`, applique le profil VRAM et la config Ollama ; si le fichier est absent ou invalide, retombe sur le profil `32gb` et `localhost:11434` en mode natif.
- `_open_startup_db()` (:2900) : ouvre `last_db_path` ; si inaccessible, retombe sur `prompt_factory.db` à côté du script sans jamais bloquer le démarrage.

### Données sur disque
| Fichier | Écrit par | Lu par |
|---|---|---|
| `settings_vram.json` | `save_settings` (:285), `save_last_db_path` (:299), `apply_ollama_config` (:116) | `load_settings` au démarrage |
| `*.db` (SQLite, WAL) | `PromptDatabase` (toutes méthodes) | idem + node ComfyUI + Stats |
| `prompt_factory.db` | base par défaut si aucune mémorisée | démarrage |

### Réglages et valeurs par défaut
- Profils VRAM : `8gb`, `12gb`, `16gb`, `24gb`, `32gb` (défaut), `custom` — chacun définit `num_ctx`/`num_predict` pour détection, structuration, complétion, enhance, vision, taille du contexte roman (`book_context_max_chars`), lignes par bloc (`lines_per_batch`), workers texte/vision (`HARDWARE_PROFILES`, :149-208).
- `apply_profile` (:242) et `set_custom_values` (:276) mettent à jour les variables globales lues partout ailleurs ; `build_ollama_options` (:662) les injecte dans chaque payload Ollama.
- Mode API : `native` (`/api/generate`, contrôle total) ou `openai` (`/v1/chat/completions`, sans `num_ctx`/`repeat_penalty` — limite documentée :87-100, :681-716).
- État actuel de `settings_vram.json` : profil `32gb` (valeurs custom identiques au profil), `api_mode: native`, `last_db_path` pointe vers `D:\prompter_aléatoire_DB\sauvegarde db\prompt_factory - Copie (2).db` — **ce fichier n'existe pas** (vérifié le 2026-12-21), donc au démarrage l'app retombe silencieusement sur `prompt_factory.db` (vide, 0 ligne). Voir REL-04.

### Style partagé
- Palette unique `UI` (:48-69) : sidebar `#15191f`, fond `#1c2027`, panneaux `#20242c`, accents bleu/violet/vert/orange/rouge par fonction ; polices Segoe UI / Consolas (:71-80) ; thème CustomTkinter sombre forcé (:42-43).
- La page `system-map.html` reprend ces mêmes couleurs.

---

## 5. Surface : écrans, API, commandes

### Fenêtre principale (`App`, :2883) — titre « Prompt Architect Pro — RTX 5090 Ultra-Long Edition »
**Sidebar (:3072-3281)**
| Bouton / zone | Action | Méthode |
|---|---|---|
| 🆕 New | crée une base vide à côté de la base courante | `_new_database` :2935 |
| 📂 Load | charge une base `.db` existante | `_load_database` :2975 |
| 💾 Save as... | copie la base active ailleurs (`shutil.copy2`) | `_save_database_as` :2989 |
| Profil VRAM (combo) | applique un profil matériel | `_on_profile_change` :3045 |
| ⚙️ Advanced settings | ouvre la fenêtre réglages | `_open_advanced_settings` :3061 |
| Text / structuring (combo) | change le modèle texte | `_on_text_model_change` :3324 |
| Vision (combo) | change le modèle vision | `_on_vision_model_change` :3328 |
| 🔄 Refresh models | reliste `/api/tags` | `_refresh_model_lists` :3309 |
| 🧹 Unload model | purge VRAM (`keep_alive: 0`) | `_unload_model` :3553 |
| 📄 Load prompts file | analyse un `.txt` (2 passes) | `_load_file` :3417 |
| 📖 Load novel context / ✖ Clear | contexte roman injecté en passes 1 et 2 | `_load_book_context` :3370, `_clear_book_context` :3409 |
| 🖼 Analyze image / 🖼 Analyze image folder | analyse vision, 1 image ou dossier récursif | :3458, :3478 |
| 🎲 Get random elements | mix aléatoire affiché dans l'écran | `_generate_mix` :3351 |
| 🗑 Clear display / 📋 Copy | vidage / copie du presse-papiers | :3332, :3335 |

**Onglets (tabview)** : 📊 Analysis (écran de résultat + journal), 🗂️ Database (éditeur), 🧙 Character (constructeur de personnages).

### Onglet Database (`PromptEditorPanel`, :2057)
Recherche mot-clé (LIKE échappé), « Show all » (300 plus récents), « Go to ID », liste des prompts, formulaire 6 champs (`subject`, `environment`, `style`, `lighting`, `technical`, `raw_text`), boutons : copier champ, ✨ Generate (IA), ✨ Enhance (IA), 💾 Save changes, 🗑 Delete, 🔢 Reset IDs (vérifié fonctionnel le 2026-12-21 — l'ancien BUG-01 était un faux positif), 🗑 Delete range (plage d'IDs, confirmation par saisie).

### Onglet Character (`CharacterBuilderPanel`, :2531)
10 menus déroulants fixes (`character_attributes.py` : genre, âge, hybride animal, yeux, peau, cheveux, coupe, accessoire, pose, expression) + 2 champs libres (vêtements, style) → `generate_character_description` (:1792) → résultat copiable et sauvegardable en base.

### AdvancedSettingsWindow (:2709)
URL Ollama + mode API + test de connexion (`_test_connection` :2846) + 14 valeurs numériques (num_ctx/num_predict des 5 appels, contexte roman, lignes par bloc, workers) → « Apply » passe le profil en `custom` et persiste.

### Node ComfyUI (`prompt_architect_node.py`)
| Node | Entrées | Sorties |
|---|---|---|
| 🎲 PromptArchitectRandom (:542) | `db_path`, `mode` (random_mix / full_prompt), `seed` | `json_output`, `prompt_complet` |
| 🔬 PromptArchitectAnalyze (:727) | `raw_prompt`, `db_path`, `ollama_model`, `ollama_url` | JSON status saved/duplicate/rejected |
| 📊 PromptArchitectStats (:790) | `db_path` | JSON (nombre de prompts, taille) |

### Outil résumé (`tools/résumé un texte littéraire/app.py`)
App séparée : choix d'un document (txt/pdf/docx/rtf/epub), modèle Ollama, langue FR/EN → 3 actions (résumé, personnages, environnements) en map-reduce par morceaux de 3000 mots, synthèse finale 32k de contexte.

---

## 6. Cartes des fonctionnalités

### F1 — Analyser un fichier texte en prompts
**Utilisateur :** clique « Load prompts file », choisit un `.txt`, attend.
**Ce qui se passe :** lecture multi-encodages (utf-8/latin-1/cp1252, :3424) → blocs de `lines_per_batch` lignes **plafonnés en caractères** (`split_into_blocks`, ≈3×(`num_ctx_detect`−2048) car./bloc) → thread → passe 1 (segmentation sémantique « un lieu = un prompt ») → passe 2 parallèle (ThreadPoolExecutor, `MAX_WORKERS`) → filtres → anti-doublons → SQLite. Journal en temps réel via file (`_log_queue` :785, poll :3286). Purge VRAM entre blocs.
**Fichiers clés :** :3417-3453, :3570-3636, :1383-1455, :1460-1566.

### F2 — Analyse d'images (vision)
**Utilisateur :** « Analyze image » (1 fichier) ou « Analyze image folder » (dossier, récursif).
**Ce qui se passe :** scan des extensions `IMAGE_EXTENSIONS` (:133), thread + workers vision (`VISION_MAX_WORKERS`), `_encode_image_b64` (:1893) envoie l'image en base64 au modèle vision, même pipeline de validation/gap-fill/sauvegarde que le texte. `raw_text` = `[IMAGE] chemin`.
**Fichiers clés :** :3458-3551, :1938-2055.

### F3 — Contexte roman
**Utilisateur :** « Load novel context » avec un `.txt` (résumé + fiches personnages/lieux).
**Ce qui se passe :** tronqué à `BOOK_CONTEXT_MAX_CHARS`, injecté comme section « NOVEL CONTEXT » dans les prompts des passes 1 et 2 (:1064-1082, :1419-1426, :1499-1506) pour la cohérence des noms/liux.

### F4 — Éditeur de base
**Utilisateur :** recherche, sélection, édition des 6 champs, sauvegarde (`update_prompt` :955), suppression, suppression de plage (`delete_range` :979), reset des IDs (vérifié fonctionnel le 2026-12-21).
**Bonus IA par champ :** « Generate » (`complete_missing_field` :1568 — complète un champ vide à partir des autres) et « Enhance » (`enhance_field` :1670 — enrichit un champ sans changer le sujet).

### F5 — Constructeur de personnages
**Utilisateur :** choisit des attributs fixes + brouillon vêtements/style → « Generate ».
**Ce qui se passe :** les attributs fixes sont transmis comme faits intouchables, les brouillons comme à développer (:1792-1891) ; résultat dans une zone texte, copiable, sauvegardable en base (subject = description).

### F6 — Mix aléatoire
**Utilisateur :** « Get random elements ».
**Ce qui se passe :** `get_random_elements` (:899) mélange les prompts, prend 4 prompts différents, compose `subject. environment. style. lighting. technical.` → JSON affiché, copiable vers un générateur d'images.

### F7 — Node ComfyUI
**Utilisateur :** branche le node dans un workflow, Run.
**Ce qui se passe :** `PromptArchitectRandom` ouvre la base (cache par chemin, `PromptDatabase.get` :90), tire un mix ou un prompt complet (seed optionnel), sort le JSON + la chaîne pour CLIP Text Encode. `PromptArchitectAnalyze` rejoue passe 2 sur un texte brut (sanitisation dupliquée localement :260-540). `PromptArchitectStats` affiche compteurs et taille.

### F8 — Outil résumé (annexe)
**Utilisateur :** lance `tools/résumé un texte littéraire/run.bat`, choisit un document.
**Ce qui se passe :** extraction texte selon format (pypdf, docx2txt, striprtf, ebooklib+bs4), découpe en morceaux de 3000 mots, analyse async parallèle (client `ollama`), synthèse finale. **BUG-02 et BUG-03 corrigés le 2026-12-21** : liste des modèles compatible dict et pydantic ; mises à jour de l'interface via file + polling `after` (même pattern que l'app principale).

---

## 7. « J'ai changé X — quoi d'autre est touché ? »

| Si tu changes… | Impact |
|---|---|
| Le schéma de `structured_prompts` | `PromptDatabase` (app), le `PromptDatabase` dupliqué du node (`prompt_architect_node.py:85-258`), le README du node, tout prompt brut stocké (`raw_text`). Les deux classes DB sont **des copies indépendantes** : changer l'une sans l'autre désynchronise l'app et le node. |
| Les prompts système (`PROMPT_SYSTEM`, `DETECT_SYSTEM_PROMPT`, etc., ~l.400-630) | La qualité de sortie dépend du format JSON attendu ; `_extract_json`/`_is_valid_semantic` doivent rester alignés. Le node a ses **propres copies** des prompts d'analyse (:441-540). |
| `MAX_FIELD_LENGTH`, seuils de répétition | Filtres `_is_corrupted`/`_trim_degeneration`/`_is_raw_oversized` + leurs copies dans le node (:32-47). |
| Les profils VRAM | `settings_vram.json` existants avec `profile: custom` conservent leurs valeurs ; un nouveau profil doit être ajouté dans `HARDWARE_PROFILES` **et** dans `_profile_labels` (:3122-3126) sinon le combo ne le propose pas. |
| `character_attributes.py` | L'onglet Character se remplit automatiquement ; si le fichier manque, l'app démarre quand même avec des dropdowns vides (try/except :29-39). |
| La clé/ordre des champs LLM | `map_llm_data_to_columns` (:636) est le pont unique sortie LLM → colonnes DB ; toute nouvelle clé doit y être mappée. |
| L'URL/mode Ollama | Tout passe par `post_ollama` (:736) et `_active_url` (:112) ; en mode openai, `num_ctx`/`repeat_penalty` ne sont **pas** transmis (:681-716). |
| Le thread de log | `_log_queue` (:785) est lu uniquement par le thread Tk (`_poll_log_queue` :3286) ; tout nouveau thread doit y poster, jamais toucher les widgets directement. L'outil annexe suit le même principe depuis le 2026-12-21 (`_ui_queue` + `after`, cf. BUG-03 corrigé). |
| `run.bat` | C'est le seul mode de lancement documenté ; le venv est recréé s'il manque. |

---

## 8. Index des données

### Table `structured_prompts` (créée à :799-813)
| Colonne | Type | Qui écrit | Qui lit |
|---|---|---|---|
| `id` | INTEGER PK AUTOINCREMENT | SQLite | tous |
| `subject` | TEXT | passes 2, vision, character, éditeur | recherche, doublons, mix |
| `environment` | TEXT | idem | doublons (préfixe), mix |
| `style` | TEXT | idem | mix |
| `lighting` | TEXT | idem | mix |
| `technical` | TEXT | idem | mix |
| `raw_text` | TEXT | passe 2 (`prompt_text`), vision (`[IMAGE] chemin`), éditeur | affichage éditeur |
| `timestamp` | DATETIME DEFAULT CURRENT_TIMESTAMP | SQLite | tri « récents », affichage |

Index : `idx_subject` (:811-813). Table `sqlite_sequence` : technique (AUTOINCREMENT).

### Opérations sur les stores
| Opération | Méthode | Utilisateurs |
|---|---|---|
| INSERT + anti-doublon | `save_prompt` :863 | passes 2 (:3629), vision (:3513), character (:2697), node Analyze (:764+) |
| SELECT aléatoire | `get_random_elements` :899 / node `get_random_mix`/`get_random_full` | `_generate_mix` :3351, node Random |
| SELECT recherche | `search_prompts` :939 (LIKE échappé) | éditeur |
| UPDATE | `update_prompt` :955 | éditeur |
| DELETE | `delete_prompt` :970, `delete_range` :979 | éditeur |
| Renumérotation IDs | `reset_ids` :993 | éditeur — vérifié fonctionnel (2026-12-21) |
| Copie fichier | `shutil.copy2` | `_save_database_as` :2989 |
| Réglages JSON | `save_settings` :285 / `load_settings` :307 | démarrage, profil, fenêtre avancée |

### Fichiers de données présents localement
- `prompt_factory.db` : 0 ligne (vérifié le 2026-12-21). La vraie banque de prompts semble être dans `D:\prompter_aléatoire_DB\...` — **chemin absent** au moment de la cartographie (REL-04).
- `settings_vram.json` : voir §4.

---

## 9. Dépannage

| Symptôme | Cause probable | À vérifier |
|---|---|---|
| « Ollama unreachable » au démarrage, combos de modèles vides | Serveur Ollama éteint ou URL mauvaise | `ollama serve`, puis Advanced settings → Test connection |
| Toutes les analyses rejetées (« Rejected (filter, JSON, or corruption) ») | Modèle trop faible pour le format JSON, ou dérive du modèle | Journal ; essayer un modèle plus capable ; vérifier que le tag du modèle existe (`ollama list`) |
| L'app ouvre une base vide au démarrage | `last_db_path` pointe vers un fichier disparu → repli silencieux sur `prompt_factory.db` | Sidebar, libellé du chemin de base ; Reload la bonne base (§5) |
| « Error saving prompt » / doublons refusés | `is_duplicate` sur préfixe subject+environment | Comparer avec les entrées existantes (Go to ID) |
| `pip install` au lancement de `run.bat` très lent | `pip install --upgrade pip` à chaque lancement (réseau) | Normal ; coupable aussi en cas de panne réseau |
| VRAM saturée entre deux blocs | Purge seulement entre blocs, pas en plein de passe 2 | Réduire `max_workers` (Advanced settings) |
| Images non trouvées dans un dossier | Extensions limitées à `.jpg .jpeg .png .webp .bmp .tiff .tif` (:133) | Renommer ou ajouter l'extension à `IMAGE_EXTENSIONS` |

---

## 10. Points d'entrée

| Entrée | Commande / action |
|---|---|
| Application principale | double-clic `run.bat` (ou `venv\Scripts\python.exe prompt_architect_en.py`) — `prompt_architect_en.py:3639-3641` |
| Nodes ComfyUI | copier `node pour comfyui/comfyui_prompt_architecte_DB/` dans `ComfyUI/custom_nodes/`, redémarrer ComfyUI (`__init__.py` → `NODE_CLASS_MAPPINGS`) |
| Outil résumé | `tools/résumé un texte littéraire/run.bat` (installe les deps dans le **Python système**) → `pythonw app.py` |
| Base SQLite | tout client SQL pouvant ouvrir les fichiers `.db` (schéma §8) |

---

## 11. Plan de tests

**Tests automatisés existants : aucun** (aucun fichier de test dans le dépôt ni localement — REL-02).

À faire à la main après toute modification :
1. **Démarrage propre** : `run.bat` sans venv (création), avec venv existant ; sans `settings_vram.json` (défauts 32gb/native).
2. **Chaine texte** : petit `.txt` (~50 lignes, plusieurs lieux) avec contexte roman → vérifier blocs détectés, JSON en base, journal, purge VRAM entre blocs.
3. **Doublons** : relancer la même analyse → tout doit être marqué « Duplicate ignored ».
4. **Vision** : 1 image puis un dossier ; vérifier `raw_text = [IMAGE] ...` et le gap-fill si un champ sort vide.
5. **Éditeur** : recherche (essayer un motif avec `%` et `_` — doit être littéral), Go to ID, édition+sauvegarde, suppression, suppression de plage. **Reset IDs : vérifié fonctionnel le 2026-12-21 (test direct sur le venv ; l'ancien BUG-01 était un faux positif).**
6. **Character** : générer avec/sans attributs, copier, sauvegarder.
7. **Mix** : « Get random elements » sur une base non vide → 4 champs de prompts différents.
8. **Advanced settings** : changer URL (mauvaise → « Connection failed »), mode API, valeurs non numériques → message d'erreur ; Apply → profil passe en Custom et survit au redémarrage.
9. **Base** : New / Load / Save as ; vérifier que le chemin mémorisé est rechargé au démarrage suivant.
10. **Node ComfyUI** : Random (mix et full, seed fixe → résultat reproductible), Analyze & Save sur un texte, Stats ; vérifier la compatibilité avec une base écrite par l'app.
10bis. **Outil résumé** : BUG-02 et BUG-03 corrigés le 2026-12-21 (tests hors ligne réussis) — valider manuellement avec un vrai serveur Ollama : liste des modèles non vide, analyse complète sans figement.

---

## 12. Registre des problèmes

IDs identiques dans `SYSTEM_MAP.md` et `system-map.html`. Un problème corrigé reste listé avec son statut, la date et la référence du commit (dépôt git disponible depuis le 2026-12-21).

| ID | Sévérité | Description | Emplacement | Statut |
|---|---|---|---|---|
| BUG-01 | Haute | ~~`reset_ids()` échoue toujours (`LIMIT 1 OFFSET NULL`)~~ **Faux positif — écarté.** Le SQL documenté n'existe nulle part dans le code (local ni GitHub `abc70bb`). Test direct sur le venv de l'app (Python 3.12.10, SQLite 3.49.1) : insertion, suppression d'un ID au milieu, `reset_ids()` → renumérotation correcte 1..N, trous gérés. Aucune correction nécessaire. | `prompt_architect_en.py:993-1016` (`reset_ids`), bouton :2159 | **Faux positif (vérifié 2026-12-21)** |
| BUG-02 | Moyenne | L'outil résumé cassait la liste des modèles : `models_dict['models']` supposait un dict, alors que `ollama.list()` renvoie un objet pydantic depuis ollama ≥ 0.3 → « Erreur Connexion ». **Corrigé le 2026-12-21** : `load_models()` gère les deux formes (dict et objets pydantic) ; les deux formats testés hors ligne (résultat attendu OK). Validation manuelle avec un vrai serveur reste à faire (§13). | `tools/résumé un texte littéraire/app.py` — `load_models()` | **Corrigé (2026-12-21)** |
| BUG-03 | Moyenne | L'outil résumé mettait à jour des widgets Tkinter depuis le thread asyncio de travail (`progress_bar.set`, `result_text.insert`, `update_status`, `reset_ui`) — Tkinter n'est pas thread-safe. **Corrigé le 2026-12-21** : file `_ui_queue` + polling `self.after(100 ms)` (même pattern que `_log_queue` de l'app principale) ; lecture des combos (`model_combo`, `lang_combo`, `file_path`) déplacée dans le thread principal avant le lancement du worker. Testé : 101 messages postés depuis un thread, appliqués proprement par la file. | `app.py` — `_post`, `_poll_ui_queue`, `start_analysis_thread` | **Corrigé (2026-12-21)** |
| BUG-04 | Basse | Les blocs de texte étaient découpés en **lignes** (`lines_per_batch`) sans contrôle de taille : des lignes très longues pouvaient dépasser `num_ctx_detect` → troncature silencieuse par Ollama. **Corrigé le 2026-12-21** : nouvelle fonction `split_into_blocks()` — plafonne chaque bloc à ≈3×(`num_ctx_detect`−2048) caractères et découpe au caractère les lignes surdimensionnées. Testé : non-régression sur contenu normal (blocs identiques à l'ancien algorithme), ligne unique de 250 000 caractères → 3 tranches sans perte, cas limites (vide, blancs, budget exact) OK. | `prompt_architect_en.py` — `split_into_blocks()`, `_load_file()` | **Corrigé (2026-12-21)** |
| REL-01 | Haute | ~~Pas de dépôt git local ; dérive par rapport à GitHub~~ **Résolu (2026-12-21)** : dépôt git initialisé dans `D:\prompt architect`, branche `main` suivant `origin/main` ; l'état de travail a été poussé sur GitHub (correctifs BUG-02/03/04, carte système, manuels français, renommage `node pour comfyui`) ; `tools/` désormais versionné. Restent exclus volontairement (runtime/machine, via `.gitignore`) : `venv/`, `__pycache__/`, `prompt_factory.db`, `settings_vram.json`. | tout le dossier | **Corrigé (2026-12-21)** |
| REL-02 | Moyenne | Aucun test automatisé dans le dépôt ni localement. | — | Ouvert |
| REL-03 | Moyenne | Dépendances non épinglées : `run.bat` installe les dernières versions à chaque lancement (+ `pip install --upgrade pip`, réseau requis) ; l'outil résumé installe dans le Python système (c'est ce qui expose BUG-02). Pas de `requirements.txt`. | `run.bat:47-60` ; `tools/.../run.bat:15-27` | Ouvert |
| REL-04 | Basse | `settings_vram.json` → `last_db_path` vers `D:\prompter_aléatoire_DB\sauvegarde db\prompt_factory - Copie (2).db`, **chemin inexistant** (vérifié) → repli silencieux sur `prompt_factory.db` vide (0 ligne). La banque de prompts réelle est introuvable sur cette machine. | `settings_vram.json`, `prompt_architect_en.py:2900-2909` | Ouvert |
| SEC-01 | Info | Pas d'authentification ni de sandbox (app locale mono-utilisateur, par conception). L'URL Ollama est configurable : les données analysées partent vers l'URL choisie. | `AdvancedSettingsWindow` :2754-2781 | Accepté |
| SEC-02 | Bon | SQL 100 % paramétré, LIKE échappé (`_escape_like`, `ESCAPE '\'`). Vérifié requête par requête. | `prompt_architect_en.py:822-828` et tout `PromptDatabase` | Bon |
| SEC-03 | Info | Chemins de fichiers arbitraires acceptés (dialogs + widget `db_path` du node) — usage local, pas de validation au-delà de l'existence. | node :559-624 ; dialogs app | Accepté |
| SEC-04 | Bon | Aucun secret/clé/jeton dans le code ni les réglages. | inspection | Bon |

---

## 13. Non vérifié, journal de revue sécurité, historique git

### Non vérifié
- Comportement réel d'un serveur Ollama (aucune instance joignable pendant la cartographie) : troncature de contexte (BUG-04), forme exacte des sorties JSON des modèles. Le tag `gemma4:31b` est bien présent localement (`ollama list`, 2026-12-21) — l'ancien BUG-05 a été écarté.
- Reproductions de bout en bout avec un vrai serveur Ollama et une exécution GUI complète : les corrections BUG-02/BUG-03 ont été testées hors ligne (modules simulés), BUG-04 par tests unitaires de `split_into_blocks()`.
- La base de prompts « réelle » de l'utilisateur (chemin absent — REL-04) : le schéma décrit est celui créé par le code et observé sur `prompt_factory.db` (vide).
- Contenu des 3 PDF de manuel (non lus) et des captures d'écran du dépôt.
- Le venv local : paquets installés non audités.
- Publication privée de la page HTML : impossible depuis cet environnement (pas de service d'artifacts). La page est locale : `docs/system-map.html`.

### Journal de revue sécurité
| Date | Revue | Portée | Résultat |
|---|---|---|---|
| 2026-12-21 | Cartographie initiale | tout le code local (app, node, outil, scripts, réglages, schéma DB) | SEC-01..04 ; rien de critique |

**Prochaine revue :** 2027-03-21 (trimestrielle) ou à tout changement de la surface réseau/fichiers.

### Historique git (dépôt GitHub, 29 commits)
L'historique ci-dessous a été cartographié depuis un clone de <https://github.com/lololerigolo60/Prompt-architect> (HEAD `abc70bb`). Le dossier local est depuis le 2026-12-21 un dépôt git synchronisé avec GitHub (REL-01 résolu) ; les commits du 2026-12-21 (correctifs, carte, renommage) ne figurent pas dans ce tableau — régénérer avec `node docs/tools/update-map-history.js` pour les inclure.

<!-- MAP-HISTORY:BEGIN -->
_Généré par `docs/tools/update-map-history.js` le 2026-12-21 — dépôt : HEAD `abc70bb` (2026-07-27)._

| Fichier | Ajouté | Dernier changement (repo) | Commits récents |
|---|---|---|---|
| `prompt_architect_en.py` | c3796db (2026-07-25) Add files via upload | 504aa32 (2026-07-27) Move character attributes to external file | 504aa32, 886f478, b94f67c |
| `character_attributes.py` | 1b01086 (2026-07-27) Add files via upload | 1b01086 (2026-07-27) Add files via upload | 1b01086 |
| `run.bat` | c3796db (2026-07-25) Add files via upload | c3796db (2026-07-25) Add files via upload | c3796db |
| `readme.txt` | c3796db (2026-07-25) Add files via upload | 19ca55b (2026-07-25) Update readme.txt with clearer application instructions | 19ca55b, e849767, edf1dae |
| `README.md` | cda6157 (2026-07-25) Initial commit | abc70bb (2026-07-27) Clarify requirements for Ollama server and models | abc70bb, 563f584, cda6157 |
| `prompt_architect_manual_en.pdf` | c3796db (2026-07-25) Add files via upload | 232bed1 (2026-07-27) Add files via upload | 232bed1, c3796db |
| `node for comfyui/comfyui_prompt_architecte_DB/prompt_architect_node.py` | 49bab9a (2026-07-25) Create prompt_architect_node.py | 51a8b14 (2026-07-25) Update prompt_architect_node.py | 51a8b14, 49bab9a |
| `node for comfyui/comfyui_prompt_architecte_DB/__init__.py` | fcb0a07 (2026-07-25) Create __init__.py | 6db6145 (2026-07-25) Update __init__.py | 6db6145, fcb0a07 |
| `node for comfyui/comfyui_prompt_architecte_DB/README.md` | 00e57b8 (2026-07-25) Create README.md | aa29444 (2026-07-25) Add README for Prompt Architect Node in ComfyUI | aa29444, 00e57b8 |
| `node for comfyui/readme.txt` | 383367f (2026-07-25) Create readme.txt | 65a9301 (2026-07-25) Update readme.txt | 65a9301, 383367f |
| `LICENSE` | cda6157 (2026-07-25) Initial commit | cda6157 (2026-07-25) Initial commit | cda6157 |
| `screen_shot_1.png` | 6d0e871 (2026-07-25) Add files via upload | 6d0e871 (2026-07-25) Add files via upload | 6d0e871 |
| `screen_shot_2.png` | 6d0e871 (2026-07-25) Add files via upload | 6d0e871 (2026-07-25) Add files via upload | 6d0e871 |
| `screen_shot_3.png` | 7a61c1e (2026-07-25) Add files via upload | 7a61c1e (2026-07-25) Add files via upload | 7a61c1e |

Commits du dépôt (récent → ancien) : `abc70bb Clarify requirements for Ollama server and models` · `563f584 Revise README with detailed app features and instructions` · `232bed1 Add files via upload` · `1b01086 Add files via upload` · `504aa32 Move character attributes to external file` · `886f478 Add files via upload` · `b94f67c Add files via upload` · `f69786c Enhance prompt parameters for various VRAM profiles` · `35ab9e1 Refactor Ollama API configuration and settings handling` · `7a61c1e Add files via upload` · `19ca55b Update readme.txt with clearer application instructions` · `e849767 Update readme with installation and usage instructions` · `6d0e871 Add files via upload` · `aa29444 Add README for Prompt Architect Node in ComfyUI` · `00e57b8 Create README.md` · `6db6145 Update __init__.py` · `fcb0a07 Create __init__.py` · `51a8b14 Update prompt_architect_node.py` · `49bab9a Create prompt_architect_node.py` · `65a9301 Update readme.txt` · `383367f Create readme.txt` · `daabfbc Delete test` · `54bdf6d Create test` · `afde22b Delete prompt_architect_node.py` · `edf1dae Add files via upload` · `7b1a544 Delete readme.txt` · `610247a Add files via upload` · `c3796db Add files via upload` · `cda6157 Initial commit`
<!-- MAP-HISTORY:END -->

---

## 14. Journal des modifications de la carte

| Date | Modification |
|---|---|
| 2026-12-21 | Création initiale : cartographie complète du dossier local (app 3641 lignes, node ComfyUI, outil résumé, scripts, base, réglages), registre BUG-01..05 / REL-01..04 / SEC-01..04, bugs BUG-01 reproduit, historique git depuis le clone GitHub. |
| 2026-12-21 | Suppression de BUG-05 : l'utilisateur a confirmé que `gemma4:31b` est bien installé (vérifié via `ollama list`). Faux positif écarté ; registre réduit à BUG-01..04. |
| 2026-12-21 | Correction des bugs restants à la demande de l'utilisateur : **BUG-01** vérifié comme faux positif (`reset_ids` testé directement sur le venv — le SQL `OFFSET NULL` documenté n'existait pas dans le code) ; **BUG-02** corrigé (`load_models` gère dict et pydantic, testé dans les deux formats) ; **BUG-03** corrigé (`_ui_queue` + polling `after`, combos lus dans le thread principal, testé) ; **BUG-04** corrigé (`split_into_blocks` avec plafond en caractères, non-régression + cas limites testés). Carte (MD + HTML) mise à jour : plus aucun bug de code ouvert. |
| 2026-12-21 | **REL-01 résolu** : dépôt git initialisé dans le dossier local (branche `main` → `origin/main`) et GitHub synchronisé (commits poussés : correctifs, carte système, renommage + `.gitignore` + manuels FR). Fichiers GitHub-only restaurés localement (`LICENSE`, `README.md`, captures d'écran, `readme.txt` détaillé) ; manuel EN local commité (l'ancienne version GitHub reste dans l'historique). Registre : plus que REL-02..04 ouverts. |