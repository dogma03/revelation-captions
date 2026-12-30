"""Local live captions for exactly one PipeWire playback stream.

The system interpreter only lists streams and starts the isolated interpreter.
Audio is raw PCM in pipes and bounded memory. No text is sent over the IPC API.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import select
import shutil
import signal
import subprocess
import sys
import threading
import time

ROOT = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share") / "revelation-captions"
RUNTIME = ROOT / "v1"
RATE = 16000
LANGUAGES = "auto en ru de es fr it pt uk pl tr ja ko zh ar hi nl cs sv fi".split()
TARGETS = ("ru", "en", "original")
TOKEN = re.compile(r"[1-9]\d{0,19}-[a-f0-9]{16}")


class Failure(Exception):
    """A short, localizable error code, without device metadata or speech."""


def emit(**data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


def installed(root=RUNTIME):
    return os.access(root / "venv/bin/python", os.X_OK) and all((root / name).is_file() for name in
               ("speech/config.json", "speech/model.bin", "speech/vocabulary.txt",
                "speech/tokenizer.json", "translation/metadata.json", "translation/sentencepiece.model",
                "translation/model/model.bin"))


def graph():
    try:
        job = subprocess.run(["pw-dump", "--no-colors"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3, check=True)
        items = json.loads(job.stdout.decode("utf-8", errors="replace"))
        if isinstance(items, list):
            return items
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    raise Failure("pipewire")


def streams(items):
    """Ignore sources, devices and recording clients, including our own node."""
    found = []
    for item in items:
        info = item.get("info") or {}
        props = info.get("props") or {}
        if (item.get("type") != "PipeWire:Interface:Node" or
                props.get("media.class") != "Stream/Output/Audio" or info.get("state") == "error"):
            continue
        serial = str(props.get("object.serial", ""))
        if not re.fullmatch(r"[1-9]\d{0,19}", serial) or not isinstance(item.get("id"), int):
            continue
        identity = [item["id"], serial, props.get("client.id"), props.get("application.process.id"),
                    props.get("application.process.binary"), props.get("node.name")]
        key = serial + "-" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:16]
        app = (props.get("application.name") or props.get("application.process.binary")
               or props.get("node.description") or props.get("node.name") or "Audio")
        name = " ".join(str(app).split())[:72]
        found.append(dict(key=key, name=name, node=item["id"], playing=info.get("state") == "running"))
    return sorted(found, key=lambda s: (not s["playing"], s["name"].casefold(), s["node"]))


def probe():
    result = dict(ready=installed(), uv=bool(shutil.which("uv")), streams=[])
    try:
        if not shutil.which("pw-record"):
            raise Failure("pipewire")
        result["streams"] = streams(graph())
    except Failure as error:
        result["error"] = str(error)
    return result


def source(items, key):
    picked = next((s for s in streams(items) if s["key"] == key), None)
    if not picked:
        raise Failure("gone")
    return picked


def linked(items, key, name):
    """Only admit PCM once PipeWire reports links from the selected node."""
    picked = source(items, key)
    destinations = set()
    for item in items:
        props = (item.get("info") or {}).get("props") or {}
        if (item.get("type") == "PipeWire:Interface:Node" and props.get("node.name") == name
                and props.get("media.class") == "Stream/Input/Audio"):
            destinations.add(str(item["id"]))
    if not destinations:
        return False
    inputs = set()
    for item in items:
        if item.get("type") != "PipeWire:Interface:Link":
            continue
        info = item.get("info") or {}
        props = info.get("props") or {}
        if str(info.get("input-node-id", props.get("link.input.node"))) in destinations:
            inputs.add(str(info.get("output-node-id", props.get("link.output.node"))))
    if inputs and inputs != {str(picked["node"])}:
        raise Failure("route")
    return bool(inputs)


@contextmanager
def capture(key):
    source(graph(), key)
    name = f"revelation.captions.{os.getpid()}"
    props = {"node.name": name, "media.name": "Revelation Captions", "stream.monitor": True,
             "node.dont-fallback": True, "node.dont-move": True, "node.dont-reconnect": True}
    args = ["pw-record", "--target", key.split("-")[0], "--properties", json.dumps(props),
            "--raw", "--rate", str(RATE), "--format", "s16", "--channels", "1", "-"]
    try:
        job = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        raise Failure("pipewire") from None
    try:
        for delay in (0.08, 0.16, 0.32, 0.45, 0.6, 0.8):
            time.sleep(delay)
            if job.poll() is not None:
                raise Failure("gone")
            if linked(graph(), key, name):
                yield job.stdout, name
                return
        raise Failure("route")
    finally:
        job.stdout.close()
        if job.poll() is None:
            job.terminate()
            try:
                job.wait(timeout=1)
            except subprocess.TimeoutExpired:
                job.kill()
                job.wait()


def offline():
    # Keep both engines local and leave CPU time for the foreground game.
    os.environ.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false",
                      OMP_NUM_THREADS="2", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1",
                      CUDA_VISIBLE_DEVICES="")
    try:
        os.nice(5)
    except OSError:
        pass


class Russian:
    """Read the CTranslate2 and SentencePiece data in Argos's en→ru package."""
    def __init__(self, path):
        import ctranslate2
        import sentencepiece
        info = json.loads((path / "metadata.json").read_text(encoding="utf-8"))
        if (info.get("from_code"), info.get("to_code")) != ("en", "ru"):
            raise Failure("models")
        self.prefix = info.get("target_prefix") or ""
        self.tokens = sentencepiece.SentencePieceProcessor(model_file=str(path / "sentencepiece.model"))
        self.model = ctranslate2.Translator(str(path / "model"), device="cpu", compute_type="int8",
                                           inter_threads=1, intra_threads=2)

    def translate(self, text):
        pieces = self.tokens.encode(text, out_type=str)
        if not pieces:
            return ""
        prefix = [[self.prefix]] if self.prefix else None
        result = self.model.translate_batch([pieces], target_prefix=prefix, beam_size=2,
                                            max_decoding_length=192)[0].hypotheses[0]
        if self.prefix and result and result[0] == self.prefix:
            result = result[1:]
        return self.tokens.decode(result).strip()


class Recognizer:
    def __init__(self, root, language, target):
        from faster_whisper import WhisperModel
        from faster_whisper.vad import get_vad_model
        self.speech = WhisperModel(str(root / "speech"), device="cpu", compute_type="int8",
                                   cpu_threads=3, num_workers=1, local_files_only=True)
        self.language = None if language == "auto" else language
        self.hint = None
        self.hint_until = 0
        self.target = target
        self.russian = Russian(root / "translation") if target == "ru" and language != "ru" else None
        self.vad = get_vad_model()

    def recognize(self, samples):
        language = self.language
        if language is None and self.target == "ru":
            # An advert or the next video can change language on the same
            # stream. Only reuse a confident result for an ambiguous fragment.
            language, confidence, _ = self.speech.detect_language(audio=samples)
            now = time.monotonic()
            if confidence >= .8 and len(samples) >= RATE:
                self.hint = language
                self.hint_until = now + 7
            elif confidence < .5 and self.hint and now < self.hint_until:
                language = self.hint
        task = "transcribe" if self.target == "original" or language in ("en", self.target) else "translate"
        segments, _ = self.speech.transcribe(
            samples, language=language, task=task, beam_size=1, best_of=1, temperature=0.0,
            condition_on_previous_text=False, without_timestamps=True, vad_filter=False,
            max_new_tokens=96, suppress_blank=True)
        text = " ".join(segment.text.strip() for segment in segments
                        if segment.avg_logprob > -1.2 and segment.no_speech_prob < .75
                        and segment.compression_ratio < 2.5)
        if text and self.russian and language != "ru":
            text = self.russian.translate(text)
        return " ".join(text.split())[:350]


class SpeechBuffer:
    """Cut at pauses. Bound the delay of uninterrupted narration."""
    block = 512 * 10  # 320 ms at 16 kHz
    limit = block * 12

    def __init__(self):
        from faster_whisper.vad import VadOptions
        self.options = VadOptions(threshold=.42, min_speech_duration_ms=140,
                                  min_silence_duration_ms=180, speech_pad_ms=80)
        self.tail = bytearray()
        self.pending = bytearray()

    def feed(self, pcm, flush=False):
        self.tail.extend(pcm)
        while len(self.tail) >= self.block*2:
            self.pending.extend(self.tail[:self.block*2])
            del self.tail[:self.block*2]
            if len(self.pending) >= self.block*4:
                chunk = self.cut(False)
                if chunk is not None:
                    yield chunk
        if flush and (self.pending or self.tail):
            # Paused streams may stop delivering audio without a silent tail.
            self.pending.extend(self.tail[:len(self.tail)//2*2])
            self.tail.clear()
            self.pending.extend(bytes(self.block*2))
            chunk = self.cut(True)
            self.pending.clear()
            if chunk is not None:
                yield chunk

    def cut(self, flush):
        import numpy as np
        from faster_whisper.vad import get_speech_timestamps
        samples = np.frombuffer(self.pending, dtype="<i2").astype(np.float32) / 32768.0
        n = len(samples)
        if np.max(np.abs(samples)) < .0005:
            self.pending.clear()
            return None
        spans = get_speech_timestamps(samples, self.options)
        if not spans:
            # Retain a short pre-roll when speech starts close to a block edge.
            del self.pending[:-4*self.block]
            return None
        if flush or n-spans[-1]["end"] >= RATE//5:
            cut = n
        elif n >= 6*self.block and len(spans) > 1 and spans[-2]["end"] >= 3*self.block:
            cut = (spans[-2]["end"]+spans[-1]["start"])//2
        elif n >= self.limit:
            # Find the quietest 10 ms interval in the last half-second.
            bins = np.mean(np.abs(samples[-8000:]).reshape(-1, 160), axis=1)
            cut = n-8000+int(np.argmin(bins))*160+80
        else:
            return None
        start = max(0, spans[0]["start"]-RATE//12)
        del self.pending[:cut*2]
        return samples[start:cut] if cut > start else None


class Decoder:
    """One inference at a time and at most one waiting phrase."""
    def __init__(self, engine):
        self.engine = engine
        self.inbox = queue.Queue(maxsize=1)
        self.results = queue.SimpleQueue()
        self.thread = threading.Thread(target=self.decode, daemon=True)
        self.thread.start()

    def decode(self):
        while True:
            work = self.inbox.get()
            if work is None:
                return
            when, samples = work
            try:
                self.results.put((when, self.engine.recognize(samples)))
            except Exception:
                self.results.put((when, None))
                return

    def submit(self, work):
        try:
            self.inbox.get_nowait()
        except queue.Empty:
            pass
        self.inbox.put_nowait(work)

    def show(self):
        while not self.results.empty():
            when, text = self.results.get()
            if text is None:
                raise Failure("decode")
            if text and time.monotonic()-when < 7:
                emit(caption=text)

    def close(self):
        self.submit(None)
        self.thread.join(timeout=1)


def listen(key, language, target):
    if not installed():
        raise Failure("missing")
    source(graph(), key)
    offline()
    emit(state="loading")
    engine = Recognizer(RUNTIME, language, target)
    if select.select([sys.stdin], [], [], 0)[0]:
        return  # Control may have stopped the session while the models loaded.
    speech = SpeechBuffer()
    decoder = Decoder(engine)
    try:
        with capture(key) as (audio, name):
            emit(state="listening")
            last_audio = None
            check = time.monotonic()+8
            while True:
                ready, _, _ = select.select([sys.stdin, audio], [], [], .16)
                if sys.stdin in ready:  # Explicit stop or Quickshell closed the pipe.
                    return
                now = time.monotonic()
                if now >= check:
                    if not linked(graph(), key, name):
                        raise Failure("gone")
                    check = now+8
                decoder.show()
                flush = False
                pcm = b""
                if audio in ready:
                    pcm = os.read(audio.fileno(), 32768)
                    if not pcm:
                        raise Failure("gone")
                    last_audio = now
                elif last_audio and now-last_audio >= .48:
                    flush = True
                    last_audio = None
                else:
                    continue
                for samples in speech.feed(pcm, flush):
                    decoder.submit((now, samples))
    finally:
        decoder.close()


def verify(root):
    """Exercise the installed libraries and both models before publishing."""
    offline()
    import numpy as np
    model = Recognizer(root, "en", "ru")
    model.vad(np.zeros(512, dtype=np.float32))
    model.recognize(np.zeros(RATE, dtype=np.float32))
    if not model.russian.translate("Good morning."):
        raise Failure("models")


def main(args):
    if args == ["probe"]:
        emit(**probe())
        return
    if len(args) == 2 and args[0] == "verify":
        verify(Path(args[1]))
        return
    if (len(args) != 4 or args[0] not in ("start", "listen") or not TOKEN.fullmatch(args[1])
            or args[2] not in LANGUAGES or args[3] not in TARGETS):
        raise Failure("invalid")
    if args[0] == "start":
        if not installed():
            raise Failure("missing")
        interpreter = str(RUNTIME / "venv/bin/python")
        os.execv(interpreter, [interpreter, "-IB", str(Path(__file__).resolve()), "listen", *args[1:]])
    listen(*args[1:])


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        main(sys.argv[1:])
    except Failure as error:
        emit(error=str(error))
        sys.exit(1)
    except Exception:
        # Don't write a traceback containing the recognized words to session logs.
        emit(error="models")
        sys.exit(1)
