# Changelog

## [1.1.0] — 2026-12-17

### Added
- New option *Pair by timing and meaning* (off by default). Pairs are found by
  a monotonic dynamic-programming alignment that combines the existing causal
  timing cost with cross-language sentence similarity
  (`paraphrase-multilingual-MiniLM-L12-v2`). Source sentences may stay
  unpaired (omission) and target segments may stay unpaired (addition), and a
  pair may hold 1–3 source sentences and 1–4 target segments. This prevents
  the shift that timing-only DTW produces when an interpreter omits a sentence
  or lags far behind. On a manual check of 12 student recordings (67 pairs),
  the correlation between per-recording EVS and the manual measure rose from
  0.21 (timing only) to 0.66, with settings chosen beforehand on professional
  recordings. The option needs the optional package `sentence-transformers`
  (`pip install -r requirements-semantic.txt`, not in the portable build);
  the model (about 470 MB) is downloaded once to the `models` folder. If it
  cannot be loaded, EVSAE falls back to timing-only pairing and says so.
  The chosen method is stored in saved sessions (`"pairing"`).

### Changed
- Target-language (interpreter) transcripts are now split at pauses of 1 s or
  more as well as at sentence punctuation. This prevents several sentences, or
  small talk plus the first rendition, from being merged into one long segment
  with a far-too-early onset, which caused mismatched pairs and extreme EVS
  values. A short unfinished phrase followed by a thinking pause (at most three
  words without punctuation, pause under 3 s, e.g. "Saya tahu bahwa ...") stays
  attached to what follows. Segments longer than 12 s are split only at an
  audible pause (at least 0.3 s, from the word timestamps or the audio energy),
  leaving at least five words on each side; otherwise they are kept whole.
- Interpreter segment onsets are corrected to the first voiced frame, because
  Whisper often stretches the first word after a silence backwards.
- Interpreter transcription no longer conditions on the previous text, and
  repeated segments are dropped, preventing Whisper repetition loops.
  Decoding remains deterministic (temperature 0).
- New option *Ignore talk outside the source* (off by default, simultaneous
  mode only): interpreter speech before the source starts or after the task
  ends is left out of pairing, and the status bar reports how many utterances
  were left out. It requires correct start offsets; on unsynchronised
  recordings it would remove real renditions.

### Fixed
- Open Session no longer leaves the Waveform Editor silent when EVSAE is
  started from another folder. Sessions now store absolute paths, older
  sessions with relative paths are resolved against the session folder and its
  parents, and a warning lists any recording that still cannot be found.

## [1.0.0] — 2026-11-17

First public release, accompanying the SoftwareX article.

- Transcription of source and interpreter recordings with faster-whisper
  (deterministic decoding, VAD filtering, word timestamps) and sentence-level
  re-segmentation.
- Causal DTW alignment with anticipation tolerance; many-to-one chunks.
- EVS and gap measures, simultaneous / consecutive modes, lag categories.
- 1:1 confidence score and *Review* flags for confidence-based triage.
- Pair correction tools (pair, add to pair, detach, delete, re-align).
- Two-tier waveform editor with boundary dragging, zoom, pan and playback.
- Multiple interpreters (up to four), start offsets, mixed-recording split.
- JSON sessions and three-file CSV export with English column names.
- English / Bahasa Indonesia interface.
- Windows portable build; source distribution for macOS and Linux with a
  double-click macOS launcher.
- Automatic CPU fallback when an NVIDIA GPU is present but the CUDA libraries
  cannot be loaded.
