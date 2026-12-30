"""Per-stream speech, translation, model setup and the streaming pipeline."""
import importlib.util
import io
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import venv
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def load(filename):
    spec = importlib.util.spec_from_file_location(Path(filename).stem, ROOT / "profile" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


captions = load("captions.py")
with patch.dict(sys.modules, captions=captions), patch.object(sys, "path", list(sys.path)):
    setup = load("caption-setup.py")


def node(number, category="Stream/Output/Audio", name="Firefox", **properties):
    props = {"media.class": category, "application.name": name, "application.process.id": 90,
             "node.name": name, "object.serial": number+120, "media.name": "Private tab", **properties}
    return {"type": "PipeWire:Interface:Node", "id": number, "info": {"state": "running", "props": props}}


def link(out, into):
    return {"type": "PipeWire:Interface:Link", "info": {"output-node-id": out, "input-node-id": into}}


class Isolation(unittest.TestCase):
    def setUp(self):
        self.graph = [node(1), node(2, name="Game"), node(3, "Audio/Sink", "System"),
                      node(4, "Audio/Source", "Mic"), node(5, "Stream/Input/Audio", "rec"),
                      node(6, "Stream/Output/Video"), node(7, **{"object.serial": "0"})]
        self.key = captions.streams(self.graph)[0]["key"]

    def test_only_playback_without_titles(self):
        visible = captions.streams(self.graph)
        self.assertEqual([s["name"] for s in visible], ["Firefox", "Game"])
        self.assertNotIn("Private tab", json.dumps(visible))
        self.assertTrue(self.key.startswith("121-"))
        self.assertTrue(captions.TOKEN.fullmatch(self.key))
        with patch.object(captions, "graph", side_effect=captions.Failure("pipewire")):
            self.assertEqual(captions.probe()["error"], "pipewire")

    def test_selection_bound_to_identity(self):
        self.assertFalse(captions.linked(self.graph, self.key, "rec"))
        self.assertTrue(captions.linked(self.graph+[link(1, 5), link(2, 3)], self.key, "rec"))
        for origin in (2, 3, 4):
            with self.assertRaisesRegex(captions.Failure, "route"):
                captions.linked(self.graph+[link(1, 5), link(origin, 5)], self.key, "rec")
        for changed in ({"application.process.id": 201}, {"object.serial": 256}, {"node.name": "other"}):
            with self.assertRaisesRegex(captions.Failure, "gone"):
                captions.source([node(1, **changed)], self.key)

    def test_target_and_cleanup_on_bad_link(self):
        job = Mock()
        job.poll.return_value = None
        recorder = node(8, "Stream/Input/Audio", f"revelation.captions.{os.getpid()}")
        with (patch.object(captions, "graph", side_effect=[self.graph, self.graph+[recorder, link(4, 8)]]),
              patch.object(captions.subprocess, "Popen", return_value=job) as popen,
              patch.object(captions.time, "sleep"), self.assertRaisesRegex(captions.Failure, "route")):
            with captions.capture(self.key):
                self.fail("unexpected audio")
        args = popen.call_args.args[0]
        self.assertEqual(args[:3], ["pw-record", "--target", "121"])
        props = json.loads(args[args.index("--properties")+1])
        for key in ("node.dont-reconnect", "node.dont-move", "node.dont-fallback"):
            self.assertIs(props[key], True)
        job.stdout.close.assert_called_once()
        job.terminate.assert_called_once()
        job.wait.assert_called_once()

    def test_no_arbitrary_target_or_option(self):
        for args in (["0", "auto", "ru"], ["--target", "en", "ru"], [self.key, "auto", "other"],
                     [self.key, "english", "en"], ["12\n", "ru", "ru"]):
            with self.assertRaisesRegex(captions.Failure, "invalid"):
                captions.main(["start", *args])


class Recognition(unittest.TestCase):
    def test_routes(self):
        for language, target, detected, expected_task, russian in (
            ("auto", "ru", "ru", "transcribe", False), ("ru", "ru", "ru", "transcribe", False),
            ("en", "ru", "en", "transcribe", True), ("auto", "ru", "ja", "translate", True),
            ("fr", "en", "fr", "translate", False), ("es", "original", "es", "transcribe", False),
            ("auto", "original", None, "transcribe", False)
        ):
            with self.subTest(language=language, target=target, detected=detected):
                model = Mock()
                model.detect_language.return_value = (detected, .98, [])
                model.transcribe.return_value = ([
                    SimpleNamespace(text="  Words\n here ", avg_logprob=-.15, no_speech_prob=.1, compression_ratio=1.2),
                    SimpleNamespace(text="Noise", avg_logprob=-.13, no_speech_prob=.91, compression_ratio=1.1)
                ], {})
                imports = {"faster_whisper": SimpleNamespace(WhisperModel=Mock(return_value=model)),
                           "faster_whisper.vad": SimpleNamespace(get_vad_model=Mock())}
                with patch.dict(sys.modules, imports), patch.object(captions, "Russian") as translator:
                    translator.return_value.translate.return_value = "Текст"
                    worker = captions.Recognizer(Path("/models"), language, target)
                result = worker.recognize(range(captions.RATE))
                self.assertEqual(model.transcribe.call_args.kwargs["task"], expected_task)
                self.assertEqual(model.transcribe.call_args.kwargs["language"], detected)
                self.assertEqual(result, "Текст" if russian else "Words here")
                self.assertEqual(translator.return_value.translate.called, russian)
                self.assertEqual(translator.called, target == "ru" and language != "ru")
                self.assertEqual(model.detect_language.called, language == "auto" and target == "ru")

    def test_language_changes_without_reopening_browser(self):
        model = Mock()
        model.detect_language.side_effect = [("ru", .96, []), ("ja", .93, []), ("fr", .3, []), ("en", .98, [])]
        model.transcribe.return_value = ([], None)
        imports = {"faster_whisper": SimpleNamespace(WhisperModel=Mock(return_value=model)),
                   "faster_whisper.vad": SimpleNamespace(get_vad_model=Mock())}
        with patch.dict(sys.modules, imports), patch.object(captions, "Russian"):
            worker = captions.Recognizer(Path("/models"), "auto", "ru")
        for expected in ("ru", "ja", "ja", "en"):
            worker.recognize(range(captions.RATE))
            self.assertEqual(model.transcribe.call_args.kwargs["language"], expected)
        self.assertIsNone(worker.language)

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "numpy required")
    def test_pcm_boundaries_pause_and_silence(self):
        import numpy as np

        def detect(samples, options):
            self.assertEqual(samples.dtype, np.float32)
            self.assertTrue(0 < np.max(np.abs(samples)) <= 1)
            hits = np.flatnonzero(np.abs(samples) > .01)
            return [{"start": int(hits[0]), "end": int(hits[-1])+1}] if len(hits) else []

        vad = SimpleNamespace(VadOptions=SimpleNamespace, get_speech_timestamps=detect)
        with patch.dict(sys.modules, {"faster_whisper.vad": vad}):
            speech = captions.SpeechBuffer()
            silent = bytes(speech.block*2)
            block = np.full(speech.block, 4096, dtype="<i2").tobytes()
            self.assertFalse(list(speech.feed(silent * 6)))
            pcm = block*3 + silent*2
            chunks = [chunk for i in range(0, len(pcm), 733) for chunk in speech.feed(pcm[i:i+733])]
            self.assertEqual(len(chunks), 1)
            self.assertEqual(np.count_nonzero(chunks[0]), speech.block*3)
            self.assertFalse(list(speech.feed(block)))
            self.assertEqual(len(list(speech.feed(b"", flush=True))), 1)
            self.assertFalse(speech.tail or speech.pending)
            chunks = list(speech.feed(block*38))
            self.assertGreaterEqual(len(chunks), 3)
            self.assertTrue(all(3*captions.RATE <= len(c) <= speech.limit for c in chunks))
            self.assertLess(len(speech.pending), speech.limit*2)

    def test_stale_results_and_slow_cpu(self):
        # Deterministically hold the worker before it reads the queue.
        with patch.object(captions.threading.Thread, "start"), patch.object(captions, "emit") as output:
            decoder = captions.Decoder(None)
            now = time.monotonic()
            for i in range(15):
                decoder.submit((now, i))
            self.assertEqual(decoder.inbox.get_nowait(), (now, 14))
            decoder.results.put((now-9, "Old"))
            decoder.results.put((now, "Recent"))
            decoder.show()
            output.assert_called_once_with(caption="Recent")
            decoder.results.put((now, None))
            with self.assertRaisesRegex(captions.Failure, "decode"):
                decoder.show()


class Models(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_only_model_data_from_package(self):
        archive = self.root / "translation.zip"
        files = ("metadata.json", "sentencepiece.model", "model/config.json", "model/model.bin", "model/shared_vocabulary.txt")
        with zipfile.ZipFile(archive, "w") as z:
            for name in (*files, "stanza/models.bin", "model/script.py", "helper.sh"):
                z.writestr("translate-en_ru-1_9/"+name, name)
        dest = self.root / "translated"
        setup.unpack(archive, dest)
        self.assertEqual(set(files), {str(f.relative_to(dest)) for f in dest.rglob("*") if f.is_file()})
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("../../metadata.json", "danger")
        with self.assertRaisesRegex(captions.Failure, "translation"):
            setup.unpack(archive, dest)
        self.assertFalse((self.root / "metadata.json").exists())

    def test_download_guards(self):
        for n, (url, limit, expected) in enumerate([("http://example.org/model", 30, None),
                                                   ("https://example.org/model", 3, None),
                                                   ("https://example.org/model", 30, "0"*64)]):
            result = io.BytesIO(b"model")
            result.geturl = lambda: url
            with (patch.object(setup.urllib.request, "urlopen", return_value=result),
                  self.assertRaisesRegex(captions.Failure, "speech")):
                setup.download("https://example.org", self.root / f"part{n}", limit, "speech", expected)

    def test_previous_version_preserved_on_failure(self):
        current = self.root / "v1"
        current.mkdir()
        (current/"previous").write_text("working")
        original = Path.rename

        def move(path, target):
            if path.name == "runtime":
                raise OSError("failed")
            return original(path, target)

        with (patch.object(setup, "ROOT", self.root), patch.object(setup, "RUNTIME", current),
              patch.object(setup.shutil, "which", return_value="/usr/bin/uv"),
              patch.object(setup, "prepare", side_effect=lambda stage: stage.mkdir()),
              patch.object(Path, "rename", move), self.assertRaises(OSError)):
            setup.install()
        self.assertEqual((current / "previous").read_text(), "working")
        self.assertFalse(list(self.root.glob(".setup-*")))


@unittest.skipUnless(importlib.util.find_spec("numpy"), "numpy required for PCM test")
class Pipeline(unittest.TestCase):
    """Use real pipes, numpy, isolated Python and worker processes, without an audio session."""

    @staticmethod
    def fake_dependencies(site):
        package = site / "faster_whisper"
        package.mkdir()
        (package / "__init__.py").write_text('''
import os
from types import SimpleNamespace
class WhisperModel:
    def __init__(self, path, **opts):
        assert opts["device"] == "cpu" and opts["local_files_only"]
        assert os.getenv("HF_HUB_OFFLINE") == "1"
    def detect_language(self, audio):
        return "en", .99, []
    def transcribe(self, audio, language, task, **opts):
        assert language == "en" and task == "transcribe"
        assert str(audio.dtype) == "float32"
        text = "Good morning." if audio.any() else ""
        return [SimpleNamespace(text=text, avg_logprob=-.35, no_speech_prob=.1, compression_ratio=1.1)], None
''')
        (package / "vad.py").write_text('''
from types import SimpleNamespace as VadOptions
def get_vad_model():
    return lambda samples: None
def get_speech_timestamps(samples, opts):
    return [{"start":0,"end":len(samples)}] if samples.any() else []
''')
        (site / "sentencepiece.py").write_text('''
class SentencePieceProcessor:
    def __init__(self, model_file): pass
    def encode(self, text, out_type): return text.split()
    def decode(self, pieces): return " ".join(pieces)
''')
        (site / "ctranslate2.py").write_text('''
from types import SimpleNamespace
class Translator:
    def __init__(self, path, **opts):
        assert opts["device"] == "cpu" and opts["compute_type"] == "int8"
    def translate_batch(self, batch, target_prefix, **opts):
        assert target_prefix == [["<ru>"]] and batch == [["Good", "morning."]]
        return [SimpleNamespace(hypotheses=[["<ru>", "Доброе", "утро."]])]
''')

    def install_offline(self, root):
        original = setup.command

        def command(args, failure, timeout):
            if failure == "python":
                venv.EnvBuilder(symlinks=True, system_site_packages=True).create(args[-1])
            elif failure == "libraries":
                python = Path(args[args.index("--python")+1])
                self.fake_dependencies(next(python.parents[1].glob("lib/python*/site-packages")))
            else:
                original(args, failure, timeout)

        def download(url, dest, limit, phase, digest=None):
            if phase == "speech":
                dest.write_bytes(b"test")
                return
            with zipfile.ZipFile(dest, "w") as z:
                z.writestr("pair/metadata.json", '{"from_code":"en","to_code":"ru","target_prefix":"<ru>"}')
                z.writestr("pair/model/model.bin", b"")
                z.writestr("pair/sentencepiece.model", b"")

        with (patch.object(setup, "ROOT", root), patch.object(setup, "RUNTIME", root / "v1"),
              patch.object(setup.shutil, "which", return_value="uv"), patch.object(setup, "emit") as messages,
              patch.object(setup, "command", command), patch.object(setup, "download", download)):
            setup.install()
        self.assertEqual([call.kwargs["state"] for call in messages.call_args_list],
                         ["python", "libraries", "speech", "translation", "verify", "installed"])

    def test_source_to_caption_then_stop(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        self.install_offline(home/"revelation-captions")
        env = dict(HOME=str(home), XDG_DATA_HOME=str(home), LANG="C.UTF-8", PATH=str(home))
        pcm = b"\x00\x10" * captions.RATE
        if shutil.which("espeak-ng") and shutil.which("ffmpeg"):
            voice = subprocess.check_output(["espeak-ng", "--stdout", "-v", "en", "Good morning."], timeout=4)
            pcm = subprocess.check_output(["ffmpeg","-loglevel","error","-i","pipe:0","-ar","16000","-ac","1",
                                           "-f","s16le","pipe:1"], input=voice, timeout=4)
        (home / "sample.pcm").write_bytes(pcm)
        graph = [node(1), node(2, name="Game"), node(3, "Audio/Sink"), link(2, 3)]
        capture = [node(8, "Stream/Input/Audio", "TAG"), link(1, 8)]
        (home / "pw-dump").write_text(f"""#!{sys.executable}
import json
from pathlib import Path
tag = Path.home() / "tag"
items = {graph!r}
if tag.exists():
    items += json.loads({json.dumps(capture)!r}.replace("TAG",tag.read_text()))
print(json.dumps(items))
""")
        (home / "pw-record").write_text(f"#!{sys.executable}\n"+'''
import json, sys, signal, time
from pathlib import Path
home = Path.home()
args = sys.argv
assert args[args.index("--target")+1] == "121" and args[args.index("--rate")+1] == "16000"
assert args[args.index("--channels")+1] == "1" and "--raw" in args
props = json.loads(args[args.index("--properties")+1])
def finish(*args):
    (home / "tag").unlink()
    sys.exit(0)
signal.signal(signal.SIGTERM, finish)
(home / "tag").write_text(props["node.name"])
sys.stdout.buffer.write((home / "sample.pcm").read_bytes())
sys.stdout.buffer.flush()
time.sleep(10)
''')
        for name in ("pw-dump", "pw-record"):
            (home / name).chmod(0o700)
        command = [sys.executable, "-IB", str(ROOT/"profile/captions.py")]
        probe = json.loads(subprocess.check_output(command + ["probe"], env=env, timeout=5))
        self.assertTrue(probe["ready"])
        stream = probe["streams"][0]
        self.assertEqual(stream["name"], "Firefox")
        with subprocess.Popen(command+["start", stream["key"], "auto", "ru"], env=env, bufsize=0,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as worker:
            try:
                for expected in ({"state":"loading"}, {"state":"listening"}, {"caption":"Доброе утро."}):
                    self.assertTrue(select.select([worker.stdout], [], [], 6)[0], expected)
                    self.assertEqual(json.loads(worker.stdout.readline()), expected)
                self.assertEqual(worker.communicate(b"stop\n", timeout=4), (b"", b""))
                self.assertEqual(worker.returncode, 0)
                self.assertFalse((home/"tag").exists(), "recording still active")
            finally:
                if worker.poll() is None:
                    worker.terminate()
