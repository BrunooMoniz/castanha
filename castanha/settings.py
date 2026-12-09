"""Gerenciamento seguro de configurações, presets da comunidade e testes de conexão."""

from __future__ import annotations

import copy
import importlib.util
import os
import re
import shlex
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from castanha.config import get_config_file, load_config, save_config
from castanha.secure_io import (
    MAX_HTTP_ERROR_BYTES,
    RedirectRefusedError,
    read_bounded,
    read_json_bounded,
    read_private_json,
    sanitize_secret_text,
    urlopen_no_redirect,
)

_SSH_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")

VALID_TRANSCRIPTION_PROVIDERS = (
    "openai_compatible",
    "local_whisper",
    "groq",
    "deepgram",
    "vps_ssh",
    "vps",
    "none",
    "mock",
)

VALID_LLM_PROVIDERS = (
    "openai_compatible",
    "anthropic",
    "groq",
    "hermes_ssh",
    "openclaw_ssh",
    "none",
)

VALID_LOCAL_BACKENDS = ("whisper_cpp", "faster_whisper", "http")

COMMUNITY_PRESETS: Dict[str, List[Dict[str, Any]]] = {
    "transcription": [
        {
            "id": "openai",
            "name": "OpenAI Whisper",
            "provider": "openai_compatible",
            "requires_key": True,
            "fields": {
                "openai_base_url": "https://api.openai.com/v1",
                "openai_model": "whisper-1",
            },
        },
        {
            "id": "groq",
            "name": "Groq Whisper",
            "provider": "groq",
            "requires_key": True,
            "fields": {
                "groq_model": "whisper-large-v3-turbo",
            },
        },
        {
            "id": "deepgram",
            "name": "Deepgram",
            "provider": "deepgram",
            "requires_key": True,
            "fields": {
                "deepgram_model": "nova-2",
            },
        },
        {
            "id": "whisper_cpp",
            "name": "Whisper.cpp (local offline)",
            "provider": "local_whisper",
            "requires_key": False,
            "fields": {
                "local_backend": "whisper_cpp",
                "local_model": "small",
                "local_command": "",
            },
        },
        {
            "id": "faster_whisper",
            "name": "Faster-Whisper (local offline)",
            "provider": "local_whisper",
            "requires_key": False,
            "fields": {
                "local_backend": "faster_whisper",
                "local_model": "small",
            },
        },
        {
            "id": "local_whisper_http",
            "name": "Servidor Whisper local (HTTP)",
            "provider": "local_whisper",
            "requires_key": False,
            "fields": {
                "local_backend": "http",
                "local_base_url": "http://127.0.0.1:8080/v1",
                "local_model": "small",
            },
        },
        {
            "id": "none",
            "name": "Sem transcrição (só gravar áudio)",
            "provider": "none",
            "requires_key": False,
            "fields": {},
        },
    ],
    "llm": [
        {
            "id": "openai",
            "name": "OpenAI",
            "provider": "openai_compatible",
            "requires_key": True,
            "fields": {
                "openai_base_url": "https://api.openai.com/v1",
                "openai_model": "gpt-4o-mini",
            },
        },
        {
            "id": "openrouter",
            "name": "OpenRouter",
            "provider": "openai_compatible",
            "requires_key": True,
            "fields": {
                "openai_base_url": "https://openrouter.ai/api/v1",
                "openai_model": "anthropic/claude-sonnet-4",
            },
        },
        {
            "id": "ollama",
            "name": "Ollama (local)",
            "provider": "openai_compatible",
            "requires_key": False,
            "fields": {
                "openai_base_url": "http://127.0.0.1:11434/v1",
                "openai_model": "llama3.2",
            },
        },
        {
            "id": "lm_studio",
            "name": "LM Studio (local)",
            "provider": "openai_compatible",
            "requires_key": False,
            "fields": {
                "openai_base_url": "http://127.0.0.1:1234/v1",
                "openai_model": "local-model",
            },
        },
        {
            "id": "anthropic",
            "name": "Anthropic Claude",
            "provider": "anthropic",
            "requires_key": True,
            "fields": {
                "anthropic_base_url": "https://api.anthropic.com",
                "anthropic_model": "claude-sonnet-4-20250514",
            },
        },
        {
            "id": "groq",
            "name": "Groq",
            "provider": "groq",
            "requires_key": True,
            "fields": {
                "model": "openai/gpt-oss-120b",
            },
        },
        {
            "id": "none",
            "name": "Sem resumo LLM (só transcrição)",
            "provider": "none",
            "requires_key": False,
            "fields": {},
        },
    ],
}


class SettingsError(ValueError):
    """Erro de validação nas configurações."""


def _validate_url(value: Any, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise SettingsError(f"{label} deve ser texto.")
    if any(c in value for c in "\r\n\x00"):
        raise SettingsError(f"{label} contém caracteres inválidos.")
    clean = value.strip()
    if not clean:
        if allow_empty:
            return ""
        raise SettingsError(f"{label} não pode ficar vazia.")
    parsed = urllib.parse.urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise SettingsError(f"{label} inválida: use http:// ou https://.")
    if parsed.username is not None or parsed.password is not None:
        raise SettingsError(f"{label} não pode conter credenciais embutidas na URL.")
    return clean.rstrip("/")


def _validate_text_field(value: Any, field_name: str) -> str:
    if not isinstance(value, str):
        raise SettingsError(f"Campo {field_name} deve ser texto.")
    if any(c in value for c in "\r\n\x00"):
        raise SettingsError(f"Campo {field_name} contém caracteres inválidos.")
    return value.strip()


def _validate_ssh_host(value: Any, label: str, *, allow_empty: bool = False) -> str:
    clean = _validate_text_field(value, label)
    if not clean:
        if allow_empty:
            return ""
        raise SettingsError(f"{label} não informado.")
    if not _SSH_HOST_RE.fullmatch(clean):
        raise SettingsError(f"{label} inválido: use apenas alias ou host SSH seguro.")
    return clean


def _is_official_openai(url: str) -> bool:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower() == "api.openai.com"
    except ValueError:
        return False


def _is_official_anthropic(url: str) -> bool:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower() == "api.anthropic.com"
    except ValueError:
        return False


def _sanitize_error(message: str, secrets: List[str]) -> str:
    return sanitize_secret_text(message, secrets)


def _apply_secret(target: Dict[str, Any], incoming: Dict[str, Any], field: str) -> None:
    clear_flag = incoming.get(f"clear_{field}")
    if clear_flag is True:
        target[field] = ""
        return
    if field in incoming:
        val = incoming.get(field)
        if val is None:
            return
        if not isinstance(val, str):
            raise SettingsError(f"Campo {field} deve ser texto.")
        if any(c in val for c in "\r\n\x00"):
            raise SettingsError(f"Campo {field} contém caracteres inválidos.")
        stripped = val.strip()
        if stripped:
            target[field] = stripped


def _read_disk_config() -> tuple[Dict[str, Any], bool]:
    cfg_file = get_config_file()
    if not cfg_file.exists():
        return {}, False
    raw = read_private_json(cfg_file)
    if isinstance(raw, dict):
        return raw, True
    return {}, True


def _effective_transcription_provider(t_cfg: Dict[str, Any], raw_t: Dict[str, Any]) -> str:
    if "provider" in raw_t and str(raw_t.get("provider") or "").strip():
        return str(raw_t.get("provider") or "").strip().lower()
    if str(raw_t.get("vps_ssh_host") or "").strip():
        return "vps_ssh"
    return "none"


def _effective_llm_provider(l_cfg: Dict[str, Any], raw_l: Dict[str, Any]) -> str:
    if "provider" in raw_l and str(raw_l.get("provider") or "").strip():
        return str(raw_l.get("provider") or "").strip().lower()
    return "none"


def _transcription_ready(t_cfg: Dict[str, Any], config_exists: bool, raw_t: Optional[Dict[str, Any]] = None) -> bool:
    if not config_exists:
        return False
    provider = _effective_transcription_provider(t_cfg, raw_t or {})
    if provider == "none":
        return False
    if provider == "mock":
        return True
    if provider == "groq":
        key = str(t_cfg.get("groq_api_key") or os.environ.get("GROQ_API_KEY", "")).strip()
        return bool(key)
    if provider == "deepgram":
        key = str(t_cfg.get("deepgram_api_key") or os.environ.get("DEEPGRAM_API_KEY", "")).strip()
        return bool(key)
    if provider == "openai_compatible":
        base_url = str(t_cfg.get("openai_base_url") or "").strip()
        if not base_url:
            return False
        try:
            _validate_url(base_url, "URL")
        except SettingsError:
            return False
        if _is_official_openai(base_url):
            return bool(str(t_cfg.get("openai_api_key") or os.environ.get("OPENAI_API_KEY", "")).strip())
        return True
    if provider == "local_whisper":
        backend = str(t_cfg.get("local_backend") or "whisper_cpp").strip().lower()
        if backend == "http":
            try:
                _validate_url(str(t_cfg.get("local_base_url") or ""), "URL")
                return True
            except SettingsError:
                return False
        return backend in ("whisper_cpp", "faster_whisper") and bool(str(t_cfg.get("local_model") or "").strip())
    if provider == "vps_ssh":
        return bool(str(t_cfg.get("vps_ssh_host") or "").strip())
    if provider == "vps":
        return bool(str(t_cfg.get("vps_endpoint") or "").strip())
    return False


def _llm_ready(l_cfg: Dict[str, Any], config_exists: bool, raw_l: Optional[Dict[str, Any]] = None) -> bool:
    if not config_exists:
        return False
    provider = _effective_llm_provider(l_cfg, raw_l or {})
    if provider == "none":
        return False
    if provider == "groq":
        return bool(str(l_cfg.get("api_key") or os.environ.get("GROQ_API_KEY", "")).strip())
    if provider == "anthropic":
        base_url = str(l_cfg.get("anthropic_base_url") or "https://api.anthropic.com").strip()
        key = str(l_cfg.get("anthropic_api_key") or "").strip()
        if not key and _is_official_anthropic(base_url):
            key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        return bool(key)
    if provider == "openai_compatible":
        base_url = str(l_cfg.get("openai_base_url") or "").strip()
        if not base_url:
            return False
        try:
            _validate_url(base_url, "URL")
        except SettingsError:
            return False
        if _is_official_openai(base_url):
            return bool(str(l_cfg.get("openai_api_key") or os.environ.get("OPENAI_API_KEY", "")).strip())
        return True
    if provider == "hermes_ssh":
        return bool(str(l_cfg.get("hermes_ssh_host") or "").strip())
    if provider == "openclaw_ssh":
        return bool(str(l_cfg.get("openclaw_ssh_host") or "").strip())
    return False


def setup_summary(
    cfg: Optional[Dict[str, Any]] = None,
    config_exists: Optional[bool] = None,
    raw_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Resumo leve do estado de configuração inicial (seguro para `castanha status --json`)."""
    if raw_cfg is None or config_exists is None:
        disk_raw, disk_exists = _read_disk_config()
        if raw_cfg is None:
            raw_cfg = disk_raw
        if config_exists is None:
            config_exists = disk_exists
    if cfg is None:
        cfg = load_config()
    t_cfg = cfg.get("transcription") if isinstance(cfg.get("transcription"), dict) else {}
    l_cfg = cfg.get("llm") if isinstance(cfg.get("llm"), dict) else {}
    raw_t = raw_cfg.get("transcription") if isinstance(raw_cfg.get("transcription"), dict) else {}
    raw_l = raw_cfg.get("llm") if isinstance(raw_cfg.get("llm"), dict) else {}
    t_ready = _transcription_ready(t_cfg, bool(config_exists), raw_t=raw_t)
    l_ready = _llm_ready(l_cfg, bool(config_exists), raw_l=raw_l)
    return {
        "transcription_ready": t_ready,
        "llm_ready": l_ready,
        "needs_setup": (not config_exists) or (not t_ready),
        "config_exists": bool(config_exists),
    }


def get_settings() -> Dict[str, Any]:
    """Devolve as configurações atuais mascaradas e os presets da comunidade."""
    raw_cfg, config_exists = _read_disk_config()
    cfg = load_config()
    t_cfg = cfg.get("transcription") or {}
    l_cfg = cfg.get("llm") or {}
    z_cfg = cfg.get("zinom") or {}
    raw_t = raw_cfg.get("transcription") if isinstance(raw_cfg.get("transcription"), dict) else {}
    raw_l = raw_cfg.get("llm") if isinstance(raw_cfg.get("llm"), dict) else {}
    raw_z = raw_cfg.get("zinom") if isinstance(raw_cfg.get("zinom"), dict) else {}
    cal_z = (cfg.get("calendar") or {}).get("zinom") or {}
    agents = cfg.get("agents") if isinstance(cfg.get("agents"), list) else []

    if "endpoint" in raw_z:
        zinom_endpoint = str(raw_z.get("endpoint") or "").strip()
    elif bool(z_cfg.get("enabled", False)):
        zinom_endpoint = str(z_cfg.get("endpoint") or "").strip()
    else:
        zinom_endpoint = ""

    return {
        "status": "ok",
        "transcription": {
            "provider": _effective_transcription_provider(t_cfg, raw_t),
            "language": str(t_cfg.get("language") or "auto"),
            "openai_base_url": str(t_cfg.get("openai_base_url") or "https://api.openai.com/v1"),
            "openai_model": str(t_cfg.get("openai_model") or "whisper-1"),
            "has_openai_api_key": bool(str(t_cfg.get("openai_api_key") or "").strip()),
            "groq_model": str(t_cfg.get("groq_model") or "whisper-large-v3-turbo"),
            "has_groq_api_key": bool(str(t_cfg.get("groq_api_key") or "").strip()),
            "deepgram_model": str(t_cfg.get("deepgram_model") or "nova-2"),
            "has_deepgram_api_key": bool(str(t_cfg.get("deepgram_api_key") or "").strip()),
            "local_backend": str(t_cfg.get("local_backend") or "whisper_cpp"),
            "local_command": str(t_cfg.get("local_command") or ""),
            "local_model": str(t_cfg.get("local_model") or "small"),
            "local_base_url": str(t_cfg.get("local_base_url") or "http://127.0.0.1:8080/v1"),
            "local_language": str(t_cfg.get("local_language") or ""),
            "vps_ssh_host": str(t_cfg.get("vps_ssh_host") or ""),
            "vps_endpoint": str(t_cfg.get("vps_endpoint") or ""),
            "has_vps_auth_token": bool(str(t_cfg.get("vps_auth_token") or "").strip()),
            "por_canal": bool(t_cfg.get("por_canal", False)),
        },
        "llm": {
            "provider": _effective_llm_provider(l_cfg, raw_l),
            "openai_base_url": str(l_cfg.get("openai_base_url") or "https://api.openai.com/v1"),
            "openai_model": str(l_cfg.get("openai_model") or "gpt-4o-mini"),
            "has_openai_api_key": bool(str(l_cfg.get("openai_api_key") or "").strip()),
            "anthropic_base_url": str(l_cfg.get("anthropic_base_url") or "https://api.anthropic.com"),
            "anthropic_model": str(l_cfg.get("anthropic_model") or "claude-sonnet-4-20250514"),
            "has_anthropic_api_key": bool(str(l_cfg.get("anthropic_api_key") or "").strip()),
            "model": str(l_cfg.get("model") or "openai/gpt-oss-120b"),
            "has_api_key": bool(str(l_cfg.get("api_key") or "").strip()),
            "fallback_provider": str(l_cfg.get("fallback_provider") or ""),
            "hermes_ssh_host": str(l_cfg.get("hermes_ssh_host") or ""),
            "openclaw_ssh_host": str(l_cfg.get("openclaw_ssh_host") or ""),
        },
        "integrations": {
            "zinom": {
                "enabled": bool(z_cfg.get("enabled", False)),
                "endpoint": zinom_endpoint,
                "has_token": bool(str(z_cfg.get("token") or "").strip() or str(z_cfg.get("token_file") or "").strip()),
                "calendar_zinom_enabled": bool(cal_z.get("enabled", True)),
            },
            "agents_count": len(agents),
        },
        "setup": setup_summary(cfg, config_exists=config_exists, raw_cfg=raw_cfg),
        "presets": copy.deepcopy(COMMUNITY_PRESETS),
    }


def save_settings(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Atualiza seções enviadas preservando integralmente o restante de config.json."""
    if not isinstance(payload, dict):
        raise SettingsError("Payload de configurações deve ser um objeto JSON.")

    disk_cfg, _ = _read_disk_config()
    updated = copy.deepcopy(disk_cfg)

    if "transcription" in payload:
        inc_t = payload["transcription"]
        if not isinstance(inc_t, dict):
            raise SettingsError("Seção 'transcription' deve ser um objeto JSON.")
        cur_t = dict(updated.get("transcription") or {})
        if "provider" in inc_t:
            prov = str(inc_t["provider"] or "").strip().lower()
            if prov not in VALID_TRANSCRIPTION_PROVIDERS:
                raise SettingsError(f"Provedor de transcrição inválido: {prov}")
            cur_t["provider"] = prov
            if prov == "groq":
                rev = cur_t.get("provider_revision", 0)
                if type(rev) is not int or rev <= 0:
                    cur_t["provider_revision"] = 1
                cur_t["fallback_from"] = "vps_ssh"
                cur_t["groq_fallback_mode"] = "manual"

        if "local_backend" in inc_t:
            backend = str(inc_t["local_backend"] or "").strip().lower()
            if backend not in VALID_LOCAL_BACKENDS:
                raise SettingsError(f"Backend local_whisper inválido: {backend}")
            cur_t["local_backend"] = backend

        if "openai_base_url" in inc_t:
            cur_t["openai_base_url"] = _validate_url(inc_t["openai_base_url"], "URL OpenAI-compatible de transcrição")
        if "local_base_url" in inc_t:
            cur_t["local_base_url"] = _validate_url(inc_t["local_base_url"], "URL local_whisper")
        if "vps_endpoint" in inc_t:
            cur_t["vps_endpoint"] = _validate_url(inc_t["vps_endpoint"], "Endpoint VPS", allow_empty=True)

        for str_key in (
            "language",
            "openai_model",
            "groq_model",
            "deepgram_model",
            "local_command",
            "local_model",
            "local_language",
        ):
            if str_key in inc_t and inc_t[str_key] is not None:
                cur_t[str_key] = _validate_text_field(inc_t[str_key], f"transcription.{str_key}")

        if "vps_ssh_host" in inc_t and inc_t["vps_ssh_host"] is not None:
            cur_t["vps_ssh_host"] = _validate_ssh_host(
                inc_t["vps_ssh_host"], "transcription.vps_ssh_host", allow_empty=True
            )

        if "por_canal" in inc_t:
            cur_t["por_canal"] = bool(inc_t["por_canal"])

        for secret_key in ("openai_api_key", "groq_api_key", "deepgram_api_key", "vps_auth_token"):
            _apply_secret(cur_t, inc_t, secret_key)

        updated["transcription"] = cur_t

    if "llm" in payload:
        inc_l = payload["llm"]
        if not isinstance(inc_l, dict):
            raise SettingsError("Seção 'llm' deve ser um objeto JSON.")
        cur_l = dict(updated.get("llm") or {})
        if "provider" in inc_l:
            prov = str(inc_l["provider"] or "").strip().lower()
            if prov not in VALID_LLM_PROVIDERS:
                raise SettingsError(f"Provedor de LLM inválido: {prov}")
            cur_l["provider"] = prov

        if "openai_base_url" in inc_l:
            cur_l["openai_base_url"] = _validate_url(inc_l["openai_base_url"], "URL OpenAI-compatible de LLM")
        if "anthropic_base_url" in inc_l:
            cur_l["anthropic_base_url"] = _validate_url(inc_l["anthropic_base_url"], "URL Anthropic")

        for str_key in ("openai_model", "anthropic_model", "model", "fallback_provider"):
            if str_key in inc_l and inc_l[str_key] is not None:
                cur_l[str_key] = _validate_text_field(inc_l[str_key], f"llm.{str_key}")

        for ssh_key in ("hermes_ssh_host", "openclaw_ssh_host"):
            if ssh_key in inc_l and inc_l[ssh_key] is not None:
                cur_l[ssh_key] = _validate_ssh_host(inc_l[ssh_key], f"llm.{ssh_key}", allow_empty=True)

        for secret_key in ("openai_api_key", "anthropic_api_key", "api_key"):
            _apply_secret(cur_l, inc_l, secret_key)

        updated["llm"] = cur_l

    inc_zinom = None
    if isinstance(payload.get("integrations"), dict) and isinstance(payload["integrations"].get("zinom"), dict):
        inc_zinom = payload["integrations"]["zinom"]
    elif isinstance(payload.get("zinom"), dict):
        inc_zinom = payload["zinom"]

    if inc_zinom is not None:
        cur_z = dict(updated.get("zinom") or {})
        if "enabled" in inc_zinom:
            cur_z["enabled"] = bool(inc_zinom["enabled"])
        if "endpoint" in inc_zinom:
            cur_z["endpoint"] = _validate_url(
                inc_zinom["endpoint"],
                "Endpoint Zinom",
                allow_empty=not bool(cur_z.get("enabled", False)),
            )
        _apply_secret(cur_z, inc_zinom, "token")
        updated["zinom"] = cur_z

        if "calendar_zinom_enabled" in inc_zinom:
            cur_cal = copy.deepcopy(updated.get("calendar") or {})
            cur_cal_z = dict(cur_cal.get("zinom") or {})
            cur_cal_z["enabled"] = bool(inc_zinom["calendar_zinom_enabled"])
            cur_cal["zinom"] = cur_cal_z
            updated["calendar"] = cur_cal

    save_config(updated)
    return get_settings()


def _http_get_models(url: str, headers: Dict[str, str], secrets: List[str]) -> Dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Castanha/0.2.0", **headers},
        method="GET",
    )
    try:
        with urlopen_no_redirect(req, timeout=8) as resp:
            data = read_json_bounded(resp)
    except RedirectRefusedError:
        return {"status": "error", "ok": False, "message": "Redirect HTTP recusado por segurança.", "models": []}
    except urllib.error.HTTPError as e:
        corpo = ""
        try:
            corpo = read_bounded(e, max_bytes=MAX_HTTP_ERROR_BYTES).decode("utf-8", "replace")[:200]
        except Exception:
            pass
        msg = _sanitize_error(f"Conexão recusada (HTTP {e.code}): {corpo}" if corpo else f"Conexão recusada (HTTP {e.code}).", secrets)
        return {"status": "error", "ok": False, "message": msg, "models": []}
    except (OSError, ValueError) as e:
        msg = _sanitize_error(f"Não foi possível conectar: {e}", secrets)
        return {"status": "error", "ok": False, "message": msg, "models": []}

    models: List[str] = []
    items = data.get("data") if isinstance(data, dict) else None
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
                models.append(item["id"].strip())
            if len(models) >= 50:
                break
    return {
        "status": "ok",
        "ok": True,
        "message": f"Conexão verificada ({len(models)} modelos listados)." if models else "Conexão verificada com sucesso.",
        "models": models,
    }


def _models_endpoint(base_url: str) -> str:
    clean = base_url.rstrip("/")
    for suffix in ("/chat/completions", "/audio/transcriptions"):
        if clean.endswith(suffix):
            clean = clean[: -len(suffix)]
    return f"{clean}/models"


def _test_ssh_host(host: str) -> Dict[str, Any]:
    try:
        clean_host = _validate_ssh_host(host, "Host SSH", allow_empty=False)
    except SettingsError as exc:
        return {"status": "error", "ok": False, "message": str(exc), "models": []}
    try:
        res = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "--", clean_host, "true"],
            capture_output=True,
            text=True,
            timeout=8,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return {"status": "error", "ok": False, "message": f"Falha ao conectar via SSH: {exc.__class__.__name__}", "models": []}
    if res.returncode == 0:
        return {"status": "ok", "ok": True, "message": f"SSH acessível em {clean_host}.", "models": []}
    return {"status": "error", "ok": False, "message": f"SSH falhou em {clean_host} (código {res.returncode}).", "models": []}


def test_connection(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Testa conexão de transcrição ou LLM usando rascunho + credenciais salvas sem gravar no disco."""
    if not isinstance(payload, dict):
        return {"status": "error", "ok": False, "message": "Payload inválido.", "models": []}

    target = str(payload.get("target") or "").strip().lower()
    if target not in ("transcription", "llm"):
        return {"status": "error", "ok": False, "message": "Informe target='transcription' ou 'llm'.", "models": []}

    cfg = load_config()
    cur = copy.deepcopy(cfg.get(target) or {})
    draft = payload.get(target) if isinstance(payload.get(target), dict) else {
        k: v for k, v in payload.items() if k != "target"
    }

    # Mescla rascunho em memória, respeitando clear_* e preservando segredo salvo se omitido.
    secret_fields = (
        ("openai_api_key", "groq_api_key", "deepgram_api_key", "vps_auth_token")
        if target == "transcription"
        else ("openai_api_key", "anthropic_api_key", "api_key")
    )
    for k, v in draft.items():
        if k in secret_fields or k.startswith("clear_"):
            continue
        if v is not None:
            if isinstance(v, str) and any(c in v for c in "\r\n\x00"):
                return {"status": "error", "ok": False, "message": f"Campo {k} contém caracteres inválidos.", "models": []}
            cur[k] = v
    try:
        for sk in secret_fields:
            _apply_secret(cur, draft, sk)
    except SettingsError as exc:
        return {"status": "error", "ok": False, "message": str(exc), "models": []}

    secrets = [str(cur.get(sk) or "") for sk in secret_fields if cur.get(sk)]
    provider = str(cur.get("provider") or "").strip().lower()

    if provider == "none":
        return {"status": "ok", "ok": True, "message": "Modo sem modelo selecionado (nenhuma conexão necessária).", "models": []}
    if provider == "mock":
        return {"status": "ok", "ok": True, "message": "Modo simulado ativo.", "models": []}

    if target == "transcription":
        if provider == "groq":
            key = str(cur.get("groq_api_key") or os.environ.get("GROQ_API_KEY", "")).strip()
            if not key:
                return {"status": "error", "ok": False, "message": "Chave da Groq não informada.", "models": []}
            return _http_get_models("https://api.groq.com/openai/v1/models", {"Authorization": f"Bearer {key}"}, [*secrets, key])

        if provider == "openai_compatible":
            try:
                base_url = _validate_url(cur.get("openai_base_url") or "", "URL OpenAI-compatible")
            except SettingsError as exc:
                return {"status": "error", "ok": False, "message": str(exc), "models": []}
            key = str(cur.get("openai_api_key") or "").strip()
            if not key and _is_official_openai(base_url):
                key = os.environ.get("OPENAI_API_KEY", "").strip()
            if not key and _is_official_openai(base_url):
                return {"status": "error", "ok": False, "message": "Chave da OpenAI não informada.", "models": []}
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            return _http_get_models(_models_endpoint(base_url), headers, [*secrets, key])

        if provider == "deepgram":
            key = str(cur.get("deepgram_api_key") or os.environ.get("DEEPGRAM_API_KEY", "")).strip()
            if not key:
                return {"status": "error", "ok": False, "message": "Chave da Deepgram não informada.", "models": []}
            req = urllib.request.Request(
                "https://api.deepgram.com/v1/projects",
                headers={"Authorization": f"Token {key}", "User-Agent": "Castanha/0.2.0"},
                method="GET",
            )
            try:
                with urlopen_no_redirect(req, timeout=8) as resp:
                    read_json_bounded(resp)
                return {"status": "ok", "ok": True, "message": "Conexão com Deepgram verificada.", "models": []}
            except RedirectRefusedError:
                return {"status": "error", "ok": False, "message": "Redirect HTTP recusado por segurança.", "models": []}
            except urllib.error.HTTPError as e:
                return {"status": "error", "ok": False, "message": f"Deepgram recusou a conexão (HTTP {e.code}).", "models": []}
            except (OSError, ValueError) as e:
                return {"status": "error", "ok": False, "message": _sanitize_error(f"Erro ao conectar na Deepgram: {e}", [*secrets, key]), "models": []}

        if provider == "local_whisper":
            backend = str(cur.get("local_backend") or "whisper_cpp").strip().lower()
            model = str(cur.get("local_model") or "small").strip()
            if backend == "http":
                try:
                    base_url = _validate_url(cur.get("local_base_url") or "", "URL local_whisper")
                except SettingsError as exc:
                    return {"status": "error", "ok": False, "message": str(exc), "models": []}
                return _http_get_models(_models_endpoint(base_url), {}, secrets)
            if backend == "faster_whisper":
                if importlib.util.find_spec("faster_whisper") is None:
                    return {
                        "status": "error",
                        "ok": False,
                        "message": "Pacote Python faster-whisper não encontrado (instale com pip install faster-whisper).",
                        "models": [],
                    }
                return {"status": "ok", "ok": True, "message": f"faster-whisper disponível (modelo: {model}).", "models": [model] if model else []}
            if backend == "whisper_cpp":
                command = str(cur.get("local_command") or "").strip()
                exe = ""
                if command:
                    try:
                        parts = shlex.split(command)
                    except ValueError as exc:
                        return {"status": "error", "ok": False, "message": f"Comando local inválido: {exc}", "models": []}
                    exe = parts[0] if parts else ""
                    found = shutil.which(exe) or (exe if Path(exe).is_file() else None)
                else:
                    found = shutil.which("whisper-cli") or shutil.which("whisper-cpp")
                if not found:
                    return {
                        "status": "error",
                        "ok": False,
                        "message": "Binário whisper-cli/whisper-cpp não encontrado no PATH.",
                        "models": [],
                    }
                if ("/" in model or model.endswith(".bin")) and not Path(model).expanduser().is_file():
                    return {
                        "status": "error",
                        "ok": False,
                        "message": f"Arquivo de modelo não encontrado: {model}",
                        "models": [],
                    }
                return {"status": "ok", "ok": True, "message": f"whisper.cpp disponível ({Path(found).name}).", "models": [model] if model else []}
            return {"status": "error", "ok": False, "message": f"Backend local_whisper inválido: {backend}", "models": []}

        if provider == "vps_ssh":
            return _test_ssh_host(str(cur.get("vps_ssh_host") or ""))

        if provider == "vps":
            try:
                endpoint = _validate_url(cur.get("vps_endpoint") or "", "Endpoint VPS")
            except SettingsError as exc:
                return {"status": "error", "ok": False, "message": str(exc), "models": []}
            return {"status": "ok", "ok": True, "message": f"Endpoint configurado: {endpoint}", "models": []}

        return {"status": "error", "ok": False, "message": f"Provedor de transcrição inválido: {provider}", "models": []}

    # target == "llm"
    if provider == "groq":
        key = str(cur.get("api_key") or os.environ.get("GROQ_API_KEY", "")).strip()
        if not key:
            return {"status": "error", "ok": False, "message": "Chave da Groq não informada.", "models": []}
        return _http_get_models("https://api.groq.com/openai/v1/models", {"Authorization": f"Bearer {key}"}, [*secrets, key])

    if provider == "openai_compatible":
        try:
            base_url = _validate_url(cur.get("openai_base_url") or "", "URL OpenAI-compatible")
        except SettingsError as exc:
            return {"status": "error", "ok": False, "message": str(exc), "models": []}
        key = str(cur.get("openai_api_key") or "").strip()
        if not key and _is_official_openai(base_url):
            key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not key and _is_official_openai(base_url):
            return {"status": "error", "ok": False, "message": "Chave da OpenAI não informada.", "models": []}
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        return _http_get_models(_models_endpoint(base_url), headers, [*secrets, key])

    if provider == "anthropic":
        try:
            base_url = _validate_url(cur.get("anthropic_base_url") or "https://api.anthropic.com", "URL Anthropic")
        except SettingsError as exc:
            return {"status": "error", "ok": False, "message": str(exc), "models": []}
        key = str(cur.get("anthropic_api_key") or "").strip()
        if not key and _is_official_anthropic(base_url):
            key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        if not key:
            return {"status": "error", "ok": False, "message": "Chave da Anthropic não informada.", "models": []}
        url = base_url if base_url.endswith("/v1/models") else f"{base_url}/v1/models"
        return _http_get_models(
            url,
            {"x-api-key": key, "anthropic-version": "2023-06-01"},
            [*secrets, key],
        )

    if provider == "hermes_ssh":
        return _test_ssh_host(str(cur.get("hermes_ssh_host") or ""))

    if provider == "openclaw_ssh":
        return _test_ssh_host(str(cur.get("openclaw_ssh_host") or ""))

    return {"status": "error", "ok": False, "message": f"Provedor de LLM inválido: {provider}", "models": []}
