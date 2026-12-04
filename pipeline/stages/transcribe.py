"""Stage 2: transkrip dengan timestamp per kata.

Input  : ctx[audio], ctx[workdir], ctx[deadline], ctx[meta]
Output : words.json     -> [{"i", "w", "s", "e"}]        caption karaoke (Stage 5)
         sentences.json -> [{"text", "s", "e"}]          bahan LLM (Stage 3)

Stage ini tidak tahu-menahu soal implementasi Gemini Transcribe — cuma
memanggil asr.transcribe() lewat kontraknya.
"""
import json
import math
from pathlib import Path

import asr
from utils.ffmpeg_helpers import ffmpeg
from utils.logging import get

log = get(__name__)

CHUNK_SEC = 600.0  # 10 menit


def _chunks(audio: Path, workdir: Path, duration: float, deadline) -> tuple[list, list]:
    """Cabang untuk audio yang lebih panjang dari batas aman per permintaan.

    CHUNK_SEC dipatok 10 menit untuk menjaga kualitas timestamp kata pada
    sumber panjang. Sengaja dibiarkan sederhana: potong tepat di batas chunk
    tanpa menyesuaikan ke jeda bicara. Satu kata terpotong di batas itu tidak
    mengubah hasil seleksi momen.
    """
    words: list[dict] = []
    sentences: list[dict] = []
    n = math.ceil(duration / CHUNK_SEC)
    log.info("audio melebihi batas provider, dipecah jadi %d chunk", n)
    for i in range(n):
        off = i * CHUNK_SEC
        part = workdir / f"chunk{i}.ogg"
        ffmpeg(
            [
                # Nama diambil dari argumen, bukan ditulis literal: cabang ini
                # cuma hidup pada audio panjang, jadi kaitan diam-diam ke satu
                # nama file akan rusak tanpa ketahuan sampai ada yang benar-benar
                # memproses podcast panjang.
                "-ss", f"{off:.3f}", "-i", audio.name,
                "-t", f"{min(CHUNK_SEC, duration - off):.3f}",
                "-c:a", "libopus", "-b:a", "24k", "-ac", "1", "-ar", "16000",
                part.name,
            ],
            deadline,
            cwd=workdir,
            cap=300,
        )
        w, s = asr.transcribe(part, off)
        words += w
        sentences += s
        part.unlink(missing_ok=True)
    return words, sentences


def run(ctx: dict) -> dict:
    audio: Path = ctx["audio"]
    workdir: Path = ctx["workdir"]
    duration = float(ctx["meta"]["duration"])

    # Diperiksa di luar pemanggilan ber-retry: key kosong adalah salah
    # konfigurasi, bukan kegagalan sementara, dan me-retry-nya hanya menunda
    # pesan error yang sudah pasti.
    asr.check_config()

    if audio.stat().st_size <= asr.size_limit() and duration <= min(asr.duration_limit(), CHUNK_SEC):
        words, sentences = asr.transcribe(audio, 0.0)
    else:
        words, sentences = _chunks(audio, workdir, duration, ctx["deadline"])

    if not words:
        raise RuntimeError("Transkrip kosong — audio kemungkinan tanpa suara")

    timestamp_invalid = sum(
        not math.isfinite(w["s"])
        or not math.isfinite(w["e"])
        or w["s"] < 0
        or w["e"] <= w["s"]
        or w["e"] > duration + 0.5
        for w in words
    )
    if timestamp_invalid:
        raise RuntimeError(
            f"Transkrip memiliki {timestamp_invalid} kata bertimestamp di luar durasi video; "
            "hasil dibatalkan agar batas klip tidak salah. Coba proses ulang sumber."
        )

    # Re-index setelah semua chunk digabung; `i` inilah yang dipakai LLM di
    # Stage 3 untuk menunjuk batas segmen.
    words.sort(key=lambda w: w["s"])
    words = [
        {"i": i, "w": w["w"], "s": w["s"], "e": w["e"]} for i, w in enumerate(words)
    ]
    sentences.sort(key=lambda s: s["s"])

    (workdir / "words.json").write_text(
        json.dumps(words, ensure_ascii=False), encoding="utf-8"
    )
    (workdir / "sentences.json").write_text(
        json.dumps(sentences, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    log.info(
        "transkrip: %d kata, %d kalimat, %.0f detik",
        len(words), len(sentences), words[-1]["e"],
    )
    return {"words": words, "sentences": sentences}
