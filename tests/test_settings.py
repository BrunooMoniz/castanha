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
from castanha.settings import SettingsError, get_settings, save_settings, test_connection as run_test_connection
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
        res_ant = run_test_connection({
            "target": "llm",
            "provider": "anthropic",
            "anthropic_base_url": f"http://127.0.0.1:{srv.server_port}",
            "anthropic_api_key": "sk-ant-ok",
        })
        self.assertTrue(res_ant["ok"])
        self.assertIn("claude-sonnet-4-20250514", res_ant["models"])

        # Erro 401 nunca vaza o segredo na mensagem
        res_err = run_test_connection({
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

    def test_p0_ssh_option_injection_blocked_in_save_and_test(self):
        malicious_hosts = [
            "-oProxyCommand=touch /tmp/pwned",
            "-F/etc/passwd",
            "host;id",
            "host with spaces",
            "host\nProxyCommand=id",
            "host\x00evil",
        ]
        for bad in malicious_hosts:
            with self.assertRaises(SettingsError, msg=f"vps_ssh_host deveria falhar: {bad!r}"):
                save_settings({"transcription": {"vps_ssh_host": bad}})
            with self.assertRaises(SettingsError, msg=f"hermes_ssh_host deveria falhar: {bad!r}"):
                save_settings({"llm": {"hermes_ssh_host": bad}})
            with self.assertRaises(SettingsError, msg=f"openclaw_ssh_host deveria falhar: {bad!r}"):
                save_settings({"llm": {"openclaw_ssh_host": bad}})

            with patch("castanha.settings.subprocess.run") as run_mock:
                r1 = run_test_connection({"target": "transcription", "provider": "vps_ssh", "vps_ssh_host": bad})
                r2 = run_test_connection({"target": "llm", "provider": "hermes_ssh", "hermes_ssh_host": bad})
                r3 = run_test_connection({"target": "llm", "provider": "openclaw_ssh", "openclaw_ssh_host": bad})
            self.assertFalse(r1["ok"])
            self.assertFalse(r2["ok"])
            self.assertFalse(r3["ok"])
            run_mock.assert_not_called()

        # Host válido funciona e sempre passa "--" antes do host no comando ssh
        with patch("castanha.settings.subprocess.run") as run_mock:
            run_mock.return_value = subprocess.CompletedProcess(["ssh"], 0, "", "")
            res = run_test_connection({"target": "transcription", "provider": "vps_ssh", "vps_ssh_host": "user@demo-vps:22"})
        self.assertTrue(res["ok"])
        cmd = run_mock.call_args.args[0]
        self.assertIn("--", cmd)
        self.assertEqual(cmd[cmd.index("--") + 1], "user@demo-vps:22")

    def test_p1_http_redirects_refused_without_leaking_auth_headers(self):
        leaked = []

        class TargetHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                leaked.append({
                    "auth": self.headers.get("Authorization"),
                    "x_api_key": self.headers.get("x-api-key"),
                })
                raw = b'{"data": []}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        target_srv = _start_server(TargetHandler)
        self.addCleanup(target_srv.server_close)
        self.addCleanup(target_srv.shutdown)
        target_url = f"http://127.0.0.1:{target_srv.server_port}/v1/models"

        class RedirectHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(307)
                self.send_header("Location", target_url)
                self.end_headers()

        redir_srv = _start_server(RedirectHandler)
        self.addCleanup(redir_srv.server_close)
        self.addCleanup(redir_srv.shutdown)

        r_oa = run_test_connection({
            "target": "llm",
            "provider": "openai_compatible",
            "openai_base_url": f"http://127.0.0.1:{redir_srv.server_port}/v1",
            "openai_api_key": "sk-secret-must-not-redirect",
        })
        r_ant = run_test_connection({
            "target": "llm",
            "provider": "anthropic",
            "anthropic_base_url": f"http://127.0.0.1:{redir_srv.server_port}",
            "anthropic_api_key": "sk-ant-must-not-redirect",
        })
        self.assertFalse(r_oa["ok"])
        self.assertFalse(r_ant["ok"])
        self.assertIn("Redirect", r_oa["message"])
        self.assertIn("Redirect", r_ant["message"])
        self.assertEqual(leaked, [])

    def test_p1_partial_community_config_never_inherits_ssh_or_fake_llm_ready(self):
        from castanha.labels import create_label
        from castanha.summarizer import MeetingSummarizer

        # Sem config.json: provedores padrão de comunidade são 'none', nunca hermes_ssh/vps_ssh
        initial = get_settings()
        self.assertEqual(initial["transcription"]["provider"], "none")
        self.assertEqual(initial["llm"]["provider"], "none")
        self.assertEqual(initial["llm"]["hermes_ssh_host"], "")
        self.assertEqual(initial["llm"]["openclaw_ssh_host"], "")
        self.assertEqual(initial["transcription"]["vps_ssh_host"], "")
        self.assertEqual(initial["integrations"]["zinom"]["endpoint"], "")
        self.assertFalse(initial["setup"]["transcription_ready"])
        self.assertFalse(initial["setup"]["llm_ready"])
        self.assertTrue(initial["setup"]["needs_setup"])

        # Criar apenas uma label gera config.json sem transcription/llm: ambos seguem não prontos e seguros
        create_label("Product", color="blue")
        after_label = get_settings()
        self.assertTrue(after_label["setup"]["config_exists"])
        self.assertFalse(after_label["setup"]["transcription_ready"])
        self.assertFalse(after_label["setup"]["llm_ready"])
        self.assertTrue(after_label["setup"]["needs_setup"])
        self.assertEqual(after_label["transcription"]["provider"], "none")
        self.assertEqual(after_label["llm"]["provider"], "none")
        with self.assertRaises(TranscriptionPending):
            get_transcriber()
        self.assertEqual(MeetingSummarizer().provider, "none")

        # Salvar somente transcription não marca llm_ready=True nem herda hermes_ssh
        after_t = save_settings({
            "transcription": {"provider": "local_whisper", "local_backend": "whisper_cpp", "local_model": "small"}
        })
        self.assertTrue(after_t["setup"]["transcription_ready"])
        self.assertFalse(after_t["setup"]["llm_ready"])
        self.assertEqual(after_t["llm"]["provider"], "none")
        self.assertEqual(MeetingSummarizer().provider, "none")

        # Setup legado explícito no config.json continua pronto sem migração
        save_config({
            "transcription": {"provider": "vps_ssh", "vps_ssh_host": "legacy-box"},
            "llm": {"provider": "hermes_ssh", "hermes_ssh_host": "legacy-box"},
        })
        legacy = get_settings()
        self.assertEqual(legacy["transcription"]["provider"], "vps_ssh")
        self.assertEqual(legacy["llm"]["provider"], "hermes_ssh")
        self.assertTrue(legacy["setup"]["transcription_ready"])
        self.assertTrue(legacy["setup"]["llm_ready"])

    def test_p2_url_credentials_zinom_endpoint_and_control_chars_validation(self):
        # Credenciais embutidas na URL são recusadas
        for bad_url in ("https://user:pass@api.example.com/v1", "http://token@127.0.0.1:8080/v1"):
            with self.assertRaises(SettingsError):
                save_settings({"transcription": {"openai_base_url": bad_url}})
            with self.assertRaises(SettingsError):
                save_settings({"llm": {"openai_base_url": bad_url}})
            with self.assertRaises(SettingsError):
                save_settings({"llm": {"anthropic_base_url": bad_url}})

        # Endpoint Zinom vazio permanece vazio (sem fallback literal para servidor externo)
        saved = save_settings({"integrations": {"zinom": {"enabled": False, "endpoint": ""}}})
        self.assertEqual(saved["integrations"]["zinom"]["endpoint"], "")

        # Caracteres de controle rejeitados em todos os campos texto
        text_fields_t = (
            "language", "openai_model", "groq_model", "deepgram_model",
            "local_command", "local_model", "local_language",
        )
        for field in text_fields_t:
            for ctrl in ("bad\nval", "bad\rval", "bad\x00val"):
                with self.assertRaises(SettingsError, msg=f"transcription.{field} deveria recusar {ctrl!r}"):
                    save_settings({"transcription": {field: ctrl}})

        text_fields_l = ("openai_model", "anthropic_model", "model", "fallback_provider")
        for field in text_fields_l:
            for ctrl in ("bad\nval", "bad\rval", "bad\x00val"):
                with self.assertRaises(SettingsError, msg=f"llm.{field} deveria recusar {ctrl!r}"):
                    save_settings({"llm": {field: ctrl}})


if __name__ == "__main__":
    unittest.main()
