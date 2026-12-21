import os
import asyncio
import queue
import threading
import tkinter as tk
from tkinter import filedialog
import customtkinter as ctk
import ollama

# Imports pour l'extraction des différents formats
from pypdf import PdfReader
import docx2txt
from striprtf.striprtf import rtf_to_text
import ebooklib
from ebooklib import epub
from bs4 import BeautifulSoup

ctk.set_appearance_mode("System")
ctk.set_default_color_theme("blue")

class SummaryApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("Local LLM Document Analyzer - High Performance (RTX 5090 Dedicated)")
        self.geometry("900x750")
        
        self.file_path = ""
        self.available_models = []

        # File de mises à jour UI : le worker asyncio tourne dans un autre
        # thread et Tkinter n'est pas thread-safe. Toutes les modifications
        # d'écran sont postées ici et appliquées par le thread Tk via un
        # polling self.after (même pattern que _log_queue dans l'app principale).
        self._ui_queue = queue.Queue()
        self.after(100, self._poll_ui_queue)

        # Configuration de la grille principale
        self.grid_columnconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(6, weight=1)

        # --- SECTION CONFIGURATION ---
        self.model_label = ctk.CTkLabel(self, text="Modèle Ollama :", font=ctk.CTkFont(weight="bold"))
        self.model_label.grid(row=0, column=0, padx=20, pady=(20, 5), sticky="w")
        
        self.model_combo = ctk.CTkComboBox(self, values=["Chargement..."], width=250)
        self.model_combo.grid(row=1, column=0, padx=20, pady=5, sticky="w")

        self.lang_label = ctk.CTkLabel(self, text="Langue de sortie :", font=ctk.CTkFont(weight="bold"))
        self.lang_label.grid(row=0, column=1, padx=20, pady=(20, 5), sticky="w")
        
        self.lang_combo = ctk.CTkComboBox(self, values=["Français", "Anglais"], width=150)
        self.lang_combo.grid(row=1, column=1, padx=20, pady=5, sticky="w")
        self.lang_combo.set("Français")

        # --- SECTION FICHIER ---
        self.file_button = ctk.CTkButton(self, text="Choisir un document", command=self.browse_file)
        self.file_button.grid(row=2, column=0, columnspan=2, padx=20, pady=15, sticky="w")
        
        self.file_label = ctk.CTkLabel(self, text="Aucun fichier sélectionné (Formats : txt, pdf, docx, rtf, epub)", text_color="gray")
        self.file_label.grid(row=2, column=0, columnspan=2, padx=(180, 20), pady=15, sticky="w")

        # --- SECTION BOUTONS D'ACTION ---
        self.btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.btn_frame.grid(row=3, column=0, columnspan=2, padx=20, pady=10, sticky="ew")
        
        self.summary_button = ctk.CTkButton(
            self.btn_frame, 
            text="Générer Résumé", 
            command=lambda: self.start_analysis_thread("summary"), 
            state="disabled"
        )
        self.summary_button.pack(side="left", padx=(0, 10))

        self.char_button = ctk.CTkButton(
            self.btn_frame, 
            text="Analyser Personnages", 
            command=lambda: self.start_analysis_thread("characters"), 
            state="disabled"
        )
        self.char_button.pack(side="left", padx=10)

        self.env_button = ctk.CTkButton(
            self.btn_frame, 
            text="Analyser Environnements", 
            command=lambda: self.start_analysis_thread("environments"), 
            state="disabled"
        )
        self.env_button.pack(side="left", padx=10)

        # --- SECTION PROGRESSION & STATUS ---
        self.progress_bar = ctk.CTkProgressBar(self, mode="determinate")
        self.progress_bar.grid(row=4, column=0, columnspan=2, padx=20, pady=(10, 5), sticky="ew")
        self.progress_bar.set(0)
        
        self.status_label = ctk.CTkLabel(self, text="", font=ctk.CTkFont(size=12))
        self.status_label.grid(row=5, column=0, columnspan=2, padx=20, pady=(0, 10), sticky="w")

        # --- ZONE DE TEXTE RESULTAT ---
        self.result_label = ctk.CTkLabel(self, text="Résultats de l'analyse :", font=ctk.CTkFont(weight="bold"))
        self.result_label.grid(row=6, column=0, columnspan=2, padx=20, pady=(5, 5), sticky="w")

        self.result_text = ctk.CTkTextbox(self, wrap="word")
        self.result_text.grid(row=7, column=0, columnspan=2, padx=20, pady=(0, 20), sticky="nsew")

        self.load_models()

    def set_action_buttons_state(self, state):
        self.summary_button.configure(state=state)
        self.char_button.configure(state=state)
        self.env_button.configure(state=state)

    def load_models(self):
        try:
            models_resp = ollama.list()
            # ollama >= 0.3 renvoie un objet pydantic (ListResponse) dont les
            # entrées sont des objets, plus des dicts : gérer les deux formes
            # (ancienne API par dicts et API pydantic courante).
            if isinstance(models_resp, dict):
                models_list = models_resp.get("models", [])
            else:
                models_list = getattr(models_resp, "models", None) or []
            names = []
            for model in models_list:
                if isinstance(model, dict):
                    name = model.get("model") or model.get("name")
                else:
                    name = getattr(model, "model", None) or getattr(model, "name", None)
                if name:
                    names.append(name)
            self.available_models = names
            if self.available_models:
                self.model_combo.configure(values=self.available_models)
                self.model_combo.set(self.available_models[0])
                if self.file_path:
                    self.set_action_buttons_state("normal")
            else:
                self.model_combo.configure(values=["Aucun modèle trouvé"])
                self.model_combo.set("Aucun modèle trouvé")
        except Exception:
            self.model_combo.configure(values=["Erreur Connexion"])
            self.model_combo.set("Erreur Connexion")
            self.update_status("Ollama est-il lancé en arrière-plan ?", "red")

    def browse_file(self):
        file_types = [
            ("Tous les formats supportés", "*.txt *.pdf *.docx *.rtf *.epub"),
            ("Fichiers Texte", "*.txt"),
            ("Fichiers PDF", "*.pdf"),
            ("Documents Word", "*.docx"),
            ("Fichiers Rich Text", "*.rtf"),
            ("Livres EPUB", "*.epub")
        ]
        file_selected = filedialog.askopenfilename(filetypes=file_types)
        if file_selected:
            self.file_path = file_selected
            file_size_kb = os.path.getsize(self.file_path) / 1024
            self.file_label.configure(text=f"{os.path.basename(self.file_path)} ({file_size_kb:.1f} Ko)", text_color="green")
            if self.available_models:
                self.set_action_buttons_state("normal")

    def extract_text(self, filepath):
        ext = os.path.splitext(filepath)[1].lower()
        if ext == ".txt":
            with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                return f.read()
        elif ext == ".pdf":
            reader = PdfReader(filepath)
            return "\n".join([page.extract_text() for page in reader.pages if page.extract_text()])
        elif ext == ".docx":
            return docx2txt.process(filepath)
        elif ext == ".rtf":
            with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                return rtf_to_text(f.read())
        elif ext == ".epub":
            book = epub.read_epub(filepath)
            text_parts = []
            for item in book.get_items():
                if item.get_type() == ebooklib.ITEM_DOCUMENT:
                    soup = BeautifulSoup(item.get_content(), 'html.parser')
                    text_parts.append(soup.get_text())
            return "\n".join(text_parts)
        else:
            raise ValueError("Format non supporté.")

    def chunk_text(self, text, chunk_size=50000): 
        # Grâce aux 32 Go de VRAM, on augmente le chunk_size à ~50 000 caractères (env. 10k-12k tokens)
        words = text.split()
        chunks = []
        current_chunk = []
        current_length = 0
        
        for word in words:
            current_chunk.append(word)
            current_length += len(word) + 1
            if current_length >= chunk_size:
                chunks.append(" ".join(current_chunk))
                current_chunk = []
                current_length = 0
        if current_chunk:
            chunks.append(" ".join(current_chunk))
        return chunks

    def get_prompts(self, mode, target_lang):
        if target_lang == "Anglais":
            if mode == "characters":
                prompt_chunk = "Extract all names of characters present in this excerpt. For each character, report any physical descriptions, clothing details, or traits explicitly mentioned:\n\n"
                prompt_final = "Consolidate these character notes into a detailed, well-structured list in English. Group by character name, detailing physical appearance and attire:\n\n"
            elif mode == "environments":
                prompt_chunk = "Extract all important settings, locations, and environments described in this excerpt with sensory and visual details:\n\n"
                prompt_final = "Consolidate these location notes into a comprehensive, structured guide in English detailing physical, architectural, and atmospheric features:\n\n"
            else:
                prompt_chunk = "Write a concise summary of the following text in English:\n\n"
                prompt_final = "Write a comprehensive and logical global summary of the whole document in English based on these section summaries:\n\n"
        else:
            if mode == "characters":
                prompt_chunk = "Extrais tous les noms de personnages dans cet extrait avec toutes leurs descriptions physiques et vestimentaires relatives :\n\n"
                prompt_final = "Fusionne ces fiches pour établir une liste globale détaillée en français des personnages avec leur apparence physique et vestimentaire :\n\n"
            elif mode == "environments":
                prompt_chunk = "Extrais tous les lieux et environnements décrits dans cet extrait avec leurs détails visuels et leur atmosphère :\n\n"
                prompt_final = "Rédige une synthèse détaillée en français des principaux environnements de l'œuvre (architecture, décor, ambiance) :\n\n"
            else:
                prompt_chunk = "Rédige un résumé condensé du texte suivant en français :\n\n"
                prompt_final = "Rédige une synthèse globale et structurée en français de l'ensemble du document :\n\n"

        return prompt_chunk, prompt_final

    def start_analysis_thread(self, mode):
        self.set_action_buttons_state("disabled")
        self.file_button.configure(state="disabled")
        self.result_text.delete("1.0", tk.END)
        # Lecture des widgets faite ICI (thread principal) uniquement :
        # Tkinter n'est pas thread-safe, les valeurs sont passées au worker.
        selected_model = self.model_combo.get()
        target_lang = self.lang_combo.get()
        file_path = self.file_path
        # Exécution du loop asynchrone dans un thread d'arrière-plan
        threading.Thread(
            target=lambda: asyncio.run(
                self.process_analysis_async(mode, selected_model, target_lang, file_path)
            ),
            daemon=True
        ).start()

    async def process_analysis_async(self, mode, selected_model, target_lang, file_path):
        prompt_chunk, prompt_final = self.get_prompts(mode, target_lang)

        labels = {"summary": "du résumé", "characters": "des personnages", "environments": "des environnements"}
        current_task_label = labels.get(mode, "")

        try:
            self.update_status("Extraction du texte...", "blue")
            raw_text = self.extract_text(file_path)
            if not raw_text.strip():
                raise ValueError("Document vide.")
        except Exception as e:
            self.update_status(f"Erreur : {str(e)}", "red")
            self.reset_ui()
            return

        # Découpage plus large (ex: 50 000 caractères par bloc au lieu de 25 000)
        chunks = self.chunk_text(raw_text, chunk_size=50000)
        total_chunks = len(chunks)
        
        self.update_status(f"Traitement parallèle de {total_chunks} blocs sur RTX 5090...", "blue")

        # Configuration VRAM / Contexte optimisé pour la RTX 5090
        options_gpu = {
            "num_ctx": 16384,   # Rehausse le contexte à 16k tokens (large buffer dans la VRAM de 32GB)
            "temperature": 0.3
        }

        async_client = ollama.AsyncClient()

        # Fonction asynchrone pour traiter un chunk unique
        async def process_chunk(index, text_chunk):
            try:
                res = await async_client.generate(
                    model=selected_model, 
                    prompt=prompt_chunk + text_chunk,
                    options=options_gpu
                )
                return index, res['response']
            except Exception as ex:
                return index, f"[Erreur partie {index+1}: {str(ex)}]"

        # Lancement parallèle limité (Semaphore à 2 ou 3 tâches simultanées pour maximiser le débit GPU sans saturation OOM)
        semaphore = asyncio.Semaphore(2)

        async def worker(index, text_chunk):
            async with semaphore:
                res = await process_chunk(index, text_chunk)
                # Mise à jour de la barre de progression (postée dans la file
                # UI : ce code tourne dans le thread du worker, pas dans Tk).
                self._post(self.progress_bar.set, (index + 1) / total_chunks * 0.8)
                return res

        tasks = [worker(i, chunk) for i, chunk in enumerate(chunks)]
        results = await asyncio.gather(*tasks)

        # Trier les résultats dans l'ordre d'origine
        results.sort(key=lambda x: x[0])
        partial_results = [r[1] for r in results]

        # Phase Reduce (Synthèse finale)
        self.update_status(f"Génération de la synthèse finale ({current_task_label})...", "blue")
        self._post(self.progress_bar.set, 0.9)
        combined_context = "\n\n--- Extraits ---\n\n".join(partial_results)

        try:
            final_res = await async_client.generate(
                model=selected_model, 
                prompt=prompt_final + combined_context,
                options={"num_ctx": 32768, "temperature": 0.4} # Utilisation d'une fenêtre étendue à 32k tokens pour la synthèse
            )
            
            self._post(self.result_text.insert, tk.END, final_res['response'])
            self.update_status(f"Analyse {current_task_label} terminée !", "green")
            self._post(self.progress_bar.set, 1.0)
        except Exception as e:
            self.update_status(f"Erreur synthèse finale : {str(e)}", "red")

        self.reset_ui()

    # ------------------------------------------------------------------
    # Mises à jour UI thread-safe : le worker asyncio poste dans une file,
    # le thread Tk applique (polling after). Tkinter n'étant pas thread-safe,
    # appeler configure/set/insert directement depuis un autre thread peut
    # planter ou corrompre l'affichage.
    # ------------------------------------------------------------------
    def _post(self, func, *args):
        self._ui_queue.put((func, args))

    def _poll_ui_queue(self):
        try:
            while True:
                func, args = self._ui_queue.get_nowait()
                try:
                    func(*args)
                except Exception as e:
                    print(f"[UI] Erreur de mise à jour : {e}")
        except queue.Empty:
            pass
        self.after(100, self._poll_ui_queue)

    def update_status(self, text, color="black"):
        """Appelable depuis n'importe quel thread (y compris le worker)."""
        self._post(self._apply_status, text, color)

    def _apply_status(self, text, color="black"):
        color_map = {"blue": "#3b8ed0", "green": "#2fa572", "red": "#dc3545", "black": "gray"}
        self.status_label.configure(text=text, text_color=color_map.get(color, "gray"))

    def reset_ui(self):
        """Appelable depuis n'importe quel thread (y compris le worker)."""
        self._post(self._apply_reset_ui)

    def _apply_reset_ui(self):
        self.set_action_buttons_state("normal")
        self.file_button.configure(state="normal")

if __name__ == "__main__":
    app = SummaryApp()
    app.mainloop()