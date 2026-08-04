# Custom Wake Word Guide

MARK-L uses [openWakeWord](https://github.com/dscripka/openWakeWord) for fully
offline wake-word detection. It ships with these built-in models:

`alexa`, `hey_jarvis`, `hey_mycroft`, `hey_rhasspy`, `timer`, `weather`

Anything else — a phrase like **"mark"**, **"computer"**, **"hey buddy"** — needs
a *custom model*: a single `.onnx` file you train yourself. This guide covers
training that file and wiring it into MARK-L.

> Short answer: after training, drop `<word>.onnx` in `models/wake_word/`
> (spaces in the word become underscores) and set `wake_word: <word>` in
> `config/config.yaml`. The app picks it up with no code changes.

---

## 1. How MARK-L resolves a wake word

The resolver (`core/voice/wake_word.py`) does, for each configured word:

1. Uses a custom model `models/wake_word/<word>.onnx` (or `models/wakeword/`) if it exists — **highest priority**.
2. Otherwise matches a built-in name from the list above.
3. Otherwise falls back to `hey_jarvis` and logs a warning.

Multiple words are supported. In `config/config.yaml` you can write any of:

```yaml
wake_word: mark                 # single phrase
wake_word: mark, computer       # comma-separated — ANY one wakes the assistant
wake_word: [mark, computer]     # or a YAML list — same behaviour
```

---

## 2. Training the custom `.onnx` model

openWakeWord provides an official training pipeline that synthesises
**100% TTS-generated training clips** for your phrase — no manual recording
required. Choose one of the two routes below.

### Route A — Google Colab (recommended, no code experience)

1. Open the official notebook:
   [Training your own openWakeWord models](https://colab.research.google.com/drive/1q1oe2zOyZp7UsB3jJiQ1IFn8z5YfjwEb?usp=sharing)
2. Run the cells in order. A simple UI lets you type the wake word/phrase you
   want (e.g. `mark`).
3. When training finishes, the notebook produces a `.onnx` file (and a `.tflite`).
   Download the **`.onnx`** one.
4. Runtime is < 1 hour. Quality is adequate for most home use.

### Route B — Local / fully-automated pipeline

This mirrors the notebook locally, giving you control over dataset size, TTS
voice and augmentation.

1. Install openwakeword with training extras (Python ≥ 3.9):
   ```bash
   pip install -r requirements-voice.txt
   git clone https://github.com/dscripka/openWakeWord
   cd openWakeWord
   pip install -e .
   pip install piper-tts datasets librosa audiomentations
   ```
2. Download the pre-computed negative features (~2,000 hrs of non-wake audio):
   ```bash
   wget https://huggingface.co/datasets/davidscripka/openwakeword_features/resolve/main/openwakeword_features_ACAV100M_2000_hrs_16bit.npy
   ```
3. Create a training config (based on `examples/custom_model.yml`) and set:
   - `target_phrase: ["mark"]` — your wake word(s)
   - `model_name: "mark"` — becomes the `.onnx` filename
   - `n_samples: 1000`+ (more clips = better accuracy), `n_samples_val: 500`
   - `feature_data_files` → the downloaded `.npy`
4. Generate synthetic clips, augment, and train:
   ```bash
   python openwakeword/train.py --training_config my_model.yml --generate_clips
   python openwakeword/train.py --training_config my_model.yml --augment_clips
   python openwakeword/train.py --training_config my_model.yml --train_model
   ```
5. The output directory contains `<model_name>.onnx`.

> The full details for Route B live in
> `notebooks/automatic_model_training.ipynb` and `docs/synthetic_data_generation.md`
> in the openWakeWord repo.

---

## 3. Where to put the file

Copy the trained `.onnx` into MARK-L's model directory with the name exactly
matching the wake word (spaces become underscores, lowercase):

```
models/wake_word/
└── mark.onnx          # wake_word: mark
```

For a phrase like `hey buddy` the file must be `models/wake_word/hey_buddy.onnx`.

---

## 4. Activate it in config

Edit `config/config.yaml`:

```yaml
wake_word_enabled: true
wake_word: mark        # or "mark, computer" for multiple
wake_sensitivity: 0.66 # higher = more sensitive
```

That's it. On next startup the health check confirms the model loaded, and the
status line reads e.g. `Wake word active — say 'mark'`.

---

## 5. Troubleshooting

- **Startup still says `hey_jarvis` / "falling back"** — the file is either in
  the wrong place or the name doesn't match. Expected path for word `mark`:
  `models/wake_word/mark.onnx`.
- **Multiple words but only some work** — each word needs its own `.onnx`
  unless it's a built-in name. The startup check lists exactly which words
  failed to resolve.
- **Wrong file format** — MARK-L expects the `.onnx` variant. If training only
  gave you `.tflite`, convert or retrain with ONNX export (the Colab notebook
  exports both).
- **False triggers / too quiet** — adjust `wake_sensitivity` (0.1 = barely
  triggers, 1.0 = very sensitive). The default 0.5–0.7 is a good start.
