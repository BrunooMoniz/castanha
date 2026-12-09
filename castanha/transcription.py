"""Provedores de transcrição para o Castanha (Groq, Deepgram, Local Whisper, VPS Webhook)."""

import json
import hashlib
import http.client
import shlex
import shutil
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional
from castanha.config import load_config
from castanha.secure_io import (
    MAX_HTTP_ERROR_BYTES,
    RedirectRefusedError,
    read_bounded,
    read_json_bounded,
    sanitize_secret_text,
    urlopen_no_redirect,
)


def _validate_http_url(url: str, label: str = "URL") -> str:
    """Aceita somente URL http:// ou https:// com host explícito, sem credenciais embutidas nem caracteres de controle."""
    if not isinstance(url, str):
        raise ValueError(f"{label} inválida: use http:// ou https://")
    clean = url.strip()
    if not clean or any(c in clean for c in "\r\n\x00"):
        raise ValueError(f"{label} inválida: use http:// ou https://")
    parsed = urllib.parse.urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise ValueError(f"{label} inválida: use http:// ou https://")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"{label} não pode conter credenciais embutidas na URL")
    return clean.rstrip("/")


def _is_official_openai(base_url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(base_url).hostname or "").lower()
    except ValueError:
        return False
    return host == "api.openai.com"


def _parse_whisper_cpp_ts(ts: Any) -> float:
    """Converte 'HH:MM:SS,mmm' ou 'HH:MM:SS.mmm' para segundos."""
    if not isinstance(ts, str):
        return 0.0
    text = ts.strip().replace(",", ".")
    parts = text.split(":")
    if len(parts) != 3:
        return 0.0
    try:
        return round(int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2]), 2)
    except ValueError:
        return 0.0

@dataclass
class Utterance:
    speaker: str
    text: str
    start: float
    end: float

@dataclass
class TranscriptionResult:
    text: str
    utterances: List[Utterance]
    provider: str
    raw_response: Dict[str, Any]

# O tipo declarado tem que casar com o arquivo. O canal separado vai em FLAC, e
# anunciar tudo como audio/ogg entregaria FLAC rotulado de Ogg para a Groq.
AUDIO_MIME = {
    ".flac": "audio/flac", ".ogg": "audio/ogg", ".opus": "audio/ogg",
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".webm": "audio/webm",
}


def audio_mime(path: Path) -> str:
    """Desconhecido continua como audio/ogg: é o que a captura sempre gerou."""
    return AUDIO_MIME.get(path.suffix.lower(), "audio/ogg")


def build_multipart_form(fields: Dict[str, str], files: Dict[str, tuple]) -> tuple[bytes, str]:
    boundary = f"----CastanhaBoundary{uuid.uuid4().hex}"
    body = bytearray()
    for name, val in fields.items():
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        body.extend(f"{val}\r\n".encode("utf-8"))
    for name, (filename, data, content_type) in files.items():
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'.encode("utf-8"))
        body.extend(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
        body.extend(data)
        body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode("utf-8"))
    return bytes(body), f"multipart/form-data; boundary={boundary}"

class BaseTranscriber:
    def transcribe(self, audio_path: Path, mode: str = "dual") -> TranscriptionResult:
        raise NotImplementedError

# A Groq recusa arquivo acima de 25 MB no plano gratuito (100 MB no pago). Em
# 05/09/2026 uma reunião de 2h13 deu 65 MB, a Groq derrubou a conexão ("Broken
# pipe") e a gravação ficou sem transcrição. Acima deste teto o áudio vai em
# fatias; abaixo dele vai inteiro, porque cada emenda custa contexto.
GROQ_MAX_FILE_BYTES = 20 * 1024 * 1024
DEFAULT_CHUNK_DURATION_SEC = 600        # 10 minutos por fatia (~5 MB a 64 kbps)
GROQ_ATTEMPTS_PER_CHUNK = 3
# O Retry-After da Groq pode ser de minutos (janela de áudio por hora). Vale
# esperar até 15 min por vez, mas nunca mais de 30 min somados: além disso a
# VPS ou o "tentar de novo" do painel resolvem melhor do que uma tela presa.
GROQ_MAX_WAIT_SEC = 900.0
GROQ_MAX_TOTAL_WAIT_SEC = 1800.0
# Resto de áudio menor que isto se junta à fatia anterior: fatia quase vazia
# volta 400 da Groq e derrubava a reunião inteira para a VPS.
MIN_CHUNK_TAIL_SEC = 5.0
# A VPS transcreve em CPU: 2,5x a duração, entre 30 min e 3 h. Passado isso a
# resposta certa é falhar, e o "tentar de novo" do painel resolve depois.
VPS_MIN_TIMEOUT_SEC = 1800
VPS_MAX_TIMEOUT_SEC = 3 * 3600


def _vps_upload_timeout(size_bytes: int) -> int:
    """Até 30 min, com margem para links de 256 KiB/s e 15 s de conexão."""
    return min(1800, max(30, 15 + (size_bytes + 262143) // 262144))


def _retry_after_seconds(err: Any) -> Optional[float]:
    """O Retry-After do 429 da Groq, em segundos, quando vier."""
    try:
        valor = err.headers.get("Retry-After") if getattr(err, "headers", None) else None
        return float(valor) if valor else None
    except (TypeError, ValueError):
        return None

def chunk_audio(audio_path: Path, chunk_sec: int = DEFAULT_CHUNK_DURATION_SEC) -> List[tuple[Path, float]]:
    """Divide um arquivo de áudio longo em segmentos temporários (caminho_chunk, offset_segundos)."""
    import tempfile
    from castanha.audio import probe_duration_seconds

    size = audio_path.stat().st_size if audio_path.exists() else 0
    duration = probe_duration_seconds(audio_path)

    # Se o arquivo for menor que o limite de bytes e menor que o chunk, não divide
    if size <= GROQ_MAX_FILE_BYTES and (duration is None or duration <= chunk_sec):
        return [(audio_path, 0.0)]

    temp_dir = Path(tempfile.mkdtemp(prefix="castanha_chunks_"))
    try:
        return _fatiar(audio_path, chunk_sec, duration, temp_dir)
    except Exception:
        import shutil
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def _fatiar(audio_path: Path, chunk_sec: int, duration: Optional[float], temp_dir: Path) -> List[tuple[Path, float]]:
    from castanha.audio import probe_duration_seconds

    chunks: List[tuple[Path, float]] = []

    if duration is not None and duration > 0:
        num_chunks = max(1, int(duration // chunk_sec) + (1 if (duration % chunk_sec) > 0 else 0))
        resto = duration - (num_chunks - 1) * chunk_sec
        if num_chunks > 1 and resto < MIN_CHUNK_TAIL_SEC:
            num_chunks -= 1
        for i in range(num_chunks):
            start = i * chunk_sec
            # A última fatia vai até o fim, inclusive o resto pequeno.
            dur = (duration - start) if i == num_chunks - 1 else chunk_sec
            out_file = temp_dir / f"chunk_{i:03d}.ogg"
            res = subprocess.run(
                ["ffmpeg", "-y", "-ss", str(start), "-t", str(dur), "-i", str(audio_path), "-c", "copy", str(out_file)],
                capture_output=True
            )
            # Se cópia direta falhar, recodifica em opus 64k
            if res.returncode != 0 or not out_file.exists() or out_file.stat().st_size == 0:
                subprocess.run(
                    ["ffmpeg", "-y", "-ss", str(start), "-t", str(dur), "-i", str(audio_path), "-c:a", "libopus", "-b:a", "64k", str(out_file)],
                    capture_output=True, check=True
                )
            chunks.append((out_file, float(start)))
    else:
        # Duração desconhecida: usa segment do ffmpeg
        pattern = str(temp_dir / "chunk_%03d.ogg")
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(audio_path), "-f", "segment", "-segment_time", str(chunk_sec), "-c", "copy", pattern],
            capture_output=True, check=True
        )
        chunk_files = sorted(temp_dir.glob("chunk_*.ogg"))
        cur_offset = 0.0
        for cf in chunk_files:
            cf_dur = probe_duration_seconds(cf) or float(chunk_sec)
            chunks.append((cf, cur_offset))
            cur_offset += cf_dur

    return chunks

class GroqTranscriber(BaseTranscriber):
    def __init__(self, api_key: str, model: str = "whisper-large-v3-turbo"):
        self.api_key = api_key
        self.model = model
        # Quanto já se esperou por Retry-After nesta transcrição.
        self._esperado = 0.0

    def _request_groq(self, file_path: Path) -> Dict[str, Any]:
        url = "https://api.groq.com/openai/v1/audio/transcriptions"
        with open(file_path, "rb") as f:
            audio_bytes = f.read()

        fields = {
            "model": self.model,
            "response_format": "verbose_json",
        }
        cfg_lang = getattr(self, "language", None) or load_config().get("transcription", {}).get("language", "auto")
        if cfg_lang and cfg_lang != "auto":
            fields["language"] = cfg_lang

        files = {
            "file": (file_path.name, audio_bytes, audio_mime(file_path))
        }

        body, content_type = build_multipart_form(fields, files)
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": content_type,
                "User-Agent": "Castanha-Omarchy/0.1.0",
            },
            method="POST",
        )

        with urlopen_no_redirect(req, timeout=180) as resp:
            # Corpo limitado antes do parse: um endpoint que responde um stream
            # sem fim consumiria memória até derrubar o processo.
            return read_json_bounded(resp)

    def _request_groq_with_retry(self, file_path: Path, attempts: int = GROQ_ATTEMPTS_PER_CHUNK) -> Dict[str, Any]:
        """Uma fatia, com nova tentativa em erro transitório (429, 5xx, rede).

        Sem isto, um único 429 no meio de catorze fatias mandava a reunião
        inteira para a VPS, que leva horas.
        """
        import http.client
        import time as _time
        import urllib.error

        ultimo: Optional[Exception] = None
        for tentativa in range(1, attempts + 1):
            espera = float(2 ** tentativa)
            try:
                return self._request_groq(file_path)
            except urllib.error.HTTPError as e:
                corpo = ""
                try:
                    corpo = read_bounded(e, max_bytes=MAX_HTTP_ERROR_BYTES).decode("utf-8", "replace")[:300]
                except Exception:
                    pass
                corpo = sanitize_secret_text(corpo, [self.api_key])
                if e.code in (408, 429) or e.code >= 500:
                    ultimo = RuntimeError(f"Groq HTTP {e.code}: {corpo}")
                    pedido = _retry_after_seconds(e)
                    if pedido and pedido > GROQ_MAX_WAIT_SEC:
                        # Dormir 15 min para tentar antes da hora não adianta.
                        raise RuntimeError(
                            f"Groq pediu para esperar {int(pedido // 60)} min, mais do que o Castanha aceita ({corpo})"
                        ) from e
                    espera = pedido or espera
                else:
                    # 400, 401, 413: repetir não muda nada.
                    raise RuntimeError(f"Groq recusou o áudio (HTTP {e.code}): {corpo}") from e
            except RedirectRefusedError as e:
                raise RuntimeError(str(e)) from e
            except (OSError, http.client.HTTPException, ValueError) as e:
                # URLError, timeout de socket, conexão derrubada, resposta
                # truncada (IncompleteRead) ou JSON pela metade.
                ultimo = RuntimeError(sanitize_secret_text(e, [self.api_key]))
            if tentativa < attempts:
                espera = min(espera, GROQ_MAX_WAIT_SEC)
                if self._esperado + espera > GROQ_MAX_TOTAL_WAIT_SEC:
                    raise RuntimeError(
                        f"Groq pediu para esperar mais do que os {int(GROQ_MAX_TOTAL_WAIT_SEC // 60)} min "
                        f"que o Castanha aceita ({ultimo})"
                    )
                self._esperado += espera
                _time.sleep(espera)
        raise RuntimeError(f"Groq falhou em {attempts} tentativas: {ultimo}")

    @staticmethod
    def _registrar_consumo(total_duration: float, utterances: List[Utterance]) -> None:
        try:
            from castanha.budget import BudgetManager
            if not total_duration and utterances:
                total_duration = utterances[-1].end
            if total_duration > 0:
                BudgetManager().record_usage(total_duration)
        except Exception:
            pass

    def transcribe(self, audio_path: Path, mode: str = "dual") -> TranscriptionResult:
        if not self.api_key:
            raise ValueError("GROQ_API_KEY não configurada no Castanha.")

        # Só fatia quem precisa: reunião curta vai inteira.
        size = audio_path.stat().st_size if audio_path.exists() else 0
        if size > GROQ_MAX_FILE_BYTES:
            chunks = chunk_audio(audio_path, chunk_sec=DEFAULT_CHUNK_DURATION_SEC)
        else:
            chunks = [(audio_path, 0.0)]

        temp_dirs_to_clean = {c_path.parent for c_path, _ in chunks if c_path != audio_path}

        all_utterances: List[Utterance] = []
        full_text_parts: List[str] = []
        raw_responses: List[Dict[str, Any]] = []
        total_duration = 0.0
        self._esperado = 0.0

        # Se uma fatia falhar de vez, a exceção sobe: quem decide o fallback
        # para a VPS é o engine, e decide UMA vez. Em 05/09 o fallback morava
        # aqui e lá, e a mesma reunião subiu duas vezes para a VPS.
        try:
            for chunk_file, offset_sec in chunks:
                data = self._request_groq_with_retry(chunk_file)
                # Texto vazio explícito é uma resposta válida sem fala. Payload
                # ausente/malformado não pode sumir da concatenação e dar done.
                if not isinstance(data, dict) or not isinstance(data.get("text"), str):
                    raise ValueError("Resposta Groq sem texto válido; gravação preservada para retry")
                raw_responses.append(data)

                txt = (data.get("text") or "").strip()
                if txt:
                    full_text_parts.append(txt)

                for seg in data.get("segments", []) or []:
                    all_utterances.append(Utterance(
                        speaker="Falante",
                        text=(seg.get("text") or "").strip(),
                        start=round(offset_sec + float(seg.get("start", 0.0) or 0.0), 2),
                        end=round(offset_sec + float(seg.get("end", 0.0) or 0.0), 2),
                    ))

                dur = data.get("duration") or 0.0
                seg_list = data.get("segments", []) or []
                if not dur and seg_list:
                    dur = seg_list[-1].get("end", 0.0) or 0.0
                total_duration += float(dur)
        finally:
            import shutil
            for t_dir in temp_dirs_to_clean:
                shutil.rmtree(t_dir, ignore_errors=True)
            # A Groq cobra as fatias que transcreveu mesmo que a seguinte falhe.
            self._registrar_consumo(total_duration, all_utterances)

        full_text = " ".join(full_text_parts)
        return TranscriptionResult(
            text=full_text,
            utterances=all_utterances,
            provider="groq",
            raw_response=raw_responses[0] if len(raw_responses) == 1 else {"chunks": raw_responses},
        )

class DeepgramTranscriber(BaseTranscriber):
    def __init__(self, api_key: str, model: str = "nova-2"):
        self.api_key = api_key
        self.model = model

    def transcribe(self, audio_path: Path, mode: str = "dual") -> TranscriptionResult:
        if not self.api_key:
            raise ValueError("DEEPGRAM_API_KEY não configurada no Castanha.")

        # Se for dual, usa multichannel=true (canal 0 = você, canal 1 = outros)
        is_multichannel = "true" if mode == "dual" else "false"
        url = (
            f"https://api.deepgram.com/v1/listen?model={self.model}"
            f"&language=pt-BR&punctuate=true&diarize=true&multichannel={is_multichannel}"
        )

        with open(audio_path, "rb") as f:
            audio_bytes = f.read()

        req = urllib.request.Request(
            url,
            data=audio_bytes,
            headers={
                "Authorization": f"Token {self.api_key}",
                "Content-Type": "audio/ogg",
                "User-Agent": "Castanha-Omarchy/0.1.0",
            },
            method="POST",
        )

        with urlopen_no_redirect(req, timeout=120) as resp:
            # Idem Groq: teto do lado de quem lê, sem confiar no Content-Length.
            data = read_json_bounded(resp)

        # Extrai canais e falas
        results = data.get("results", {})
        channels = results.get("channels", [])
        utterances: List[Utterance] = []
        full_text_parts = []

        for ch_idx, ch in enumerate(channels):
            speaker_label = "Você" if (mode == "dual" and ch_idx == 0) else "Participante"
            alt = ch.get("alternatives", [{}])[0]
            transcript = alt.get("transcript", "")
            if transcript:
                full_text_parts.append(f"{speaker_label}: {transcript}")
            for word_or_seg in alt.get("paragraphs", {}).get("paragraphs", []):
                for sent in word_or_seg.get("sentences", []):
                    utterances.append(Utterance(
                        speaker=speaker_label,
                        text=sent.get("text", ""),
                        start=sent.get("start", 0.0),
                        end=sent.get("end", 0.0),
                    ))

        full_text = "\n\n".join(full_text_parts) or results.get("channels", [{}])[0].get("alternatives", [{}])[0].get("transcript", "")

        return TranscriptionResult(
            text=full_text,
            utterances=utterances,
            provider="deepgram",
            raw_response=data,
        )


class OpenAICompatibleTranscriber(BaseTranscriber):
    """Transcritor compatível com a API /audio/transcriptions (OpenAI, servidores locais, etc.)."""

    def __init__(self, base_url: str, api_key: str = "", model: str = "whisper-1", language: str = "auto"):
        self.base_url = _validate_http_url(base_url, "URL de transcrição")
        self.api_key = str(api_key or "")
        self.model = str(model or "whisper-1").strip() or "whisper-1"
        self.language = str(language or "auto").strip() or "auto"
        self._esperado = 0.0

    def _endpoint(self) -> str:
        if self.base_url.endswith("/audio/transcriptions"):
            return self.base_url
        return f"{self.base_url}/audio/transcriptions"

    def _request(self, file_path: Path, response_format: str = "verbose_json") -> Dict[str, Any]:
        with open(file_path, "rb") as f:
            audio_bytes = f.read()

        fields: Dict[str, str] = {
            "model": self.model,
            "response_format": response_format,
        }
        if self.language and self.language != "auto":
            fields["language"] = self.language

        files = {"file": (file_path.name, audio_bytes, audio_mime(file_path))}
        body, content_type = build_multipart_form(fields, files)
        headers = {
            "Content-Type": content_type,
            "User-Agent": "Castanha/0.2.0",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        req = urllib.request.Request(
            self._endpoint(),
            data=body,
            headers=headers,
            method="POST",
        )
        with urlopen_no_redirect(req, timeout=180) as resp:
            return read_json_bounded(resp)

    def _request_with_retry(self, file_path: Path, attempts: int = GROQ_ATTEMPTS_PER_CHUNK) -> Dict[str, Any]:
        ultimo: Optional[Exception] = None
        response_format = "verbose_json"
        for tentativa in range(1, attempts + 1):
            espera = float(2 ** tentativa)
            try:
                return self._request(file_path, response_format=response_format)
            except RedirectRefusedError as e:
                raise RuntimeError("Servidor de transcrição tentou redirecionar a requisição; bloqueado por segurança.") from e
            except urllib.error.HTTPError as e:
                corpo = ""
                try:
                    corpo = read_bounded(e, max_bytes=MAX_HTTP_ERROR_BYTES).decode("utf-8", "replace")[:300]
                except Exception:
                    pass
                corpo_seguro = sanitize_secret_text(corpo, [self.api_key])
                if e.code == 400 and response_format == "verbose_json" and (
                    "response_format" in corpo.lower() or "verbose_json" in corpo.lower()
                ):
                    response_format = "json"
                    try:
                        return self._request(file_path, response_format=response_format)
                    except RedirectRefusedError as e2:
                        raise RuntimeError("Servidor de transcrição tentou redirecionar a requisição; bloqueado por segurança.") from e2
                    except urllib.error.HTTPError as e2:
                        corpo2 = ""
                        try:
                            corpo2 = read_bounded(e2, max_bytes=MAX_HTTP_ERROR_BYTES).decode("utf-8", "replace")[:300]
                        except Exception:
                            pass
                        corpo2_seguro = sanitize_secret_text(corpo2, [self.api_key])
                        raise RuntimeError(f"Servidor de transcrição recusou o áudio (HTTP {e2.code}): {corpo2_seguro}") from e2
                if e.code in (408, 429) or e.code >= 500:
                    ultimo = RuntimeError(f"Servidor de transcrição HTTP {e.code}: {corpo_seguro}")
                    pedido = _retry_after_seconds(e)
                    if pedido and pedido > GROQ_MAX_WAIT_SEC:
                        raise RuntimeError(
                            f"Servidor de transcrição pediu para esperar {int(pedido // 60)} min ({corpo_seguro})"
                        ) from e
                    espera = pedido or espera
                else:
                    raise RuntimeError(f"Servidor de transcrição recusou o áudio (HTTP {e.code}): {corpo_seguro}") from e
            except RedirectRefusedError as e:
                raise RuntimeError(str(e)) from e
            except (OSError, http.client.HTTPException, ValueError) as e:
                ultimo = RuntimeError(sanitize_secret_text(e, [self.api_key]))
            if tentativa < attempts:
                espera = min(espera, GROQ_MAX_WAIT_SEC)
                if self._esperado + espera > GROQ_MAX_TOTAL_WAIT_SEC:
                    raise RuntimeError(f"Tempo limite de espera excedido na transcrição ({ultimo})")
                self._esperado += espera
                time.sleep(espera)
        raise RuntimeError(f"Transcrição falhou em {attempts} tentativas: {ultimo}")

    def transcribe(self, audio_path: Path, mode: str = "dual") -> TranscriptionResult:
        size = audio_path.stat().st_size if audio_path.exists() else 0
        if size > GROQ_MAX_FILE_BYTES:
            chunks = chunk_audio(audio_path, chunk_sec=DEFAULT_CHUNK_DURATION_SEC)
        else:
            chunks = [(audio_path, 0.0)]

        temp_dirs_to_clean = {c_path.parent for c_path, _ in chunks if c_path != audio_path}
        all_utterances: List[Utterance] = []
        full_text_parts: List[str] = []
        raw_responses: List[Dict[str, Any]] = []
        self._esperado = 0.0

        try:
            for chunk_file, offset_sec in chunks:
                data = self._request_with_retry(chunk_file)
                if not isinstance(data, dict) or not isinstance(data.get("text"), str):
                    raise ValueError("Resposta de transcrição sem texto válido; gravação preservada para retry")
                raw_responses.append(data)
                txt = (data.get("text") or "").strip()
                if txt:
                    full_text_parts.append(txt)
                for seg in data.get("segments", []) or []:
                    if not isinstance(seg, dict):
                        continue
                    all_utterances.append(Utterance(
                        speaker="Falante",
                        text=(seg.get("text") or "").strip(),
                        start=round(offset_sec + float(seg.get("start", 0.0) or 0.0), 2),
                        end=round(offset_sec + float(seg.get("end", 0.0) or 0.0), 2),
                    ))
        finally:
            for t_dir in temp_dirs_to_clean:
                shutil.rmtree(t_dir, ignore_errors=True)

        return TranscriptionResult(
            text=" ".join(full_text_parts),
            utterances=all_utterances,
            provider="openai_compatible",
            raw_response=raw_responses[0] if len(raw_responses) == 1 else {"chunks": raw_responses},
        )


class LocalWhisperTranscriber(BaseTranscriber):
    """Transcritor local 100% offline (whisper.cpp, faster-whisper ou servidor HTTP local)."""

    def __init__(
        self,
        backend: str = "whisper_cpp",
        model: str = "small",
        command: str = "",
        base_url: str = "http://127.0.0.1:8080/v1",
        language: str = "auto",
    ):
        self.backend = str(backend or "whisper_cpp").strip().lower()
        self.model = str(model or "small").strip() or "small"
        self.command = str(command or "").strip()
        self.base_url = str(base_url or "http://127.0.0.1:8080/v1").strip()
        self.language = str(language or "auto").strip() or "auto"

    def _resolve_whisper_cpp_cmd(self) -> List[str]:
        if self.command:
            parts = shlex.split(self.command)
            if not parts:
                raise RuntimeError("Comando local_command vazio para whisper.cpp.")
            exe = parts[0]
            if not (shutil.which(exe) or Path(exe).is_file()):
                raise RuntimeError(f"Executável do whisper.cpp não encontrado: {exe}")
            return parts
        found = shutil.which("whisper-cli") or shutil.which("whisper-cpp")
        if not found:
            raise RuntimeError("whisper-cli/whisper-cpp não encontrado no PATH; configure local_command.")
        return [found]

    def _transcribe_whisper_cpp(self, audio_path: Path) -> TranscriptionResult:
        cmd_prefix = self._resolve_whisper_cpp_cmd()
        with tempfile.TemporaryDirectory(prefix="castanha_whisper_") as tmp:
            tmp_dir = Path(tmp)
            wav_path = tmp_dir / "input.wav"
            conv = subprocess.run(
                ["ffmpeg", "-nostdin", "-y", "-i", str(audio_path), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav_path)],
                capture_output=True,
                text=True,
                timeout=600,
            )
            if conv.returncode != 0 or not wav_path.exists():
                raise RuntimeError(f"Falha ao converter áudio para WAV 16 kHz mono: {conv.stderr.strip()[:200]}")

            out_prefix = tmp_dir / "out"
            args = list(cmd_prefix)
            if "-m" not in args and "--model" not in args:
                args.extend(["-m", self.model])
            args.extend(["-f", str(wav_path), "-oj", "-otxt", "-of", str(out_prefix)])
            if self.language and self.language != "auto" and "-l" not in args and "--language" not in args:
                args.extend(["-l", self.language])

            res = subprocess.run(args, capture_output=True, text=True, timeout=3600)
            if res.returncode != 0:
                raise RuntimeError(f"whisper.cpp falhou (código {res.returncode}): {res.stderr.strip()[:300]}")

            json_out = Path(f"{out_prefix}.json")
            txt_out = Path(f"{out_prefix}.txt")
            utterances: List[Utterance] = []
            text_parts: List[str] = []
            raw_data: Dict[str, Any] = {"backend": "whisper_cpp", "model": self.model}

            if json_out.is_file():
                data = json.loads(json_out.read_text(encoding="utf-8"))
                raw_data = data if isinstance(data, dict) else {"backend": "whisper_cpp", "raw": data}
                items = data.get("transcription") if isinstance(data, dict) else None
                if isinstance(items, list):
                    for seg in items:
                        if not isinstance(seg, dict):
                            continue
                        seg_text = str(seg.get("text") or "").strip()
                        if not seg_text:
                            continue
                        offsets = seg.get("offsets") if isinstance(seg.get("offsets"), dict) else {}
                        ts = seg.get("timestamps") if isinstance(seg.get("timestamps"), dict) else {}
                        if "from" in offsets and "to" in offsets:
                            start = round(float(offsets["from"]) / 1000.0, 2)
                            end = round(float(offsets["to"]) / 1000.0, 2)
                        else:
                            start = _parse_whisper_cpp_ts(ts.get("from"))
                            end = _parse_whisper_cpp_ts(ts.get("to"))
                        utterances.append(Utterance(speaker="Falante", text=seg_text, start=start, end=end))
                        text_parts.append(seg_text)
                elif isinstance(data, dict) and isinstance(data.get("segments"), list):
                    for seg in data["segments"]:
                        if not isinstance(seg, dict):
                            continue
                        seg_text = str(seg.get("text") or "").strip()
                        if seg_text:
                            utterances.append(Utterance(
                                speaker="Falante",
                                text=seg_text,
                                start=round(float(seg.get("start", 0.0) or 0.0), 2),
                                end=round(float(seg.get("end", 0.0) or 0.0), 2),
                            ))
                            text_parts.append(seg_text)
                elif isinstance(data, dict) and isinstance(data.get("text"), str):
                    text_parts.append(data["text"].strip())

            if not text_parts and txt_out.is_file():
                txt = txt_out.read_text(encoding="utf-8", errors="replace").strip()
                if txt:
                    text_parts.append(txt)
            if not text_parts and res.stdout.strip():
                text_parts.append(res.stdout.strip())

            return TranscriptionResult(
                text=" ".join(p for p in text_parts if p).strip(),
                utterances=utterances,
                provider="local_whisper",
                raw_response=raw_data,
            )

    def _transcribe_faster_whisper(self, audio_path: Path) -> TranscriptionResult:
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError(
                "Pacote faster-whisper não instalado. Instale com: pip install faster-whisper"
            ) from exc

        model = WhisperModel(self.model, device="cpu", compute_type="int8")
        lang = None if self.language in ("", "auto") else self.language
        segments, _info = model.transcribe(str(audio_path), language=lang)
        utterances: List[Utterance] = []
        parts: List[str] = []
        for seg in segments:
            seg_text = str(getattr(seg, "text", "") or "").strip()
            if not seg_text:
                continue
            start = round(float(getattr(seg, "start", 0.0) or 0.0), 2)
            end = round(float(getattr(seg, "end", 0.0) or 0.0), 2)
            utterances.append(Utterance(speaker="Falante", text=seg_text, start=start, end=end))
            parts.append(seg_text)

        return TranscriptionResult(
            text=" ".join(parts).strip(),
            utterances=utterances,
            provider="local_whisper",
            raw_response={"backend": "faster_whisper", "model": self.model},
        )

    def transcribe(self, audio_path: Path, mode: str = "dual") -> TranscriptionResult:
        if self.backend == "http":
            res = OpenAICompatibleTranscriber(
                base_url=self.base_url,
                api_key="",
                model=self.model,
                language=self.language,
            ).transcribe(audio_path, mode=mode)
            return TranscriptionResult(
                text=res.text,
                utterances=res.utterances,
                provider="local_whisper",
                raw_response=res.raw_response,
            )
        if self.backend == "whisper_cpp":
            return self._transcribe_whisper_cpp(audio_path)
        if self.backend == "faster_whisper":
            return self._transcribe_faster_whisper(audio_path)
        raise ValueError(f"Backend local_whisper inválido: {self.backend}")

class TranscriptionPending(RuntimeError):
    """Job aceito ou transporte indisponível; retomar usando o mesmo original."""


def _vps_mono_flac(audio_path: Path) -> Path:
    """Valida o contêiner e decodifica antes de enviar; original nunca é alterado."""
    import math

    def inspect(path):
        with path.open("rb") as source:
            if source.read(4) != b"fLaC":
                raise ValueError("VPS exige FLAC verdadeiro, não apenas extensão .flac")
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_name,codec_type,channels,sample_rate:format=duration", "-of", "json", str(path)],
            capture_output=True, text=True, check=True, timeout=30)
        data = json.loads(probe.stdout)
        streams = data.get("streams", [])
        duration = float(data.get("format", {}).get("duration", 0))
        if (len(streams) != 1 or streams[0].get("codec_name") != "flac"
                or streams[0].get("channels") != 1
                or not math.isfinite(duration) or duration <= 0):
            raise ValueError("Derivado FLAC da VPS exige um canal mono válido e duração conhecida")
        return int(streams[0]["sample_rate"]), duration

    rate, duration = inspect(audio_path)
    if rate == 16000:
        decoded = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(audio_path),
             "-progress", "pipe:1", "-c:a", "pcm_s16le", "-f", "s16le", "-y", os.devnull],
            capture_output=True, text=True, check=True, timeout=600)
        sizes = [int(line.split("=", 1)[1]) for line in decoded.stdout.splitlines()
                 if line.startswith("total_size=") and line.split("=", 1)[1].lstrip("-").isdigit()]
        if decoded.stderr.strip() or not sizes or abs(sizes[-1] / 32000 - duration) > 0.0001:
            raise ValueError("FLAC corrompido ou truncado; original preservado")
        return audio_path
    # Capturas de 44,1/48 kHz são preservadas. Só o derivado de transporte é
    # reamostrado para o contrato de entrada do Whisper, sem codec com perda.
    target = audio_path.parent / ".vps-transport" / (audio_path.stem + ".vps-16k.flac")
    # Publicado só por rename atômico; se é mais novo que a fonte, é derivado dela.
    if target.exists() and target.stat().st_mtime_ns >= audio_path.stat().st_mtime_ns:
        old_rate, old_duration = inspect(target)
        if old_rate == 16000 and abs(old_duration - duration) <= 0.05:
            return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.stem}-{uuid.uuid4().hex}.flac")
    try:
        converted = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(audio_path),
             "-map", "0:a:0", "-ar", "16000", "-ac", "1", "-c:a", "flac", str(temporary)],
            capture_output=True, check=True, timeout=600)
        if converted.stderr.strip():
            raise ValueError("FLAC corrompido; original preservado")
        new_rate, new_duration = inspect(temporary)
        if new_rate != 16000 or abs(new_duration - duration) > 0.05:
            raise ValueError("Derivado VPS não cumpre 16 kHz ou duração; original preservado")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


VPS_CONTRACT_KEYS = ("contract", "model", "compute_type", "cpu_threads", "multilingual",
                     "condition_on_previous_text", "chunk_length", "segmentation_strategy")


def _vps_json(text):
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Campo duplicado no contrato VPS")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError("Número não finito no JSON VPS")

    return json.loads(text, object_pairs_hook=object_pairs, parse_constant=invalid_constant)


def vps_contract(config):
    return {key: config.get("vps_worker_contract" if key == "contract" else "vps_" + key)
            for key in VPS_CONTRACT_KEYS}


class VpsSshTranscriber(BaseTranscriber):
    def __init__(self, host: str = "zinom-vps", contract: Optional[dict] = None):
        self.host = host
        self.contract = dict(contract) if contract is not None else vps_contract(load_config().get("transcription", {}))

    def _transcribe_flac(self, audio_path: Path, mode: str) -> TranscriptionResult:
        from castanha.channel_transcription import pcm_sha256
        from castanha.audio import probe_duration_seconds

        if mode not in ("mic_only", "mic-only"):
            raise ValueError("Derivado FLAC da VPS exige modo mic_only")
        contract = self.contract
        if (contract.get("contract") != "faster-whisper-json-v2"
                or contract.get("model") != "large-v3"
                or contract.get("compute_type") not in ("int8", "float32", "int8_float32")
                or type(contract.get("cpu_threads")) is not int or contract["cpu_threads"] <= 0
                or type(contract.get("multilingual")) is not bool or not contract["multilingual"]
                or contract.get("condition_on_previous_text") is not False
                or not isinstance(contract.get("segmentation_strategy"), str)
                or not contract["segmentation_strategy"].strip()
                or type(contract.get("chunk_length")) is not int or contract["chunk_length"] <= 0):
            raise TranscriptionPending("Contrato/modelo VPS não configurado ou inválido; original preservado")
        audio_path = _vps_mono_flac(audio_path)
        identity = {"namespace": "flac-mono-v1", "mode": "mic_only",
                    "pcm_sha256": pcm_sha256(audio_path), "contract": contract}
        canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"), allow_nan=False)
        request_id = hashlib.sha256(canonical.encode()).hexdigest()
        remote = f".local/state/castanha/jobs/{request_id}"
        worker = "/root/castanha-transcribe-v2.py"
        opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=1"]

        def ssh(command):
            try:
                result = subprocess.run(["ssh", *opts, self.host, command],
                                        capture_output=True, text=True, timeout=15)
            except (subprocess.TimeoutExpired, OSError) as exc:
                raise TranscriptionPending("SSH indisponível; job preservado para retomar") from exc
            if result.returncode != 0:
                raise TranscriptionPending("SSH falhou; job preservado para retomar")
            return result.stdout.strip()

        output = ssh(f"umask 077; mkdir -p {remote} && if test -f {remote}/result.json; then "
                     f"cat {remote}/result.json; elif test -f {remote}/audio.flac; then "
                     "echo READY; else echo UPLOAD; fi")
        if output in ("UPLOAD", "READY"):
            try:
                attested = _vps_json(ssh(f"{worker} --describe-contract"))
            except (ValueError, TypeError) as exc:
                raise TranscriptionPending("Worker VPS sem contrato válido; envio pendente") from exc
            if json.dumps(attested, sort_keys=True, allow_nan=False) != json.dumps(contract, sort_keys=True):
                raise TranscriptionPending("Contrato do worker VPS incompatível; envio pendente")
            try:
                runner = _vps_json(ssh(f"{worker} --describe-runner"))
            except (ValueError, TypeError) as exc:
                raise TranscriptionPending("Worker VPS sem fila durável compatível; envio pendente") from exc
            if runner != {"runner": "queue-timeout-v1"}:
                raise TranscriptionPending("Worker VPS sem fila durável compatível; envio pendente")
            if output == "UPLOAD":
                upload = f"{remote}/upload-{uuid.uuid4().hex}.flac"
                upload_timeout = _vps_upload_timeout(audio_path.stat().st_size)
                upload_error = None
                cause = None
                try:
                    result = subprocess.run(["scp", *opts, str(audio_path), f"{self.host}:{upload}"],
                                            capture_output=True, text=True, timeout=upload_timeout)
                    if result.returncode != 0:
                        upload_error = "SCP falhou"
                except subprocess.TimeoutExpired as exc:
                    cause = exc
                    upload_error = f"Upload excedeu {upload_timeout} s"
                except OSError as exc:
                    cause = exc
                    upload_error = "SCP indisponível"
                if upload_error:
                    # Só o temporário desta tentativa. Nunca áudio publicado,
                    # manifesto, resultado ou arquivo de outra execução.
                    try:
                        ssh(f"rm -f -- {upload}")
                    except TranscriptionPending:
                        upload_error += "; limpeza do upload parcial pendente"
                    raise TranscriptionPending(
                        upload_error + "; original preservado para retomar") from cause
                ssh(f"mv {upload} {remote}/audio.flac")
            request = {**identity, "request_sha256": request_id,
                       "audio": {"path": f"{remote}/audio.flac", "mime_type": "audio/flac",
                                 "sample_rate": 16000, "channels": 1}}
            body = shlex.quote(json.dumps(request, sort_keys=True, allow_nan=False))
            ssh(f"umask 077; printf %s {body} > {remote}/request.part "
                f"&& chmod 600 {remote}/request.part && mv {remote}/request.part {remote}/request.json")
            duration = probe_duration_seconds(audio_path) or 600
            worker_timeout = int(min(max(VPS_MIN_TIMEOUT_SEC, duration * 2.5), VPS_MAX_TIMEOUT_SEC))
            # O supervisor mantém job.lock e só inicia o prazo após conseguir
            # asr.lock. Esperar na fila não consome o orçamento da transcrição.
            ssh(f"umask 077; nohup {worker} --request {remote}/request.json "
                f"--run-job --timeout-seconds {worker_timeout} "
                f">>{remote}/worker.log 2>&1 </dev/null &")
            raise TranscriptionPending("Transcrição remota em andamento; execute castanha sync --all para retomar")
        try:
            data = _vps_json(output)
            no_speech = isinstance(data, dict) and data.get("no_speech") is True
            if (not isinstance(data, dict) or data.get("request_sha256") != request_id
                    or json.dumps(data.get("contract"), sort_keys=True, allow_nan=False) != json.dumps(contract, sort_keys=True)
                    or not isinstance(data.get("text"), str) or not isinstance(data.get("segments"), list)
                    or (no_speech and (data["text"] != "" or data["segments"] != []))
                    or (not no_speech and not data["text"].strip())):
                raise ValueError("Resultado sem vínculo com o contrato/pedido")
            segments = [Utterance("Falante", segment.get("text"), segment.get("start"), segment.get("end"))
                        for segment in data["segments"]]
        except (ValueError, TypeError, AttributeError) as exc:
            raise TranscriptionPending("Resultado remoto inválido; original e job preservados") from exc
        return TranscriptionResult(data["text"], segments, "vps_whisper_large_v3", data)

    def transcribe(self, audio_path: Path, mode: str = "dual") -> TranscriptionResult:
        if not self.host:
            raise TranscriptionPending("VPS de transcrição não configurada")
        suffix = audio_path.suffix.lower()
        if suffix not in (".ogg", ".flac"):
            raise ValueError("VPS aceita somente original Ogg ou derivado FLAC mono")
        if suffix == ".flac":
            return self._transcribe_flac(audio_path, mode)
        digest = hashlib.sha256()
        with audio_path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        digest.update((mode + ":whisper-large-v3").encode())
        # Caminho estável: repetir SCP/SSH consulta ou retoma o MESMO job.
        remote = f".local/state/castanha/jobs/{digest.hexdigest()}"
        remote_audio = f"{remote}/audio{suffix}"
        opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=1"]

        def ssh(command):
            try:
                result = subprocess.run(["ssh", *opts, self.host, command],
                                        capture_output=True, text=True, timeout=15)
            # OSError junto do timeout: sem o binário `ssh` no PATH, o
            # FileNotFoundError escapava como falha terminal e o retry
            # declarava a transcrição perdida em vez de pendente, apagando a
            # segunda chance de um áudio que está intacto no Bronze.
            except (subprocess.TimeoutExpired, OSError) as exc:
                raise TranscriptionPending("SSH indisponível; job preservado para retomar") from exc
            if result.returncode != 0:
                raise TranscriptionPending("SSH falhou; job preservado para retomar")
            return result.stdout.strip()

        output = ssh(f"if test -f {remote}/result.json; then "
                     f"cat {remote}/result.json; elif test -f {remote_audio}; then "
                     "echo READY; else echo UPLOAD; fi")
        if output in ("UPLOAD", "READY"):
            # Preservar endereço e replay não autoriza executar o ASR antigo.
            # F5W precisará atestar suporte explícito a Ogg original no v2.
            raise TranscriptionPending("pending_worker_contract: Ogg preservado; worker v2 ainda não atesta este formato")
        data = json.loads(output)
        if not isinstance(data.get("text"), str) or not data["text"].strip():
            raise TranscriptionPending("Resultado remoto vazio; original preservado")
        return TranscriptionResult(
            text=data["text"],
            utterances=[Utterance(speaker="Falante", text=s.get("text", ""),
                                  start=s.get("start", 0.0), end=s.get("end", 0.0))
                        for s in data.get("segments", [])],
            provider="vps_whisper_large_v3", raw_response=data,
        )

class VpsTranscriber(BaseTranscriber):
    def __init__(self, endpoint: str, auth_token: str = ""):
        self.endpoint = endpoint
        self.auth_token = auth_token

    def transcribe(self, audio_path: Path, mode: str = "dual") -> TranscriptionResult:
        if not self.endpoint:
            raise ValueError("Endpoint de VPS não configurado no Castanha.")

        with open(audio_path, "rb") as f:
            audio_bytes = f.read()

        fields = {"mode": mode}
        files = {"audio": (audio_path.name, audio_bytes, "audio/ogg")}
        body, content_type = build_multipart_form(fields, files)

        headers = {
            "Content-Type": content_type,
            "User-Agent": "Castanha-Omarchy/0.1.0",
        }
        if self.auth_token:
            headers["Authorization"] = f"Bearer {self.auth_token}"

        req = urllib.request.Request(self.endpoint, data=body, headers=headers, method="POST")
        with urlopen_no_redirect(req, timeout=300) as resp:
            data = read_json_bounded(resp)

        return TranscriptionResult(
            text=data.get("transcript", ""),
            utterances=[],
            provider="vps",
            raw_response=data,
        )

class MockTranscriber(BaseTranscriber):
    def transcribe(self, audio_path: Path, mode: str = "dual") -> TranscriptionResult:
        dummy_text = (
            "[Transcrição Simulada do Castanha]\n"
            "Participante 1: Bom dia pessoal, iniciando nosso alinhamento.\n"
            "Você: Bom dia! Vamos repassar as entregas da semana.\n"
            "Participante 1: O deploy do novo plugin no Linux foi concluído com sucesso.\n"
            "Você: Perfeito, vou registrar os fatos no Zinom e documentar o fluxo.\n"
        )
        return TranscriptionResult(
            text=dummy_text,
            utterances=[
                Utterance(speaker="Participante 1", text="Bom dia pessoal, iniciando nosso alinhamento.", start=0.0, end=2.0),
                Utterance(speaker="Você", text="Bom dia! Vamos repassar as entregas da semana.", start=2.1, end=4.0),
            ],
            provider="mock",
            raw_response={"status": "mocked"},
        )

def get_transcriber(estimated_duration_sec: float = 60.0) -> BaseTranscriber:
    cfg = load_config()
    t_cfg = cfg.get("transcription", {})

    # O mock só existe para teste e demonstração, e só quando pedido. Como
    # último recurso ele inventava uma reunião ("[Transcrição Simulada]")
    # justamente quando o Bruno estava sem internet, marcava a gravação como
    # transcrita e mandava fatos falsos para o Zinom.
    if str(t_cfg.get("provider", "")).lower() == "mock" or os.environ.get("CASTANHA_MOCK_TRANSCRIBER") == "1":
        return MockTranscriber()
    provider = t_cfg.get("provider", "vps_ssh")
    if provider == "none":
        raise TranscriptionPending(
            "Transcrição desativada; o áudio está salvo e basta configurar um modelo de transcrição."
        )
    if provider == "groq":
        if (t_cfg.get("groq_fallback_mode", "manual") != "manual"
                or type(t_cfg.get("provider_revision", 0)) is not int
                or t_cfg.get("provider_revision", 0) <= 0
                or t_cfg.get("fallback_from") != "vps_ssh"):
            raise TranscriptionPending("Groq exige revisão explícita e fallback_from=vps_ssh")
        groq_key = t_cfg.get("groq_api_key") or os.environ.get("GROQ_API_KEY", "")
        from castanha.budget import BudgetManager
        if not groq_key or not BudgetManager().can_use_groq(estimated_duration_sec):
            raise TranscriptionPending("Groq sem chave ou orçamento; seleção preservada")
        transcriber = GroqTranscriber(groq_key, t_cfg.get("groq_model", "whisper-large-v3-turbo"))
        transcriber.language = t_cfg.get("language", "auto")
        return transcriber
    if provider == "deepgram":
        dg_key = t_cfg.get("deepgram_api_key") or os.environ.get("DEEPGRAM_API_KEY", "")
        if not dg_key:
            raise TranscriptionPending("Deepgram sem chave de API; áudio preservado")
        return DeepgramTranscriber(dg_key, t_cfg.get("deepgram_model", "nova-2"))
    if provider == "openai_compatible":
        base_url = str(t_cfg.get("openai_base_url") or "https://api.openai.com/v1").strip()
        try:
            base_url = _validate_http_url(base_url, "URL de transcrição")
        except ValueError as exc:
            raise TranscriptionPending(str(exc)) from exc
        api_key = str(t_cfg.get("openai_api_key") or "")
        if not api_key and _is_official_openai(base_url):
            api_key = os.environ.get("OPENAI_API_KEY", "")
        if not api_key and _is_official_openai(base_url):
            raise TranscriptionPending("OpenAI sem chave de API; áudio preservado")
        return OpenAICompatibleTranscriber(
            base_url=base_url,
            api_key=api_key,
            model=str(t_cfg.get("openai_model") or "whisper-1"),
            language=str(t_cfg.get("language") or "auto"),
        )
    if provider == "local_whisper":
        backend = str(t_cfg.get("local_backend") or "whisper_cpp").strip().lower()
        base_url = str(t_cfg.get("local_base_url") or "http://127.0.0.1:8080/v1").strip()
        if backend == "http":
            try:
                base_url = _validate_http_url(base_url, "URL local de transcrição")
            except ValueError as exc:
                raise TranscriptionPending(str(exc)) from exc
        local_lang = str(t_cfg.get("local_language") or t_cfg.get("language") or "auto")
        return LocalWhisperTranscriber(
            backend=backend,
            model=str(t_cfg.get("local_model") or "small"),
            command=str(t_cfg.get("local_command") or ""),
            base_url=base_url,
            language=local_lang,
        )
    if provider != "vps_ssh":
        raise TranscriptionPending("Provedor não suportado; selecione um provedor válido nas configurações")
    vps_host = str(t_cfg.get("vps_ssh_host") or "").strip()
    if vps_host:
        return VpsSshTranscriber(vps_host, vps_contract(t_cfg))
    raise TranscriptionPending("Nenhum transcritor configurado; original preservado")


def provider_selection(transcriber, config):
    """Configuração pública persistível; nunca inclui chave de API."""
    revision = config.get("provider_revision", 0)
    if type(revision) is not int or revision < 0:
        raise TranscriptionPending("Revisão de provedor inválida")
    selection = {"version": 1, "revision": revision, "fallback_from": config.get("fallback_from")}
    if type(transcriber) is VpsSshTranscriber:
        return {**selection, "selected_provider": "vps_ssh", "host": transcriber.host,
                "contract": transcriber.contract}
    if type(transcriber) is GroqTranscriber:
        return {**selection, "selected_provider": "groq", "model": transcriber.model,
                "language": getattr(transcriber, "language", None) or config.get("language", "auto")}
    if type(transcriber) is DeepgramTranscriber:
        return {**selection, "selected_provider": "deepgram", "model": transcriber.model}
    if type(transcriber) is OpenAICompatibleTranscriber:
        return {**selection, "selected_provider": "openai_compatible",
                "base_url": transcriber.base_url, "model": transcriber.model,
                "language": transcriber.language}
    if type(transcriber) is LocalWhisperTranscriber:
        return {**selection, "selected_provider": "local_whisper",
                "backend": transcriber.backend, "model": transcriber.model,
                "command": transcriber.command, "base_url": transcriber.base_url,
                "language": transcriber.language}
    return None


def restore_provider(selection, require_credentials=True):
    """Retry usa a seleção aceita, não o orçamento/provedor escolhido agora."""
    if (not isinstance(selection, dict) or selection.get("version") != 1
            or type(selection.get("revision")) is not int or selection["revision"] < 0):
        raise TranscriptionPending("Seleção de provedor inválida; preservada")
    selected = selection.get("selected_provider")
    if selected == "vps_ssh":
        if not isinstance(selection.get("host"), str) or not isinstance(selection.get("contract"), dict):
            raise TranscriptionPending("Seleção VPS inválida; preservada")
        return VpsSshTranscriber(selection["host"], selection["contract"])
    if selected == "groq":
        if (selection.get("fallback_from") != "vps_ssh" or selection["revision"] <= 0
                or not isinstance(selection.get("model"), str) or not selection["model"]
                or not isinstance(selection.get("language"), str)):
            raise TranscriptionPending("Seleção Groq sem revisão válida; preservada")
        cfg = load_config().get("transcription", {})
        key = cfg.get("groq_api_key") or os.environ.get("GROQ_API_KEY", "")
        if not key and require_credentials:
            raise TranscriptionPending("Groq sem chave; seleção preservada")
        transcriber = GroqTranscriber(key, selection["model"])
        transcriber.language = selection["language"]
        return transcriber
    if selected == "deepgram":
        if not isinstance(selection.get("model"), str) or not selection["model"]:
            raise TranscriptionPending("Seleção Deepgram inválida; preservada")
        cfg = load_config().get("transcription", {})
        key = cfg.get("deepgram_api_key") or os.environ.get("DEEPGRAM_API_KEY", "")
        if not key and require_credentials:
            raise TranscriptionPending("Deepgram sem chave; seleção preservada")
        return DeepgramTranscriber(key, selection["model"])
    if selected == "openai_compatible":
        base_url = selection.get("base_url")
        model = selection.get("model")
        language = selection.get("language", "auto")
        if (not isinstance(base_url, str) or not isinstance(model, str) or not model
                or not isinstance(language, str)):
            raise TranscriptionPending("Seleção OpenAI-compatible inválida; preservada")
        try:
            base_url = _validate_http_url(base_url, "URL de transcrição")
        except ValueError as exc:
            raise TranscriptionPending("Seleção OpenAI-compatible com URL inválida; preservada") from exc
        cfg = load_config().get("transcription", {})
        key = str(cfg.get("openai_api_key") or "")
        if not key and _is_official_openai(base_url):
            key = os.environ.get("OPENAI_API_KEY", "")
        if not key and require_credentials and _is_official_openai(base_url):
            raise TranscriptionPending("OpenAI sem chave; seleção preservada")
        return OpenAICompatibleTranscriber(base_url=base_url, api_key=key, model=model, language=language)
    if selected == "local_whisper":
        backend = selection.get("backend")
        model = selection.get("model")
        command = selection.get("command", "")
        base_url = selection.get("base_url", "http://127.0.0.1:8080/v1")
        language = selection.get("language", "auto")
        if (backend not in ("whisper_cpp", "faster_whisper", "http")
                or not isinstance(model, str) or not model
                or not isinstance(command, str) or not isinstance(base_url, str)
                or not isinstance(language, str)):
            raise TranscriptionPending("Seleção local_whisper inválida; preservada")
        return LocalWhisperTranscriber(
            backend=backend, model=model, command=command, base_url=base_url, language=language
        )
    raise TranscriptionPending("Provedor persistido desconhecido; seleção preservada")
