"""Testes de castanha.settings e CLI `castanha settings` / `castanha status --json`."""

from __future__ import annotations

import http.server
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from castanha.config import get_config_file, load_config, redact_secrets, save_config
from castanha.settings import SettingsError, get_settings, save_settings, test_connection
from castanha.transcription import GroqTranscriber, TranscriptionPending, get_transcriber

REPO = Path(__file__).resolve().parents[1]
CLI = REPO / "bin" / "castanha"


def _start_server(handler_cls):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv


class TestSettingsAndCli(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="castanha-settings-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.env_map = {
            "HOME": str(self.root / "home"),
            "XDG_CONFIG_HOME": str(self.root / "cfg"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "OPENAI_API_KEY": "",
            "ANTHROPIC_API_KEY": "",
            "GROQ_API_KEY": "",
            "DEEPGRAM_API_KEY": "",
            "CASTANHA_MOCK_TRANSCRIBER": "",
        }
        (self.root / "home").mkdir(parents=True, exist_ok=True)
        p = patch.dict(os.environ, self.env_map)
        p.start()
        self.addCleanup(p.stop)

    def _run_cli(self, *args, stdin_data=None):
        env = {**os.environ, **self.env_map}
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            input=stdin_data,
            capture_output=True,
            text=True,
            env=env,
        )

    def test_first_run_without_config_or_zinom(self):
        s = get_settings()
        self.assertEqual(s["status"], "ok")
        self.assertFalse(s["setup"]["config_exists"])
        self.assertTrue(s["setup"]["needs_setup"])
        self.assertFalse(s["setup"]["transcription_ready"])
        self.assertFalse(s["integrations"]["zinom"]["enabled"])
        self.assertTrue(len(s["presets"]["transcription"]) >= 5)
        self.assertTrue(len(s["presets"]["llm"]) >= 5)

        r = self._run_cli("status", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertIn("setup", data)
        self.assertTrue(data["setup"]["needs_setup"])

    def test_redact_secrets_covers_new_keys(self):
        redacted = redact_secrets({
            "transcription": {"openai_api_key": "sk-secret-1"},
            "llm": {"openai_api_key": "sk-secret-2", "anthropic_api_key": "sk-ant-3"},
        })
        self.assertEqual(redacted["transcription"]["openai_api_key"], "<oculto>")
        self.assertEqual(redacted["llm"]["openai_api_key"], "<oculto>")
        self.assertEqual(redacted["llm"]["anthropic_api_key"], "<oculto>")

    def test_save_settings_masks_secrets_and_preserves_legacy_fields(self):
        legacy_cfg = {
            "calendar": {
                "enabled": True,
                "shared_snapshot": {"path": "/tmp/snapshot.json", "max_age_sec": 3600, "refresh_command": ["echo", "ok"]},
                "zinom": {"enabled": True, "window_hours": 36},
            },
            "transcription": {
                "provider": "vps_ssh",
                "vps_ssh_host": "legacy-host",
                "vps_worker_contract": "faster-whisper-json-v2",
                "vps_model": "large-v3",
            },
            "llm": {
                "provider": "hermes_ssh",
                "hermes_ssh_host": "legacy-host",
                "hermes_models": [{"provider": "anthropic", "model": "demo-model"}],
                "openclaw_ssh_host": "legacy-oc",
            },
            "agents": [{"id": "bot1", "name": "Bot 1", "command": ["/bin/true"]}],
            "zinom": {
                "enabled": True,
                "endpoint": "https://example.invalid/mcp",
                "token_file": "/tmp/token.env",
                "token_key": "MCP_TOKEN",
            },
            "labels": [{"id": "client", "name": "Client", "color": "blue"}],
            "access_profiles": [],
        }
        save_config(legacy_cfg)

        saved = save_settings({
            "transcription": {
                "provider": "openai_compatible",
                "openai_base_url": "https://api.openai.com/v1",
                "openai_model": "whisper-1",
                "openai_api_key": "sk-top-secret-transcribe",
            },
            "llm": {
                "provider": "anthropic",
                "anthropic_base_url": "https://api.anthropic.com",
                "anthropic_model": "claude-sonnet-4-20250514",
                "anthropic_api_key": "sk-ant-top-secret",
            },
        })
        # Segredos nunca aparecem no retorno
        dumped = json.dumps(saved)
        self.assertNotIn("sk-top-secret-transcribe", dumped)
        self.assertNotIn("sk-ant-top-secret", dumped)
        self.assertTrue(saved["transcription"]["has_openai_api_key"])
        self.assertTrue(saved["llm"]["has_anthropic_api_key"])
        self.assertTrue(saved["setup"]["transcription_ready"])
        self.assertTrue(saved["setup"]["llm_ready"])
        self.assertFalse(saved["setup"]["needs_setup"])
        self.assertEqual(saved["integrations"]["agents_count"], 1)

        # Permissão 0600 e preservação integral dos campos legados
        cfg_file = get_config_file()
        self.assertEqual(stat.S_IMODE(cfg_file.stat().st_mode), 0o600)
        raw_disk = json.loads(cfg_file.read_text(encoding="utf-8"))
        self.assertEqual(raw_disk["llm"]["hermes_ssh_host"], "legacy-host")
        self.assertEqual(raw_disk["llm"]["openclaw_ssh_host"], "legacy-oc")
        self.assertEqual(raw_disk["transcription"]["vps_ssh_host"], "legacy-host")
        self.assertEqual(raw_disk["zinom"]["token_file"], "/tmp/token.env")
        self.assertEqual(raw_disk["calendar"]["shared_snapshot"]["path"], "/tmp/snapshot.json")
        self.assertEqual(raw_disk["agents"][0]["id"], "bot1")
        self.assertEqual(raw_disk["labels"][0]["id"], "client")

        # Re-salvar sem enviar segredo preserva o existente; clear_* remove
        saved2 = save_settings({"transcription": {"openai_model": "whisper-1"}})
        self.assertTrue(saved2["transcription"]["has_openai_api_key"])
        saved3 = save_settings({"transcription": {"clear_openai_api_key": True}})
        self.assertFalse(saved3["transcription"]["has_openai_api_key"])

    def test_save_settings_groq_enables_valid_revision_while_raw_config_keeps_fence(self):
        # Config manual sem provider_revision continua bloqueada pela cerca
        save_config({"transcription": {"provider": "groq", "groq_api_key": "gsk-demo"}})
        with self.assertRaises(TranscriptionPending):
            get_transcriber()

        # Escolhendo groq via save_settings funciona sem edição manual
        save_settings({"transcription": {"provider": "groq", "groq_api_key": "gsk-demo"}})
        t = get_transcriber()
        self.assertIsInstance(t, GroqTranscriber)

    def test_save_settings_validation(self):
        with self.assertRaises(SettingsError):
            save_settings({"transcription": {"provider": "invalid_provider"}})
        with self.assertRaises(SettingsError):
            save_settings({"transcription": {"openai_base_url": "file:///etc/passwd"}})
        with self.assertRaises(SettingsError):
            save_settings({"llm": {"provider": "unknown_llm"}})

    def test_connection_http_and_cli_without_disk_writes_or_secret_leak(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/v1/models" and self.headers.get("x-api-key") == "sk-ant-ok":
                    raw = json.dumps({"data": [{"id": "claude-sonnet-4-20250514"}]}).encode("utf-8")
                    self.send_response(200)
                elif self.path == "/v1/models" and self.headers.get("Authorization") == "Bearer sk-bad-secret":
                    raw = b'{"error": "bad key sk-bad-secret"}'
                    self.send_response(401)
                elif self.path == "/v1/models":
                    raw = json.dumps({"data": [{"id": "llama3.2"}, {"id": "whisper-1"}]}).encode("utf-8")
                    self.send_response(200)
                else:
                    raw = b'{"error": "not found"}'
                    self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = _start_server(Handler)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_port}/v1"

        # Teste via CLI sem gravar config.json
        r_ok = self._run_cli(
            "settings", "test", "--stdin", "--json",
            stdin_data=json.dumps({"target": "llm", "provider": "openai_compatible", "openai_base_url": base}),
        )
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr + r_ok.stdout)
        body = json.loads(r_ok.stdout)
        self.assertTrue(body["ok"])
        self.assertIn("llama3.2", body["models"])
        self.assertFalse(get_config_file().exists())

        # Anthropic com x-api-key
        res_ant = test_connection({
            "target": "llm",
            "provider": "anthropic",
            "anthropic_base_url": f"http://127.0.0.1:{srv.server_port}",
            "anthropic_api_key": "sk-ant-ok",
        })
        self.assertTrue(res_ant["ok"])
        self.assertIn("claude-sonnet-4-20250514", res_ant["models"])

        # Erro 401 nunca vaza o segredo na mensagem
        res_err = test_connection({
            "target": "llm",
            "provider": "openai_compatible",
            "openai_base_url": base,
            "openai_api_key": "sk-bad-secret",
        })
        self.assertFalse(res_err["ok"])
        self.assertNotIn("sk-bad-secret", res_err["message"])

        # CLI save + get roundtrip
        r_save = self._run_cli(
            "settings", "save", "--stdin", "--json",
            stdin_data=json.dumps({
                "transcription": {"provider": "local_whisper", "local_backend": "http", "local_base_url": base},
                "llm": {"provider": "none"},
            }),
        )
        self.assertEqual(r_save.returncode, 0, r_save.stderr + r_save.stdout)
        r_get = self._run_cli("settings", "get", "--json")
        self.assertEqual(r_get.returncode, 0, r_get.stderr)
        got = json.loads(r_get.stdout)
        self.assertEqual(got["transcription"]["provider"], "local_whisper")
        self.assertEqual(got["llm"]["provider"], "none")


if __name__ == "__main__":
    unittest.main()
