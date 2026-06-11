"""
PDF → Audiobook  —  Backend Flask
Dépendances :  pip install flask pypdf2 gtts pydub

Structure attendue :
  app.py
  templates/
    app.html        ← le fichier HTML retravaillé
  static/
    audio/          ← les MP3 générés (créé automatiquement)
"""

import os
import uuid
import logging
from pathlib import Path

from flask import (
    Flask, request, jsonify, render_template,
    send_from_directory, url_for
)

# PDF reading
try:
    from pypdf import PdfReader          # pypdf >= 3.x  (recommandé)
except ImportError:
    from PyPDF2 import PdfReader         # PyPDF2 fallback

# TTS
from gtts import gTTS
from gtts.lang import tts_langs

# ── Config ──────────────────────────────────────────────────────────────────

app = Flask(__name__)

UPLOAD_FOLDER = Path("static/audio")
UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)

MAX_FILE_SIZE = 50 * 1024 * 1024          # 50 MB
ALLOWED_LANGS = {"fr", "en", "es", "de", "it", "pt", "ar", "zh"}

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)


# ── Helpers ──────────────────────────────────────────────────────────────────

def extract_text(pdf_bytes: bytes) -> str:
    """Extrait tout le texte d'un PDF (bytes)."""
    import io
    reader = PdfReader(io.BytesIO(pdf_bytes))
    parts = []
    for page in reader.pages:
        text = page.extract_text() or ""
        parts.append(text.strip())
    full = "\n\n".join(p for p in parts if p)
    if not full.strip():
        raise ValueError("Le PDF ne contient pas de texte extractible (PDF scanné ?).")
    return full


def text_to_mp3(text: str, lang: str, speed: float, output_path: Path) -> None:
    """
    Convertit du texte en MP3 avec gTTS.
    gTTS ne gère pas la vitesse nativement ; on utilise pydub si speed != 1.0.
    """
    # Vérification de la langue
    available = tts_langs()
    if lang not in available:
        lang = "fr"  # fallback silencieux

    tts = gTTS(text=text, lang=lang, slow=(speed < 0.8))
    tts.save(str(output_path))

    # Ajustement vitesse via pydub si nécessaire
    if abs(speed - 1.0) > 0.05:
        try:
            from pydub import AudioSegment
            audio = AudioSegment.from_mp3(str(output_path))
            # pydub : speedup via frame_rate trick
            new_rate = int(audio.frame_rate * speed)
            sped = audio._spawn(audio.raw_data, overrides={"frame_rate": new_rate})
            sped = sped.set_frame_rate(44100)
            sped.export(str(output_path), format="mp3")
            log.info("Vitesse ajustée à %.1fx avec pydub", speed)
        except ImportError:
            log.warning("pydub non installé — vitesse non appliquée (pip install pydub)")
        except Exception as exc:
            log.warning("Ajustement vitesse échoué : %s", exc)


def cleanup_old_files(folder: Path, max_files: int = 50) -> None:
    """Supprime les fichiers les plus anciens si la limite est atteinte."""
    files = sorted(folder.glob("*.mp3"), key=lambda f: f.stat().st_mtime)
    while len(files) > max_files:
        files.pop(0).unlink(missing_ok=True)


# ── Routes ───────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    """Page principale."""
    return render_template("app.html")


@app.route("/convert", methods=["POST"])
def convert():
    """
    POST /convert
    Form-data :
        pdf      — fichier PDF
        language — code langue (fr, en, es, …)
        voice    — female | male  (indicatif, gTTS n'a pas de contrôle voix)
        speed    — float 0.5 – 2.0

    Réponse JSON :
        { "audio_url": "audio/<filename>.mp3", "filename": "<filename>.mp3" }
    ou
        { "error": "message" }  + status 4xx / 5xx
    """
    # ── Validation fichier ──
    if "pdf" not in request.files:
        return jsonify(error="Aucun fichier reçu."), 400

    pdf_file = request.files["pdf"]

    if not pdf_file.filename or not pdf_file.filename.lower().endswith(".pdf"):
        return jsonify(error="Le fichier doit être un PDF."), 400

    pdf_bytes = pdf_file.read()

    if len(pdf_bytes) == 0:
        return jsonify(error="Le fichier est vide."), 400

    if len(pdf_bytes) > MAX_FILE_SIZE:
        return jsonify(error="Le fichier dépasse la limite de 50 MB."), 413

    # ── Paramètres ──
    lang  = request.form.get("language", "fr").strip()[:10]
    speed = float(request.form.get("speed", "1.0"))
    speed = max(0.5, min(2.0, speed))     # clamp
    # voice = request.form.get("voice", "female")  # gTTS ne distingue pas encore

    # ── Extraction texte ──
    try:
        text = extract_text(pdf_bytes)
    except ValueError as exc:
        return jsonify(error=str(exc)), 422
    except Exception as exc:
        log.exception("Erreur extraction PDF")
        return jsonify(error=f"Impossible de lire le PDF : {exc}"), 500

    log.info("Texte extrait : %d caractères", len(text))

    # Tronquer pour éviter des fichiers audio gigantesques (optionnel)
    MAX_CHARS = 200_000
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS]
        log.warning("Texte tronqué à %d caractères", MAX_CHARS)

    # ── Génération MP3 ──
    filename  = f"{uuid.uuid4().hex}.mp3"
    out_path  = UPLOAD_FOLDER / filename

    try:
        text_to_mp3(text, lang, speed, out_path)
    except Exception as exc:
        log.exception("Erreur génération TTS")
        return jsonify(error=f"Erreur lors de la synthèse vocale : {exc}"), 500

    # Nettoyage des anciens fichiers
    cleanup_old_files(UPLOAD_FOLDER)

    audio_url = f"audio/{filename}"
    log.info("MP3 généré : %s", out_path)

    return jsonify(audio_url=audio_url, filename=filename)


@app.route("/static/audio/<path:filename>")
def serve_audio(filename: str):
    """Sert les fichiers audio générés."""
    return send_from_directory(UPLOAD_FOLDER, filename)


@app.errorhandler(413)
def request_entity_too_large(_):
    return jsonify(error="Fichier trop volumineux (max 50 MB)."), 413


@app.errorhandler(500)
def internal_error(exc):
    log.exception("Erreur interne")
    return jsonify(error="Erreur interne du serveur."), 500


# ── Lancement ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("━" * 50)
    print("  PDF Audiobook — Flask backend")
    print("  http://127.0.0.1:5000")
    print("━" * 50)
    app.run(debug=True, port=5000)
