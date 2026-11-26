"""Prepare the pinned Whisper base snapshot for offline Russian dictation."""
import argparse
import hashlib
import os
from pathlib import Path

MODEL_REPO = "Systran/faster-whisper-base"
MODEL_REVISION = "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"
CHECKSUMS = {
    "model.bin": "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9",
    "config.json": "56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a",
    "tokenizer.json": "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab",
    "vocabulary.txt": "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913",
}


def prepare_model(destination=None):
    from huggingface_hub import snapshot_download

    if destination is not None:
        destination = Path(destination).expanduser().resolve()
    if destination is None or not all((destination / f).is_file() for f in CHECKSUMS):
        destination = Path(snapshot_download(
            MODEL_REPO, revision=MODEL_REVISION, allow_patterns=list(CHECKSUMS),
            local_dir=destination, local_files_only=os.environ.get("HF_HUB_OFFLINE") == "1",
        ))
    for filename, expected in CHECKSUMS.items():
        with (destination / filename).open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != expected:
                raise ValueError(f"Контрольная сумма {filename} не совпала.")
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, help="Custom model directory. Default: Hugging Face cache.")
    args = parser.parse_args()
    print("Offline speech model:", prepare_model(args.destination))
    if args.destination:
        print("Set MECHANIC_SPEECH_MODEL to this directory when starting the app.")
