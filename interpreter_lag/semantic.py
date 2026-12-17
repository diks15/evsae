"""Pemasangan BSu<->BSa dengan waktu + kemiripan makna (opsional).

Pemasangan bawaan EVSAE (``analysis.align_segments``) hanya memakai waktu: DTW
kausal yang mewajibkan setiap kalimat sumber mendapat pasangan dan cenderung
memilih lag terkecil. Akibatnya, bila juru bahasa tertinggal jauh atau melewatkan
satu kalimat, ekor terjemahan kalimat sebelumnya ikut dipasangkan ke kalimat
sumber berikutnya dan EVS menjadi terlalu pendek.

Modul ini menambahkan pemasangan alternatif:
  * biaya waktu SAMA dengan DTW EVSAE (kausal, antisipasi dibobot);
  * ditambah biaya ketidakmiripan makna lintas bahasa (embedding kalimat
    multibahasa, cosine);
  * kalimat sumber boleh tanpa pasangan (omisi) dan segmen BSa boleh tanpa
    pasangan (adisi), masing-masing dengan biaya tetap;
  * satu pasangan boleh berisi 1-3 kalimat sumber x 1-4 segmen BSa.

Pengaturan (W_SEMANTIC dst.) dipilih pada 39 rekaman juru bahasa profesional
lalu diuji tanpa disetel ulang pada verifikasi manual mahasiswa (12 rekaman,
67 pasangan): korelasi EVS per rekaman dengan ukuran manual naik dari 0,21
(waktu saja) menjadi 0,66.

Pustaka ``sentence-transformers`` (beserta PyTorch) TIDAK wajib untuk EVSAE.
Pasang dengan ``pip install -r requirements-semantic.txt``. Model (±470 MB)
diunduh sekali ke folder ``models`` pada pemakaian pertama.
"""

from __future__ import annotations

from .analysis import (
    ANTICIPATION_TOLERANCE,
    ANTICIPATION_WEIGHT,
    CAUSALITY_PENALTY,
    LagRecord,
    Segment,
    renumber_pairs,
)

SEMANTIC_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

W_SEMANTIC = 30.0     # bobot (1 - cosine); cosine 1 = makna sama
OMISSION_COST = 24.0  # biaya kalimat sumber tanpa pasangan
ADDITION_COST = 15.0  # biaya segmen BSa tanpa pasangan
GROUP_COST = 15.0     # biaya tiap segmen tambahan dalam satu pasangan
MAX_NATIVES = 3       # kalimat sumber per pasangan
MAX_INTERPRETERS = 4  # segmen BSa per pasangan
MAX_LAG = 30.0        # lag > 30 dtk tidak dipertimbangkan sebagai pasangan

_MODEL = None


class SemanticUnavailable(RuntimeError):
    """Pustaka atau model untuk pemasangan makna tidak bisa dimuat."""


def is_installed() -> bool:
    """True bila sentence-transformers terpasang (tanpa memuatnya)."""
    import importlib.util

    return importlib.util.find_spec("sentence_transformers") is not None


def load_model():
    """Muat (sekali) model embedding kalimat multibahasa."""
    global _MODEL
    if _MODEL is not None:
        return _MODEL
    if not is_installed():
        raise SemanticUnavailable(
            "sentence-transformers is not installed "
            "(pip install -r requirements-semantic.txt)"
        )
    try:
        from sentence_transformers import SentenceTransformer

        from .transcription import models_dir

        # Utamakan salinan lokal (folder models, lalu cache Hugging Face) agar
        # bisa dipakai luring; unduh ke folder models hanya bila belum ada.
        for kwargs in (
            {"cache_folder": str(models_dir()), "local_files_only": True},
            {"local_files_only": True},
            {"cache_folder": str(models_dir())},
        ):
            try:
                _MODEL = SentenceTransformer(SEMANTIC_MODEL, device="cpu", **kwargs)
                break
            except OSError as exc:
                if "WinError" in str(exc) or "DLL" in str(exc):
                    raise  # torch gagal dimuat: mencoba ulang tidak menolong
                last = exc
        else:
            raise last
    except Exception as exc:  # noqa: BLE001 - DLL torch, unduhan gagal, dst.
        raise SemanticUnavailable(str(exc)) from exc
    return _MODEL


def _time_cost(lag: float) -> float:
    """Biaya waktu, identik dengan matriks biaya ``analysis._dtw_align``."""
    if lag < -ANTICIPATION_TOLERANCE:
        return 1000.0 + (-ANTICIPATION_TOLERANCE - lag) * CAUSALITY_PENALTY
    if lag < 0:
        return -lag * ANTICIPATION_WEIGHT
    return lag


def _span_similarities(model, natives: list[Segment], interpreters: list[Segment]):
    """Matriks cosine untuk setiap gabungan p kalimat sumber x q segmen BSa.

    Hasil: dict (p, q) -> array [a, b]; sel (i, j) = kemiripan natives[i:i+p]
    dengan interpreters[j:j+q].
    """
    import numpy as np

    a, b = len(natives), len(interpreters)
    n_texts = {
        p: [" ".join(s.text for s in natives[i:i + p]) for i in range(a - p + 1)]
        for p in range(1, min(MAX_NATIVES, a) + 1)
    }
    i_texts = {
        q: [" ".join(s.text for s in interpreters[j:j + q]) for j in range(b - q + 1)]
        for q in range(1, min(MAX_INTERPRETERS, b) + 1)
    }
    unique = list(dict.fromkeys(t for v in (*n_texts.values(), *i_texts.values()) for t in v))
    vectors = model.encode(unique, normalize_embeddings=True, batch_size=64)
    lookup = {text: vectors[k] for k, text in enumerate(unique)}
    n_emb = {p: np.array([lookup[t] for t in v]) for p, v in n_texts.items()}
    i_emb = {q: np.array([lookup[t] for t in v]) for q, v in i_texts.items()}
    return {(p, q): n_emb[p] @ i_emb[q].T for p in n_emb for q in i_emb}


def align_segments_semantic(
    native_segments: list[Segment],
    interpreter_segments: list[Segment],
    model=None,
) -> list[LagRecord]:
    """Pasangkan segmen dengan waktu + makna (pemrograman dinamis monoton).

    Keluaran berformat sama dengan ``analysis.align_segments``: daftar
    LagRecord, termasuk record tanpa pasangan (omisi: hanya sumber; adisi:
    hanya BSa) yang diabaikan oleh ``summarize_lags``.
    """
    natives = sorted(native_segments, key=lambda seg: seg.start)
    interpreters = sorted(interpreter_segments, key=lambda seg: seg.start)
    if not natives or not interpreters:
        records = [LagRecord(0, [seg], []) for seg in natives]
        records += [LagRecord(0, [], [seg]) for seg in interpreters]
        return renumber_pairs(records)

    model = model or load_model()
    sims = _span_similarities(model, natives, interpreters)
    a, b = len(natives), len(interpreters)
    inf = float("inf")
    cost = [[inf] * (b + 1) for _ in range(a + 1)]
    back: list[list[tuple[int, int] | None]] = [[None] * (b + 1) for _ in range(a + 1)]
    cost[0][0] = 0.0
    for i in range(a + 1):
        for j in range(b + 1):
            here = cost[i][j]
            if here == inf:
                continue
            if i < a and here + OMISSION_COST < cost[i + 1][j]:
                cost[i + 1][j], back[i + 1][j] = here + OMISSION_COST, (i, j)
            if j < b and here + ADDITION_COST < cost[i][j + 1]:
                cost[i][j + 1], back[i][j + 1] = here + ADDITION_COST, (i, j)
            if i == a or j == b:
                continue
            lag = interpreters[j].start - natives[i].start
            if lag > MAX_LAG:
                continue
            time_cost = _time_cost(lag)
            if time_cost >= 1000.0:
                continue
            for p in range(1, min(MAX_NATIVES, a - i) + 1):
                for q in range(1, min(MAX_INTERPRETERS, b - j) + 1):
                    value = (
                        here
                        + time_cost
                        + W_SEMANTIC * (1.0 - float(sims[(p, q)][i, j]))
                        + GROUP_COST * (p - 1 + q - 1)
                    )
                    if value < cost[i + p][j + q]:
                        cost[i + p][j + q], back[i + p][j + q] = value, (i, j)

    records: list[LagRecord] = []
    i, j = a, b
    while (i, j) != (0, 0):
        prev_i, prev_j = back[i][j]
        records.append(
            LagRecord(0, natives[prev_i:i], interpreters[prev_j:j])
        )
        i, j = prev_i, prev_j
    return renumber_pairs(records[::-1])
