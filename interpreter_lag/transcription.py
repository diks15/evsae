from __future__ import annotations

import os
from pathlib import Path
import sys

from .analysis import SOURCE_INTERPRETER, SOURCE_NATIVE, Segment
from .i18n import t


def app_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def models_dir() -> Path:
    """Folder penyimpanan model. Model faster-whisper diunduh sekali ke sini."""
    directory = app_base_dir() / "models"
    directory.mkdir(exist_ok=True)
    return directory


# Cache model agar tidak dimuat ulang setiap transkripsi (pemuatan model mahal).
_MODEL_CACHE: dict[tuple[str, str, str], object] = {}

_cuda_libraries_ready = False
# True setelah GPU terbukti tidak bisa dipakai (mis. DLL CUDA tidak ada di
# versi portable); sejak itu semua transkripsi langsung memakai CPU.
_force_cpu = False


def _ensure_cuda_libraries() -> None:
    """Daftarkan folder DLL CUDA dari paket pip nvidia-* (khusus Windows).

    Di Windows, ctranslate2 tidak otomatis menemukan DLL CUDA yang dipasang
    lewat pip (nvidia-cublas-cu12, nvidia-cudnn-cu12). Folder `bin`-nya perlu
    ditambahkan ke `PATH` agar inferensi GPU bisa berjalan.
    """
    global _cuda_libraries_ready
    if _cuda_libraries_ready:
        return
    _cuda_libraries_ready = True

    if sys.platform != "win32":
        return
    try:
        import nvidia
    except ImportError:
        return

    bin_dirs: list[str] = []
    for root in getattr(nvidia, "__path__", []):
        base = Path(root)
        if not base.is_dir():
            continue
        for package_dir in base.iterdir():
            bin_dir = package_dir / "bin"
            if bin_dir.is_dir():
                bin_dirs.append(str(bin_dir))

    if not bin_dirs:
        return

    if hasattr(os, "add_dll_directory"):
        for bin_dir in bin_dirs:
            try:
                os.add_dll_directory(bin_dir)
            except OSError:
                pass
    os.environ["PATH"] = os.pathsep.join(bin_dirs) + os.pathsep + os.environ.get("PATH", "")


def _select_device() -> tuple[str, str]:
    """Pilih perangkat & tipe komputasi.

    GPU NVIDIA dipakai bila tersedia. `int8_float16` hemat VRAM sehingga aman
    untuk GPU laptop dengan memori terbatas (mis. 4 GB), dengan akurasi yang
    praktis sama. Bila tidak ada GPU, jatuh ke CPU dengan kuantisasi int8.
    """
    if _force_cpu:
        return "cpu", "int8"
    _ensure_cuda_libraries()
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0 and _cuda_runtime_loadable():
            return "cuda", "int8_float16"
    except Exception:  # noqa: BLE001 - deteksi GPU bersifat best-effort
        pass
    return "cpu", "int8"


# DLL yang dibutuhkan ctranslate2 4.x untuk inferensi GPU di Windows.
_WINDOWS_CUDA_DLLS = ("cublas64_12.dll", "cudnn64_9.dll")


def _cuda_runtime_loadable() -> bool:
    """Cek apakah DLL CUDA benar-benar bisa dimuat.

    Driver NVIDIA saja membuat get_cuda_device_count() > 0, tetapi cuBLAS/cuDNN
    belum tentu terpasang (mis. versi portable sengaja tidak membawanya).
    Tanpa cek ini model dimuat di GPU lalu transkripsi gagal di tengah jalan.
    """
    if sys.platform != "win32":
        return True
    import ctypes

    for dll in _WINDOWS_CUDA_DLLS:
        try:
            ctypes.WinDLL(dll)
        except OSError:
            return False
    return True


def _is_cuda_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    return any(key in message for key in ("cuda", "cublas", "cudnn", "gpu"))


def _load_model(model_name: str) -> object:
    """Muat (atau ambil dari cache) model faster-whisper.

    Bila pemuatan di GPU gagal (mis. VRAM tidak cukup), otomatis jatuh ke CPU.
    """
    from faster_whisper import WhisperModel

    device, compute_type = _select_device()
    key = (model_name, device, compute_type)
    if key in _MODEL_CACHE:
        return _MODEL_CACHE[key]

    try:
        model = WhisperModel(
            model_name,
            device=device,
            compute_type=compute_type,
            download_root=str(models_dir()),
        )
    except Exception:  # noqa: BLE001 - fallback ke CPU bila GPU bermasalah
        if device == "cpu":
            raise
        cpu_key = (model_name, "cpu", "int8")
        if cpu_key not in _MODEL_CACHE:
            _MODEL_CACHE[cpu_key] = WhisperModel(
                model_name,
                device="cpu",
                compute_type="int8",
                download_root=str(models_dir()),
            )
        return _MODEL_CACHE[cpu_key]

    _MODEL_CACHE[key] = model
    return model


_SENTENCE_END_CHARS = frozenset(".!?。！？")

# Ambang deteksi "tanda baca gagal": satu segmen yang menutupi sebagian besar
# rekaman berarti Whisper mengembalikan tuturan tanpa tanda baca kalimat sama
# sekali. Lazim terjadi pada tuturan spontan bahasa Indonesia.
_UNPUNCTUATED_SHARE = 0.5
_UNPUNCTUATED_MIN_DURATION = 20.0

# Parameter pemotongan cadangan berbasis jeda antarkata.
_GAP_SPLIT_TARGET = 12.0
_GAP_SPLIT_MIN = 0.35

# Segmentasi khusus rekaman penerjemah (BSa). Tuturan juru bahasa tersusun dari
# potongan-potongan yang dipisah jeda, sering tanpa tanda baca yang andal, dan
# rekaman kerap memuat obrolan sebelum/sesudah tugas. Tanpa pemecahan di jeda,
# Whisper menggabungkan beberapa kalimat (atau obrolan + terjemahan) menjadi satu
# segmen panjang yang waktu mulainya tertarik jauh ke depan, sehingga DTW salah
# memasangkan dan EVS menjadi sangat negatif/positif.
_INTERP_PAUSE_SPLIT = 1.0      # jeda antarkata (dtk) yang selalu menjadi batas segmen
_INTERP_MAX_SEGMENT = 12.0     # segmen lebih panjang dipecah di jeda terlebar yang terdengar
_HESITATION_MAX_WORDS = 3      # potongan <= 3 kata tanpa tanda baca lalu jeda = jeda berpikir, tidak dipisah
_HESITATION_MAX_PAUSE = 3.0    # jeda berpikir lebih panjang dari ini tetap menjadi batas segmen
_SPLIT_MIN_PAUSE = 0.3         # pemotongan segmen panjang hanya di jeda >= 0,3 dtk (stempel waktu atau energi)
_SPLIT_MIN_WORDS = 5           # tiap bagian hasil pemotongan segmen panjang minimal 5 kata
_ONSET_FRAME = 0.01            # langkah bingkai energi (dtk)
_ONSET_WINDOW = 0.02           # panjang bingkai energi (dtk)
_ONSET_BELOW_P95_DB = 15.0     # ambang suara = persentil-95 energi rekaman - 15 dB
_ONSET_RUN = 5                 # butuh 5 bingkai (50 ms) berturut-turut di atas ambang
_REPEAT_MEMORY = 3             # segmen identik dengan salah satu dari 3 segmen terakhir = halusinasi


def _build_segment(words: list, idx: int, source: str) -> Segment | None:
    text = "".join(w.word for w in words).strip()
    if not text:
        return None
    return Segment(
        index=idx,
        start=float(words[0].start),
        end=float(words[-1].end),
        text=text,
        source=source,
    )


def _split_on_gaps(words: list) -> list[list]:
    """Pecah daftar kata di jeda terpanjang sampai tiap bagian cukup pendek.

    Dipakai hanya bila pemotongan per tanda baca gagal. Pemotongan dilakukan
    rekursif di jeda antarkata terlebar, sehingga batas segmen jatuh di tempat
    penutur benar-benar berhenti, bukan di titik waktu yang sembarang.
    """
    if len(words) < 2:
        return [words]
    start = float(words[0].start)
    duration = float(words[-1].end) - start
    if duration <= _GAP_SPLIT_TARGET:
        return [words]

    def _widest(lo: float, hi: float) -> tuple[int, float]:
        """Jeda terlebar di antara kata yang jatuh pada rentang waktu tertentu."""
        idx, widest = -1, -1.0
        for i in range(1, len(words)):
            if not lo <= float(words[i].start) - start <= hi:
                continue
            gap = float(words[i].start) - float(words[i - 1].end)
            if gap > widest:
                idx, widest = i, gap
        return idx, widest

    best_idx, best_gap = _widest(0.0, duration)
    if best_idx < 0:
        return [words]

    if best_gap < _GAP_SPLIT_MIN:
        # Tuturan mengalir tanpa jeda yang jelas. Blok yang masih sangat panjang
        # tetap dipotong, tetapi hanya di sekitar tengahnya, agar setiap potongan
        # berkurang separuh alih-alih mengelupas satu kata per pemotongan.
        if duration <= 2 * _GAP_SPLIT_TARGET:
            return [words]
        best_idx, _ = _widest(0.25 * duration, 0.75 * duration)
        if best_idx < 0:
            return [words]

    return _split_on_gaps(words[:best_idx]) + _split_on_gaps(words[best_idx:])


def _punctuation_failed(segments: list[Segment], all_words: list) -> bool:
    if not segments or not all_words:
        return False
    if len(segments) <= 1:
        return True
    span = float(all_words[-1].end) - float(all_words[0].start)
    if span <= 0:
        return False
    longest = max(seg.end - seg.start for seg in segments)
    return longest >= _UNPUNCTUATED_MIN_DURATION and longest / span >= _UNPUNCTUATED_SHARE


def _words_to_sentence_segments(
    all_words: list,
    source: str,
) -> list[Segment]:
    """Kelompokkan daftar kata (Word dari faster-whisper) menjadi segmen per kalimat.

    Pemisahan utama dilakukan di setiap kata yang diakhiri tanda baca kalimat
    (. ! ?). Pendekatan ini menyamakan granularitas antara rekaman native
    dan penerjemah sehingga DTW bisa mencocokkan kalimat-ke-kalimat,
    bukan blok-ke-blok.

    Bila ASR mengembalikan tuturan tanpa tanda baca — sehingga seluruh rekaman
    jatuh menjadi satu blok — pemotongan diulang berdasarkan jeda antarkata.
    Tanpa cadangan ini, rekaman semacam itu hanya menghasilkan satu pasangan
    dan nilai EVS-nya menjadi artefak, bukan pengukuran.
    """
    segments: list[Segment] = []
    current: list = []

    def _flush(idx: int) -> int:
        nonlocal current
        if not current:
            return idx
        segment = _build_segment(current, idx, source)
        if segment is not None:
            segments.append(segment)
            idx += 1
        current = []
        return idx

    seg_index = 1
    for word in all_words:
        current.append(word)
        # Potong di akhir kalimat (tanda baca terakhir pada kata ini).
        stripped = word.word.rstrip()
        if stripped and stripped[-1] in _SENTENCE_END_CHARS:
            seg_index = _flush(seg_index)

    # Sisa kata yang belum membentuk kalimat lengkap.
    _flush(seg_index)

    if not _punctuation_failed(segments, all_words):
        return segments

    rebuilt: list[Segment] = []
    for chunk in _split_on_gaps(list(all_words)):
        segment = _build_segment(chunk, len(rebuilt) + 1, source)
        if segment is not None:
            rebuilt.append(segment)
    return rebuilt or segments


def _pause_before(words: list, i: int, energy: tuple[object, float] | None) -> float:
    """Lama jeda (dtk) sebelum kata ke-i: jeda stempel waktu atau hening akustik terpanjang.

    Whisper kerap merentangkan kata sehingga jeda yang terdengar tidak tampak di
    stempel waktu (mis. 'bahwa' 64,29-65,77 dtk padahal hening 65,2-65,6 dtk).
    Karena itu hening dicari pada energi audio antara pertengahan kata ke-(i-1)
    dan pertengahan kata ke-i.
    """
    prev, word = words[i - 1], words[i]
    gap = float(word.start) - float(prev.end)
    if energy is None:
        return gap
    db, threshold = energy
    lo = int((float(prev.start) + float(prev.end)) / 2 / _ONSET_FRAME)
    hi = min(int((float(word.start) + float(word.end)) / 2 / _ONSET_FRAME), len(db))
    longest = run = 0
    for value in db[lo:hi]:
        run = run + 1 if value < threshold else 0
        longest = max(longest, run)
    return max(gap, longest * _ONSET_FRAME)


def _split_long(words: list, energy: tuple[object, float] | None = None) -> list[list]:
    """Pecah segmen > batas panjang, hanya di jeda yang benar-benar terdengar.

    Titik potong harus berupa jeda >= _SPLIT_MIN_PAUSE dan menyisakan minimal
    _SPLIT_MIN_WORDS kata di kedua sisi; jeda terlebar di bagian tengah (20-80 %)
    diutamakan. Bila tidak ada jeda yang layak, segmen dibiarkan utuh: memotong
    di tengah kalimat menghasilkan potongan seperti 'Saya tahu bahwa' yang
    sisanya lalu terpasang ke kalimat sumber berikutnya.
    """
    if len(words) < 2 * _SPLIT_MIN_WORDS or float(words[-1].end) - float(words[0].start) <= _INTERP_MAX_SEGMENT:
        return [words]
    start = float(words[0].start)
    duration = float(words[-1].end) - start
    scored = []
    for i in range(_SPLIT_MIN_WORDS, len(words) - _SPLIT_MIN_WORDS + 1):
        pause = _pause_before(words, i, energy)
        if pause >= _SPLIT_MIN_PAUSE:
            middle = 0.2 * duration <= float(words[i].start) - start <= 0.8 * duration
            scored.append((middle, pause, i))
    if not scored:
        return [words]
    cut = max(scored)[2]
    return _split_long(words[:cut], energy) + _split_long(words[cut:], energy)


def _group_interpreter_words(all_words: list) -> list[list]:
    """Kelompokkan kata BSa: batas di tanda baca akhir kalimat atau jeda >= _INTERP_PAUSE_SPLIT.

    Jeda berpikir tidak dijadikan batas: bila sebelum jeda baru ada potongan
    pendek yang belum selesai (<= _HESITATION_MAX_WORDS kata, tanpa tanda baca),
    misalnya 'Saya tahu bahwa ... Indonesia mencoba ...', potongan itu tetap
    disatukan dengan lanjutannya sehingga awal terjemahan tetap di kata pertama.
    """
    groups: list[list] = []
    current: list = []
    for word in all_words:
        if current:
            gap = float(word.start) - float(current[-1].end)
            if gap >= _INTERP_PAUSE_SPLIT:
                last = current[-1].word.rstrip()
                hesitation = (
                    len(current) <= _HESITATION_MAX_WORDS
                    and gap < _HESITATION_MAX_PAUSE
                    and not (last and last[-1] in ",;:")
                )
                if not hesitation:
                    groups.append(current)
                    current = []
        current.append(word)
        stripped = word.word.rstrip()
        if stripped and stripped[-1] in _SENTENCE_END_CHARS:
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return groups


def _frame_energy_db(file_path: str) -> tuple[object, float] | None:
    """Energi (dB) per bingkai 20 ms dan ambang suara; None bila audio gagal dibaca."""
    try:
        import numpy as np
        from faster_whisper import decode_audio

        audio = decode_audio(file_path, sampling_rate=16000)
    except Exception:  # noqa: BLE001 - koreksi onset bersifat opsional
        return None
    frame, hop = int(_ONSET_WINDOW * 16000), int(_ONSET_FRAME * 16000)
    if len(audio) < frame:
        return None
    count = 1 + (len(audio) - frame) // hop
    frames = np.lib.stride_tricks.sliding_window_view(audio, frame)[::hop][:count]
    db = 20 * np.log10(np.sqrt(np.mean(frames.astype("float64") ** 2, axis=1)) + 1e-9)
    return db, float(np.percentile(db, 95) - _ONSET_BELOW_P95_DB)


def _corrected_onset(words: list, energy: tuple[object, float] | None) -> float:
    """Waktu mulai segmen dikoreksi dengan energi audio.

    Whisper sering merentangkan kata pertama setelah hening ke belakang (mis.
    kata 'disini' tercatat 16,28-18,94 dtk padahal suaranya baru muncul 17,8 dtk).
    Awal segmen digeser ke 50 ms pertama di atas ambang, hanya di dalam rentang
    kata pertama, sehingga segmen yang onsetnya sudah benar tidak berubah.
    """
    first = words[0]
    if energy is None:
        return float(first.start)
    db, threshold = energy
    lo = int(float(first.start) / _ONSET_FRAME)
    hi = min(int(float(first.end) / _ONSET_FRAME), len(db)) - (_ONSET_RUN - 1)
    for i in range(lo, hi):
        if (db[i:i + _ONSET_RUN] >= threshold).all():
            return round(i * _ONSET_FRAME, 3)
    return float(first.start)


def _normalized(text: str) -> str:
    import re

    return re.sub(r"[^\w ]", "", text.lower()).strip()


def _is_repetition_loop(text: str) -> bool:
    """Satu segmen yang mengulang frasa 4 kata >= 3 kali = lingkaran halusinasi Whisper."""
    words = _normalized(text).split()
    if len(words) < 12:
        return False
    counts: dict[tuple, int] = {}
    for i in range(len(words) - 3):
        key = tuple(words[i:i + 4])
        counts[key] = counts.get(key, 0) + 1
    return max(counts.values()) >= 3


def _words_to_interpreter_segments(all_words: list, file_path: str) -> list[Segment]:
    """Segmentasi BSa: tanda baca ATAU jeda, batas panjang, buang ulangan, koreksi onset."""
    energy = _frame_energy_db(file_path)
    segments: list[Segment] = []
    recent: list[str] = []
    for group in _group_interpreter_words(all_words):
        for chunk in _split_long(group, energy):
            text = "".join(w.word for w in chunk).strip()
            if not text:
                continue
            key = _normalized(text)
            if _is_repetition_loop(text) or (len(key) > 15 and key in recent):
                continue
            recent = (recent + [key])[-_REPEAT_MEMORY:]
            segments.append(
                Segment(
                    index=len(segments) + 1,
                    start=_corrected_onset(chunk, energy),
                    end=float(chunk[-1].end),
                    text=text,
                    source=SOURCE_INTERPRETER,
                )
            )
    return segments


def transcribe_media(
    file_path: str,
    model_name: str = "small",
    language: str | None = None,
    source: str = SOURCE_NATIVE,
    ignore_before: float | None = None,
) -> list[Segment]:
    """Transkripsi satu file audio/video menjadi daftar Segment per kalimat.

    Menggunakan word_timestamps dari faster-whisper lalu memecah hasilnya
    di batas tanda baca kalimat. Dengan cara ini granularitas segmen native
    dan penerjemah setara (per kalimat), sehingga DTW bisa mencocokkan
    kalimat-ke-kalimat dan nilai EVS menjadi akurat.

    ignore_before (detik, pada timeline file ini): kata penerjemah yang selesai
    sebelum titik ini dibuang SEBELUM segmen disusun. Dipakai untuk obrolan atau
    sisa teks sebelumnya yang tersambung tanpa jeda dengan awal terjemahan;
    bila dibuang per segmen, waktu mulai segmen gabungan tetap terlalu awal.
    """
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(t("err.file_not_found", path=file_path))

    try:
        import faster_whisper  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(t("err.no_whisper")) from exc

    global _force_cpu
    model = _load_model(model_name)
    try:
        return _transcribe_with(model, path, language, source, ignore_before)
    except RuntimeError as exc:
        # Pengaman terakhir: GPU terdeteksi tetapi gagal saat inferensi.
        if _force_cpu or not _is_cuda_error(exc):
            raise
        _force_cpu = True
        model = _load_model(model_name)
        return _transcribe_with(model, path, language, source, ignore_before)


def _transcribe_with(
    model: object,
    path: Path,
    language: str | None,
    source: str,
    ignore_before: float | None = None,
) -> list[Segment]:
    interpreter = source == SOURCE_INTERPRETER
    options: dict = {}
    if interpreter:
        # Tuturan penerjemah penuh jeda dan ragu-ragu; dengan konteks kalimat
        # sebelumnya Whisper mudah terjebak mengulang satu kalimat ("terima kasih
        # kepada semua orang ..." x10). Konteks kalimat sebelumnya diputus; suhu
        # tetap 0 agar transkripsi deterministik (file sama -> hasil sama). Sisa
        # pengulangan dibuang saat penyusunan segmen.
        options = {"condition_on_previous_text": False}
    segments_iter, _info = model.transcribe(
        str(path),
        language=language,
        word_timestamps=True,
        beam_size=5,
        # Buang bagian senyap sebelum inferensi. Tanpa ini, Whisper kerap
        # mengarang teks pada keheningan panjang (mis. "Terima kasih telah
        # menonton"), yang menggeser penanda waktu awal ujaran dan merusak EVS.
        vad_filter=True,
        **({"temperature": 0.0} | options),
    )

    # Kumpulkan semua kata dari seluruh segmen Whisper.
    all_words: list = []
    for item in segments_iter:
        if item.words:
            all_words.extend(item.words)

    # Bila tidak ada word_timestamps (model sangat kecil), fallback ke segmen Whisper.
    if not all_words:
        segments_iter2, _info2 = model.transcribe(
            str(path),
            language=language,
            word_timestamps=False,
            temperature=0.0,
            beam_size=5,
            vad_filter=True,
        )
        return [
            Segment(
                index=i,
                start=float(item.start),
                end=float(item.end),
                text=str(item.text).strip(),
                source=source,
            )
            for i, item in enumerate(segments_iter2, start=1)
        ]

    if interpreter:
        if ignore_before is not None:
            all_words = [w for w in all_words if float(w.end) >= ignore_before]
            if not all_words:
                return []
        return _words_to_interpreter_segments(all_words, str(path)) or _words_to_sentence_segments(
            all_words, source
        )
    return _words_to_sentence_segments(all_words, source)
