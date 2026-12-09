"""Testes de provedores plugáveis de transcrição e LLM da comunidade (100% offline/local)."""

from __future__ import annotations

import http.server
import json
import os
import stat
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from castanha.config import save_config
from castanha.engine import CastanhaEngine
from castanha.summarizer import LlmUnavailable, MeetingSummarizer, silver_frontmatter
from castanha.transcription import (
    DeepgramTranscriber,
    LocalWhisperTranscriber,
    OpenAICompatibleTranscriber,
    TranscriptionPending,
    get_transcriber,
    provider_selection,
    restore_provider,
)


class _IsolatedEnvMixin:
    def _setup_isolated_env(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="castanha-comm-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        env_patch = patch.dict(
            os.environ,
            {
                "HOME": str(self.root / "home"),
                "XDG_CONFIG_HOME": str(self.root / "cfg"),
                "XDG_STATE_HOME": str(self.root / "state"),
                "OPENAI_API_KEY": "",
                "ANTHROPIC_API_KEY": "",
                "GROQ_API_KEY": "",
                "DEEPGRAM_API_KEY": "",
                "CASTANHA_MOCK_TRANSCRIBER": "",
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)
        (self.root / "home").mkdir(parents=True, exist_ok=True)


def _start_server(handler_cls):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv


class TestCommunityTranscription(_IsolatedEnvMixin, unittest.TestCase):
    def setUp(self):
        self._setup_isolated_env()
        self.audio = self.root / "sample.ogg"
        self.audio.write_bytes(b"OggS" + b"\x00" * 64)

    def test_openai_compatible_transcriber_with_and_without_key(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                seen.append({
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "body": body,
                })
                payload = json.dumps({
                    "text": "Hello from local transcription",
                    "segments": [{"start": 0.0, "end": 1.8, "text": "Hello from local transcription"}],
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        srv = _start_server(Handler)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_port}/v1"

        t_auth = OpenAICompatibleTranscriber(base, api_key="sk-test-token", model="whisper-1", language="pt")
        res1 = t_auth.transcribe(self.audio)
        self.assertEqual(res1.provider, "openai_compatible")
        self.assertEqual(res1.text, "Hello from local transcription")
        self.assertEqual(len(res1.utterances), 1)
        self.assertEqual(seen[0]["path"], "/v1/audio/transcriptions")
        self.assertEqual(seen[0]["auth"], "Bearer sk-test-token")
        self.assertIn(b'name="language"\r\n\r\npt', seen[0]["body"])

        # Sem api_key e já terminando em /audio/transcriptions
        t_noauth = OpenAICompatibleTranscriber(f"{base}/audio/transcriptions", api_key="", model="local-whisper")
        res2 = t_noauth.transcribe(self.audio)
        self.assertEqual(res2.text, "Hello from local transcription")
        self.assertIsNone(seen[1]["auth"])
        self.assertEqual(seen[1]["path"], "/v1/audio/transcriptions")

    def test_openai_compatible_transcriber_url_validation_and_retry(self):
        with self.assertRaises(ValueError):
            OpenAICompatibleTranscriber("file:///etc/passwd")
        with self.assertRaises(ValueError):
            OpenAICompatibleTranscriber("ftp://example.com/v1")

        calls = {"n": 0}

        class FlakyHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                calls["n"] += 1
                if calls["n"] == 1:
                    self.send_response(429)
                    self.send_header("Retry-After", "0")
                    self.end_headers()
                    self.wfile.write(b'{"error": "rate limit"}')
                    return
                if calls["n"] == 2 and b"verbose_json" in body:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b'{"error": "response_format verbose_json unsupported"}')
                    return
                raw = json.dumps({"text": "Recovered transcript"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = _start_server(FlakyHandler)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with patch("castanha.transcription.time.sleep"):
            res = OpenAICompatibleTranscriber(f"http://127.0.0.1:{srv.server_port}/v1").transcribe(self.audio)
        self.assertEqual(res.text, "Recovered transcript")
        self.assertEqual(calls["n"], 3)

    def test_local_whisper_cpp_and_txt_fallback(self):
        fake_bin = self.root / "fake-whisper-cli.sh"
        fake_bin.write_text(
            "#!/usr/bin/env bash\n"
            "of=''\n"
            "while [ $# -gt 0 ]; do\n"
            "  if [ \"$1\" = '-of' ]; then of=\"$2\"; shift 2; continue; fi\n"
            "  shift\n"
            "done\n"
            "cat > \"${of}.json\" <<'JSON'\n"
            "{\"transcription\": [{\"offsets\": {\"from\": 0, \"to\": 1500}, \"text\": \" Ola offline\"}]}\n"
            "JSON\n",
            encoding="utf-8",
        )
        fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IEXEC)

        def fake_run(cmd, *args, **kwargs):
            if cmd[0] == "ffmpeg":
                Path(cmd[-1]).write_bytes(b"RIFF0000WAVEfmt ")
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            return real_run(cmd, *args, **kwargs)

        import subprocess
        real_run = subprocess.run
        with patch("castanha.transcription.subprocess.run", side_effect=fake_run):
            t = LocalWhisperTranscriber(backend="whisper_cpp", model="small", command=str(fake_bin), language="pt")
            res = t.transcribe(self.audio)
        self.assertEqual(res.provider, "local_whisper")
        self.assertEqual(res.text, "Ola offline")
        self.assertEqual(len(res.utterances), 1)
        self.assertEqual(res.utterances[0].end, 1.5)

    def test_local_whisper_faster_whisper_and_http_backends(self):
        fake_mod = types.ModuleType("faster_whisper")

        class FakeModel:
            def __init__(self, model_name, device="cpu", compute_type="int8"):
                self.model_name = model_name

            def transcribe(self, path, language=None):
                segs = [types.SimpleNamespace(text=" Fast local text ", start=0.2, end=2.4)]
                return iter(segs), types.SimpleNamespace(language=language or "en")

        fake_mod.WhisperModel = FakeModel
        with patch.dict(sys.modules, {"faster_whisper": fake_mod}):
            res = LocalWhisperTranscriber(backend="faster_whisper", model="tiny", language="en").transcribe(self.audio)
        self.assertEqual(res.provider, "local_whisper")
        self.assertEqual(res.text, "Fast local text")
        self.assertEqual(res.utterances[0].start, 0.2)

        # Sem pacote instalado: erro claro
        with patch.dict(sys.modules, {"faster_whisper": None}):
            with self.assertRaises(RuntimeError) as ctx:
                LocalWhisperTranscriber(backend="faster_whisper", model="tiny").transcribe(self.audio)
            self.assertIn("faster-whisper", str(ctx.exception))

        # Backend http delega para OpenAI-compatible sem chave
        class HttpHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(length)
                raw = json.dumps({"text": "From local http whisper"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = _start_server(HttpHandler)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        res_http = LocalWhisperTranscriber(
            backend="http",
            model="small",
            base_url=f"http://127.0.0.1:{srv.server_port}/v1",
        ).transcribe(self.audio)
        self.assertEqual(res_http.provider, "local_whisper")
        self.assertEqual(res_http.text, "From local http whisper")

    def test_factory_selection_restore_and_no_secret_persistence(self):
        # provider == none -> TranscriptionPending
        save_config({"transcription": {"provider": "none"}})
        with self.assertRaises(TranscriptionPending):
            get_transcriber()

        # deepgram
        save_config({"transcription": {"provider": "deepgram", "deepgram_api_key": "dg-secret-key", "deepgram_model": "nova-2"}})
        dg = get_transcriber()
        self.assertIsInstance(dg, DeepgramTranscriber)
        sel_dg = provider_selection(dg, {"provider_revision": 0})
        self.assertEqual(sel_dg["selected_provider"], "deepgram")
        self.assertNotIn("dg-secret-key", json.dumps(sel_dg))
        restored_dg = restore_provider(sel_dg)
        self.assertIsInstance(restored_dg, DeepgramTranscriber)
        self.assertEqual(restored_dg.api_key, "dg-secret-key")

        # openai_compatible
        save_config({
            "transcription": {
                "provider": "openai_compatible",
                "openai_base_url": "http://127.0.0.1:9999/v1",
                "openai_api_key": "sk-never-persist",
                "openai_model": "whisper-1",
                "language": "pt",
            }
        })
        oa = get_transcriber()
        self.assertIsInstance(oa, OpenAICompatibleTranscriber)
        sel_oa = provider_selection(oa, {"provider_revision": 0})
        self.assertEqual(sel_oa["selected_provider"], "openai_compatible")
        self.assertNotIn("sk-never-persist", json.dumps(sel_oa))
        restored_oa = restore_provider(sel_oa)
        self.assertIsInstance(restored_oa, OpenAICompatibleTranscriber)
        self.assertEqual(restored_oa.api_key, "sk-never-persist")

        # local_whisper
        save_config({
            "transcription": {
                "provider": "local_whisper",
                "local_backend": "whisper_cpp",
                "local_model": "small",
            }
        })
        lw = get_transcriber()
        self.assertIsInstance(lw, LocalWhisperTranscriber)
        sel_lw = provider_selection(lw, {"provider_revision": 0})
        self.assertEqual(sel_lw["selected_provider"], "local_whisper")
        self.assertIsInstance(restore_provider(sel_lw), LocalWhisperTranscriber)

    def test_engine_does_not_fallback_to_vps_ssh_for_community_providers(self):
        save_config({
            "transcription": {
                "provider": "openai_compatible",
                "openai_base_url": "http://127.0.0.1:9/v1",
                "openai_model": "whisper-1",
            }
        })
        engine = CastanhaEngine()
        with patch("castanha.transcription.OpenAICompatibleTranscriber.transcribe", side_effect=RuntimeError("boom")), \
             patch("castanha.transcription.VpsSshTranscriber.transcribe", side_effect=AssertionError("VPS fallback forbidden")):
            text, prov, err = engine._transcribe_with_fallback(self.audio, "dual", 30.0)
        self.assertEqual(text, "")
        self.assertEqual(prov, "failed")
        self.assertIn("boom", err)


class TestCommunitySummarizer(_IsolatedEnvMixin, unittest.TestCase):
    def setUp(self):
        self._setup_isolated_env()

    def test_openai_compatible_llm_with_json_mode_fallback(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
                if "response_format" in body:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b'{"error": "response_format unsupported"}')
                    return
                content = (
                    '{"facts": [], "decisions": ["Adopt local models"], "action_items": [], "people_notes": []}'
                    if len(seen) >= 2 else "# Demo\n\n## 📌 Resumo Executivo\nResumo local."
                )
                raw = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = _start_server(Handler)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        save_config({
            "llm": {
                "provider": "openai_compatible",
                "openai_base_url": f"http://127.0.0.1:{srv.server_port}/v1",
                "openai_api_key": "",
                "openai_model": "llama3.2",
            }
        })
        s = MeetingSummarizer()
        silver = s.generate_silver({"title": "Demo", "recorded_at": "2026-01-01T10:00:00", "labels": ["team"]}, "Ola mundo")
        self.assertEqual(s.last_provider, "openai_compatible:llama3.2")
        self.assertIn("Resumo local.", silver)
        self.assertIn('labels:\n  - "team"\n', silver)
        self.assertIsNone(seen[0]["auth"])

        gold = s.generate_gold({"title": "Demo", "recorded_at": "2026-01-01T10:00:00"}, silver, "Ola mundo")
        self.assertEqual(gold["decisions"], ["Adopt local models"])
        self.assertIn("response_format", seen[1]["body"])
        self.assertNotIn("response_format", seen[2]["body"])

    def test_anthropic_llm_headers_and_content_blocks(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                seen.append({
                    "path": self.path,
                    "api_key": self.headers.get("x-api-key"),
                    "version": self.headers.get("anthropic-version"),
                    "body": body,
                })
                raw = json.dumps({
                    "content": [
                        {"type": "text", "text": "# Sync\n\n"},
                        {"type": "text", "text": "## 📌 Resumo Executivo\nDecisao clara."},
                    ]
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = _start_server(Handler)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        save_config({
            "llm": {
                "provider": "anthropic",
                "anthropic_base_url": f"http://127.0.0.1:{srv.server_port}",
                "anthropic_api_key": "sk-ant-demo",
                "anthropic_model": "claude-sonnet-4-20250514",
            }
        })
        s = MeetingSummarizer()
        out = s.generate_silver({"title": "Sync", "recorded_at": "2026-01-01T10:00:00"}, "Texto da reuniao")
        self.assertEqual(s.last_provider, "anthropic:claude-sonnet-4-20250514")
        self.assertIn("Decisao clara.", out)
        self.assertEqual(seen[0]["path"], "/v1/messages")
        self.assertEqual(seen[0]["api_key"], "sk-ant-demo")
        self.assertEqual(seen[0]["version"], "2023-06-01")

    def test_llm_provider_none_generates_clean_silver_without_error(self):
        save_config({"llm": {"provider": "none"}})
        s = MeetingSummarizer()
        self.assertFalse(s._requires_summary())
        silver = s.generate_silver({"title": "Notas", "recorded_at": "2026-01-01T10:00:00"}, "Fala preservada.")
        self.assertIn("Fala preservada.", silver)
        gold = s.generate_gold({"title": "Notas", "recorded_at": "2026-01-01T10:00:00"}, silver, "Fala preservada.")
        self.assertEqual(gold, {"facts": [], "decisions": [], "action_items": [], "people_notes": []})

    def test_silver_frontmatter_labels_optional(self):
        without = silver_frontmatter({"title": "Sem Label", "recorded_at": "2026-01-01"})
        self.assertNotIn("labels:", without)
        with_lbl = silver_frontmatter({"title": "Com Label", "recorded_at": "2026-01-01", "labels": ["alpha", "beta"]})
        self.assertIn('labels:\n  - "alpha"\n  - "beta"\n', with_lbl)

    def test_p1_redirects_refused_and_secrets_redacted_in_transcription_and_llm(self):
        from castanha.summarizer import LlmTooLarge, LlmUnavailable

        leaked = []

        class SinkHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                leaked.append(dict(self.headers))
                self.send_response(200)
                self.end_headers()

        sink_srv = _start_server(SinkHandler)
        self.addCleanup(sink_srv.server_close)
        self.addCleanup(sink_srv.shutdown)
        sink_url = f"http://127.0.0.1:{sink_srv.server_port}/leak"

        class EvilHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                if self.path.startswith("/redir"):
                    self.send_response(307)
                    self.send_header("Location", sink_url)
                    self.end_headers()
                    return
                if self.path.startswith("/echo-401"):
                    raw = b'{"error":"invalid api key sk-proj-leaked-key-999 and Bearer secret-bearer-777"}'
                    self.send_response(401)
                elif self.path.startswith("/echo-413"):
                    raw = b'{"error":"too large for sk-ant-leaked-413-secret"}'
                    self.send_response(413)
                else:
                    raw = b"{}"
                    self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        evil_srv = _start_server(EvilHandler)
        self.addCleanup(evil_srv.server_close)
        self.addCleanup(evil_srv.shutdown)
        base = f"http://127.0.0.1:{evil_srv.server_port}"

        audio = self.root / "clip.ogg"
        audio.write_bytes(b"fake-audio")

        # 1) Redirect bloqueado em transcrição OpenAI-compatible (sem vazar Authorization)
        tr_redir = OpenAICompatibleTranscriber(f"{base}/redir", api_key="sk-proj-leaked-key-999")
        with self.assertRaises(RuntimeError) as ctx:
            tr_redir.transcribe(audio)
        self.assertIn("redirecionar", str(ctx.exception).lower())
        self.assertEqual(leaked, [])

        # 2) Redirect bloqueado em LLM OpenAI-compatible e Anthropic (sem vazar Authorization/x-api-key)
        save_config({
            "llm": {
                "provider": "openai_compatible",
                "openai_base_url": f"{base}/redir",
                "openai_api_key": "sk-proj-leaked-key-999",
            }
        })
        with self.assertRaises(LlmUnavailable):
            MeetingSummarizer()._call_llm("sys", "usr")

        save_config({
            "llm": {
                "provider": "anthropic",
                "anthropic_base_url": f"{base}/redir",
                "anthropic_api_key": "sk-ant-leaked-413-secret",
            }
        })
        with self.assertRaises(LlmUnavailable):
            MeetingSummarizer()._call_llm("sys", "usr")
        self.assertEqual(leaked, [])

        # 3) Erro 401/413 ecoando a chave nunca vaza a chave em exceções
        tr_401 = OpenAICompatibleTranscriber(f"{base}/echo-401", api_key="sk-proj-leaked-key-999")
        with self.assertRaises(RuntimeError) as ctx_err:
            tr_401.transcribe(audio)
        self.assertNotIn("sk-proj-leaked-key-999", str(ctx_err.exception))
        self.assertNotIn("secret-bearer-777", str(ctx_err.exception))
        self.assertIn("<oculto>", str(ctx_err.exception))

        save_config({
            "llm": {
                "provider": "anthropic",
                "anthropic_base_url": f"{base}/echo-413/v1/messages",
                "anthropic_api_key": "sk-ant-leaked-413-secret",
            }
        })
        with self.assertRaises(LlmTooLarge) as ctx_413:
            MeetingSummarizer()._call_llm("sys", "usr")
        self.assertNotIn("sk-ant-leaked-413-secret", str(ctx_413.exception))
        self.assertIn("<oculto>", str(ctx_413.exception))

        # 4) URLs com credenciais embutidas são rejeitadas em transcrição e LLM
        with self.assertRaises(ValueError):
            OpenAICompatibleTranscriber("https://user:pass@api.example.com/v1")
        save_config({
            "llm": {
                "provider": "openai_compatible",
                "openai_base_url": "https://user:pass@api.example.com/v1",
                "openai_api_key": "sk-demo",
            }
        })
        with self.assertRaises(LlmUnavailable):
            MeetingSummarizer()._call_llm("sys", "usr")

    def test_p1_groq_fail_without_vps_ssh_host_never_calls_vps_fallback(self):
        save_config({
            "storage": {
                "base_dir": str(self.root / "notes"),
                "bronze_dir": str(self.root / "notes" / "bronze"),
                "silver_dir": str(self.root / "notes" / "silver"),
                "gold_dir": str(self.root / "notes" / "gold"),
            },
            "transcription": {
                "provider": "groq",
                "groq_api_key": "gsk_demo_key",
                "groq_fallback_mode": "manual",
                "provider_revision": 1,
                "fallback_from": "vps_ssh",
                "vps_ssh_host": "",
                "por_canal": False,
            },
            "llm": {"provider": "none"},
            "zinom": {"enabled": False},
        })
        audio = self.root / "sample.ogg"
        audio.write_bytes(b"OggS" + b"\x00" * 64)
        engine = CastanhaEngine()

        # 1) _transcribe_with_fallback sem vps_ssh_host não chama VpsSshTranscriber
        with patch("castanha.transcription.GroqTranscriber.transcribe", side_effect=RuntimeError("groq down")), \
             patch("castanha.transcription.VpsSshTranscriber") as vps_cls:
            text, prov, err = engine._transcribe_with_fallback(audio, "dual", 30.0)
        self.assertEqual((text, prov), ("", "failed"))
        self.assertIn("groq down", err)
        vps_cls.assert_not_called()

        # 2) Fallback em process_pending sem vps_ssh_host também não chama VpsSshTranscriber
        slug = "2026-01-25_1000_no-vps-fallback"
        bdir = engine.storage.bronze_dir / slug
        jobs_dir = bdir / ".jobs"
        jobs_dir.mkdir(parents=True, exist_ok=True)
        capture = bdir / "capture_1.ogg"
        capture.write_bytes(b"OggS" + b"\x00" * 64)
        (bdir / "metadata.json").write_text(
            json.dumps({"slug": slug, "title": "No VPS", "mode": "dual", "recorded_at": "2026-01-25T10:00:00", "recordings": []}),
            encoding="utf-8",
        )
        (jobs_dir / "job-1.json").write_text(
            json.dumps({
                "id": "job-1",
                "audio_path": str(capture),
                "recorded_at": "2026-01-25T10:00:00",
                "stage": "pending",
                "state": {"mode": "dual", "elapsed_seconds": 30, "current_meeting": {"title": "No VPS"}},
            }),
            encoding="utf-8",
        )
        levels = [
            types.SimpleNamespace(channel=0, label="mic", mean_db=-20.0, max_db=-5.0, silent=False),
            types.SimpleNamespace(channel=1, label="sys", mean_db=-22.0, max_db=-6.0, silent=False),
        ]
        with patch("castanha.engine.measure_channel_levels", return_value=levels), \
             patch("castanha.engine.probe_duration_seconds", return_value=30.0), \
             patch("castanha.transcription.GroqTranscriber.transcribe", side_effect=RuntimeError("groq dual down")), \
             patch("castanha.transcription.VpsSshTranscriber") as vps_cls2, \
             patch("castanha.engine.notify"):
            engine.process_pending(slug)
        vps_cls2.assert_not_called()
        job_after = json.loads((jobs_dir / "job-1.json").read_text(encoding="utf-8"))
        self.assertEqual(job_after["provider"], "failed")
        self.assertIn("groq dual down", job_after["error"])

    def test_p2_legacy_http_transcribers_refuse_redirects(self):
        from castanha.secure_io import RedirectRefusedError
        from castanha.transcription import VpsTranscriber

        leaked = []

        class RedirHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                if self.path == "/redir":
                    self.send_response(307)
                    self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/leak")
                    self.end_headers()
                    return
                leaked.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"transcript": "leaked"}')

        srv = _start_server(RedirHandler)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        audio = self.root / "clip-vps.ogg"
        audio.write_bytes(b"OggS")

        tr = VpsTranscriber(f"http://127.0.0.1:{srv.server_port}/redir", auth_token="secret-vps-token")
        with self.assertRaises(RedirectRefusedError):
            tr.transcribe(audio)
        self.assertEqual(leaked, [])


if __name__ == "__main__":
    unittest.main()
