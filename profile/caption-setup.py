"""Opt-in offline caption runtime. No system pip or shell command strings."""
import fcntl
import hashlib
from http.client import HTTPException
import os
from pathlib import Path, PurePosixPath
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

# Quickshell uses python -I. Only import the helper next to this installer.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from captions import Failure, ROOT, RUNTIME, emit, installed

SPEECH = ("https://huggingface.co/Systran/faster-whisper-base/resolve/"
          "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66/")
MODEL_HASH = "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9"
# Model published in argosopentech/argospm-index, language pair en_ru 1.9.
TRANSLATION = "https://argos-net.com/v1/translate-en_ru-1_9.argosmodel"
MIB = 1024 * 1024


def command(args, failure, timeout):
    job = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        if job.wait(timeout=timeout):
            raise Failure(failure)
    except subprocess.TimeoutExpired:
        raise Failure(failure) from None
    finally:
        if job.poll() is None:
            try:
                os.killpg(job.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            job.wait()


def download(url, dest, limit, phase, digest=None):
    total = 0
    checksum = hashlib.sha256()
    try:
        with urllib.request.urlopen(url, timeout=60) as response, dest.open("xb") as out:
            if not response.geturl().startswith("https://"):
                raise Failure(phase)
            while block := response.read(256 * 1024):
                total += len(block)
                if total > limit:
                    raise Failure(phase)
                if total % (4*MIB) < len(block):
                    emit(state=phase, mb=total//MIB)
                out.write(block)
                checksum.update(block)
    except (OSError, HTTPException):
        raise Failure(phase) from None
    if not total or (digest and checksum.hexdigest() != digest):
        raise Failure(phase)


def unpack(archive, dest):
    # Only the model data is needed. Never unpack executables, arbitrary paths,
    # symlinks, or the additional NLP libraries bundled with some Argos models.
    total = 0
    with zipfile.ZipFile(archive) as package:
        for item in package.infolist():
            if item.is_dir():
                continue
            path = PurePosixPath(item.filename)
            if path.is_absolute() or ".." in path.parts or stat.S_ISLNK(item.external_attr >> 16):
                raise Failure("translation")
            if len(path.parts) < 2:
                continue
            relative = PurePosixPath(*path.parts[1:])
            if str(relative) not in ("metadata.json", "sentencepiece.model") and not (
                    len(relative.parts) == 2 and relative.parts[0] == "model"
                    and relative.suffix in (".txt", ".json", ".bin")):
                continue
            total += item.file_size
            if total > 512*MIB:
                raise Failure("translation")
            target = dest / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                raise Failure("translation")
            with package.open(item) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst, 256*1024)
    for name in ("model/model.bin", "metadata.json", "sentencepiece.model"):
        if not (dest / name).is_file():
            raise Failure("translation")


def prepare(stage):
    stage.mkdir()
    venv = stage / "venv"
    python = str(venv / "bin/python")
    emit(state="python")
    command(["uv", "venv", "--no-config", "--relocatable", "--no-project", "--python", "3.11",
             str(venv)], "python", 360)
    emit(state="libraries")
    command(["uv", "pip", "install", "--no-config", "--only-binary", ":all:", "--python", python,
             "faster-whisper==1.2.1", "sentencepiece==0.2.1"], "libraries", 900)
    emit(state="speech")
    (stage / "speech").mkdir()
    for filename in ("config.json", "tokenizer.json", "vocabulary.txt", "model.bin"):
        binary = filename == "model.bin"
        download(SPEECH+filename, stage / "speech" / filename, (180 if binary else 8)*MIB,
                 "speech", MODEL_HASH if binary else None)
    emit(state="translation")
    archive = stage / "translation.zip"
    download(TRANSLATION, archive, 320*MIB, "translation")
    try:
        unpack(archive, stage / "translation")
    except (zipfile.BadZipFile, ValueError, RuntimeError):
        raise Failure("translation") from None
    archive.unlink()
    emit(state="verify")
    helper = Path(__file__).resolve().with_name("captions.py")
    command([python, "-IB", str(helper), "verify", str(stage)], "verify", 180)
    if not installed(stage):
        raise Failure("verify")


def install():
    if not shutil.which("uv"):
        raise Failure("uv")
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (ROOT / "setup.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure("busy") from None
        with tempfile.TemporaryDirectory(dir=ROOT, prefix=".setup-") as temp:
            stage = Path(temp) / "runtime"
            prepare(stage)
            old = Path(temp) / "previous"
            if RUNTIME.is_symlink() or (RUNTIME.exists() and not RUNTIME.is_dir()):
                raise Failure("storage")
            try:
                if RUNTIME.exists():
                    RUNTIME.rename(old)
                stage.rename(RUNTIME)
            except BaseException:
                if old.exists() and not RUNTIME.exists():
                    old.rename(RUNTIME)
                raise
    emit(state="installed")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        install()
    except Failure as error:
        emit(error=str(error))
        sys.exit(1)
    except OSError:
        emit(error="storage")
        sys.exit(1)
