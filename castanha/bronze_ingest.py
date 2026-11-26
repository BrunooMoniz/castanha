"""Contrato Castanha/F4. Construção pura, sem rede nem escrita de memória.

Transcrição é projeção do áudio, nunca original sonoro nem prova de presença.
O chamador persiste o pedido antes da rede e reutiliza exatamente o mesmo pedido
ao recuperar uma resposta perdida. A fronteira MCP resolve a conta autenticada.
"""
from datetime import date, datetime, timezone
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from castanha.durability import meeting_lock, write_json
from castanha.zinom_adapter import ZinomError, fato_normalizado, is_fato_util, tool_json


class BronzeIngestError(ValueError):
    pass


def has_origin_receipts(delivery: dict) -> bool:
    """Recibos por job não representam exclusão da reunião inteira."""
    source = delivery.get("source") or {}
    return (isinstance(source, dict) and source.get("transport") == "bronze"
            and isinstance(source.get("revisions"), list) and bool(source["revisions"]))


TERMINAL_STATES = ("tombstoned", "superseded")
TERMINAL_EVIDENCE = "terminal-evidence.json"


def _read_checkpoint(path: Path) -> dict:
    """Valida inclusive revisões antigas, antes de confiar em sua origem."""
    saved = json.loads(path.read_bytes())
    request = saved["request"]
    envelope = request["envelope"]
    origin = envelope["source_id"]
    provenance = envelope["proveniencia"]
    canonical = json.dumps({"envelope": envelope, "facts": request["facts"]},
                           sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if (not isinstance(origin, str) or not origin.startswith("castanha:") or
            len(origin) != 73 or any(c not in "0123456789abcdef" for c in origin[9:]) or
            provenance["origem_id"] != origin or envelope["source_type"] != "castanha" or
            provenance["sha256_texto"] != _sha(envelope["texto"]) or
            request["idempotency_key"] != "castanha:v1:" + _sha(canonical) or
            path.name != revision_fingerprint(request) + ".json"):
        raise BronzeIngestError("Identidade do checkpoint ausente ou divergente")
    result = saved.get("result")
    if result is not None:
        if not isinstance(result, dict) or result.get("status") != saved.get("status"):
            raise BronzeIngestError("Estado do checkpoint diverge do recibo")
        ingestion = result.get("ingestion")
        if ingestion is not None and (
                ingestion.get("source_id") != origin or
                saved.get("remote_identity") != {"job_id": ingestion.get("job_id"),
                                                  "revision_id": ingestion.get("revision_id")}):
            raise BronzeIngestError("Origem ou identidade remota divergente")
    if saved.get("status") in TERMINAL_STATES:
        if not isinstance(result, dict) or result.get("status") != saved["status"]:
            raise BronzeIngestError("Recibo terminal ausente")
        if result.get("ingestion", {}).get("state") != saved["status"] and not (
                saved["status"] == "tombstoned" and result.get("error_type") == "ZinomError"):
            raise BronzeIngestError("Evidência terminal inválida")
    return saved


def _terminal_entry(saved: dict) -> dict:
    request = saved["request"]
    return {"source_id": request["envelope"]["source_id"],
            "idempotency_key": request["idempotency_key"], "result": saved["result"]}


def _verify_terminal_receipts(directory: Path, metadata: dict) -> dict:
    # Validar TODO o histórico: uma origem corrompida não pode simplesmente
    # deixar de corresponder à busca e liberar outra revisão após um crash.
    checkpoints = {path.name: _read_checkpoint(path) for path in directory.glob("*.json")
                   if path.name not in ("destination.json", TERMINAL_EVIDENCE)}
    evidence_path = directory / TERMINAL_EVIDENCE
    evidence = json.loads(evidence_path.read_bytes()) if evidence_path.exists() else {}
    if not isinstance(evidence, dict):
        raise BronzeIngestError("Registro terminal inválido")
    for name, entry in evidence.items():
        saved = checkpoints.get(name)
        if (saved is None or saved.get("status") not in TERMINAL_STATES or
                entry != _terminal_entry(saved)):
            raise BronzeIngestError("Evidência terminal independente ausente ou divergente")
    for name, saved in checkpoints.items():
        if saved.get("terminal_evidence") is True and name not in evidence:
            raise BronzeIngestError("Registro terminal independente perdido")
    delivery = metadata.get("zinom") or {}
    if has_origin_receipts(delivery):
        for receipt in delivery["source"]["revisions"]:
            if not isinstance(receipt, dict):
                raise BronzeIngestError("Recibo de origem inválido")
            if receipt.get("status") not in TERMINAL_STATES:
                continue
            name = receipt.get("checkpoint")
            if not isinstance(name, str) or name not in checkpoints:
                raise BronzeIngestError("Checkpoint terminal ausente")
            saved = checkpoints[name]
            # "checkpoint" e "synthesis" são marcas do recibo, não parte do resultado.
            if (saved.get("status") != receipt["status"] or saved.get("result") !=
                    {k: v for k, v in receipt.items() if k not in ("checkpoint", "synthesis")}):
                raise BronzeIngestError("Evidência terminal ausente ou divergente")
    return checkpoints


def _persist_terminal_evidence(checkpoint: Path, saved: dict):
    path = checkpoint.parent / TERMINAL_EVIDENCE
    evidence = json.loads(path.read_bytes()) if path.exists() else {}
    entry = _terminal_entry(saved)
    if checkpoint.name in evidence and evidence[checkpoint.name] != entry:
        raise BronzeIngestError("Conflito no registro terminal")
    if checkpoint.name not in evidence:
        write_json(path, {**evidence, checkpoint.name: entry})


def frozen_destination(*, endpoint, token, workspace, account_id=None) -> dict:
    return {"endpoint": endpoint, "workspace": workspace, "account_id": account_id,
            "credential_sha256": _sha(token)}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _capture_instant(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError, TypeError) as exc:
        raise BronzeIngestError("Instante de captura inválido") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise BronzeIngestError("Instante de captura exige fuso explícito")
    return parsed.isoformat()


def _source_timestamp(value: Any) -> dict:
    if not value:
        return {"valor": None, "origem": "sem_data"}
    try:
        if len(value) == 10:
            return {"valor": date.fromisoformat(value).isoformat(), "origem": "fonte"}
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError, TypeError) as exc:
        raise BronzeIngestError("Data da gravação inválida") from exc
    # O formato legado guardava hora local sem fuso. Não inventar um offset,
    # sobretudo se a fila for retomada em outra máquina ou após uma viagem.
    return {"valor": parsed.isoformat() if parsed.tzinfo else parsed.date().isoformat(),
            "origem": "fonte"}


def build_transcript_request(slug: str, metadata: dict, transcript: str, *,
                             captured_at: str, account_id: str | None = None,
                             workspace: str | None = None, recording_id: str | None = None) -> dict:
    """Envelope integral + chave determinística. Sem fatos sem passagem citada."""
    if not isinstance(slug, str) or not slug or slug in (".", "..") or "/" in slug or "\\" in slug:
        raise BronzeIngestError("Identidade da reunião inválida")
    if not isinstance(metadata, dict):
        raise BronzeIngestError("Metadados inválidos")
    if not isinstance(workspace, str) or not workspace.strip() or workspace != workspace.strip() or len(workspace) > 256 or "\x00" in workspace:
        raise BronzeIngestError("Workspace de destino explícito obrigatório")
    delivery = metadata.get("zinom")
    if delivery is not None and not isinstance(delivery, dict):
        raise BronzeIngestError("Recibo Zinom inválido")
    if (delivery or {}).get("status") == "tombstoned":
        raise BronzeIngestError("Origem excluída; reingestão proibida")
    if metadata.get("processing_status") == "pending":
        raise BronzeIngestError("Transcrição ainda pendente")
    if metadata.get("transcription_provider") in ("mock", "failed"):
        raise BronzeIngestError("Transcrição simulada ou falha não entra na memória")
    if metadata.get("audio_status") == "sem_audio":
        raise BronzeIngestError("Gravação sem áudio não entra na memória")
    memory_ids = metadata.get("memory_recording_ids")
    for recording in metadata.get("recordings", []):
        if not isinstance(recording, dict):
            raise BronzeIngestError("Gravação inválida nos metadados")
        if memory_ids is not None and recording.get("id") not in memory_ids:
            continue
        if recording.get("transcription_provider") in ("mock", "failed"):
            raise BronzeIngestError("Gravação simulada ou falha incluída na transcrição")
    if not isinstance(transcript, str) or not transcript.strip() or "\x00" in transcript:
        raise BronzeIngestError("Transcrição vazia")
    # Limite conservador em bytes, compatível com o teto do servidor.
    if len(transcript.encode("utf-8")) > 8 * 1024 * 1024:
        raise BronzeIngestError("Transcrição excede limite; original preservado, sem truncamento")
    title = metadata.get("title") or "Reunião"
    if not isinstance(title, str) or len(title) > 1000 or "\x00" in title:
        raise BronzeIngestError("Título inválido")
    if not isinstance(recording_id, str) or not recording_id.strip() or len(recording_id) > 256 or "\x00" in recording_id:
        raise BronzeIngestError("Identidade nativa da gravação obrigatória")
    origin = "castanha:" + _sha(recording_id)
    envelope = {
        "schema": "bruno.wiki.bronze.documento", "versao": 1,
        "produtor": {"nome": "castanha", "versao": "0.1.0"},
        "source_type": "castanha", "source_id": origin, "workspace": workspace,
        "source_url": None, "titulo": title,
        "timestamp": _source_timestamp(metadata.get("recorded_at")),
        "fidelidade": "projecao", "texto": transcript,
        "proveniencia": {"capturado_em": _capture_instant(captured_at),
                          "sha256_texto": _sha(transcript), "referencia": "castanha",
                          "origem_id": origin},
    }
    if account_id is not None:
        if not isinstance(account_id, str) or not account_id.strip() or len(account_id) > 256 or "\x00" in account_id:
            raise BronzeIngestError("Conta explícita inválida")
        envelope["account_id"] = account_id
    # Mudanças de conteúdo ou metadados são revisões novas; retry do mesmo
    # checkpoint tem a mesma chave, mesmo depois de mudar de processo.
    payload = {"envelope": envelope, "facts": []}
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return {"idempotency_key": "castanha:v1:" + _sha(canonical), **payload}


def revision_fingerprint(request: dict) -> str:
    identity = {**request["envelope"], "proveniencia": {
        key: value for key, value in request["envelope"]["proveniencia"].items()
        if key != "capturado_em"
    }}
    # Fatos entram na identidade só quando existem: os checkpoints antigos das
    # transcrições (facts vazio) continuam com o mesmo nome de arquivo.
    if request.get("facts"):
        identity = {"envelope": identity, "facts": request["facts"]}
    fingerprint = _sha(json.dumps(identity, sort_keys=True, ensure_ascii=False))
    return fingerprint


# ------------------------------------------------ síntese: Silver + fatos citados
# O Bronze (transcrição) já está no Zinom; o que responde "o que foi decidido"
# é o Silver. Ele vai como documento de síntese, e cada fato Gold cita a
# passagem literal do Silver por deslocamento de bytes e hash, que o servidor
# confere antes de gravar o fato.
_FRONTMATTER = re.compile(r"\A---\n.*?\n---\n+", re.S)
_TRANSCRIPT_SECTION = re.compile(r"(?:\A|\n)## 📝 Transcrição[^\n]*(?:\n.*)?\Z", re.S)
SYNTHESIS_REFERENCE = "castanha-silver"
MIN_QUOTE_CHARS = 20
MAX_FACTS = 500
_SIMPLE_BOLD = re.compile(r"(?<![\\*])\*\*([^\s*](?:[^*\r\n]*?[^\s*])?)(?<!\\)\*\*(?!\*)")


def synthesis_text(silver_markdown: str) -> str:
    """Título e notas: sem o frontmatter e sem a transcrição anexada."""
    text = _FRONTMATTER.sub("", silver_markdown or "", count=1)
    text = _TRANSCRIPT_SECTION.sub("", text, count=1).strip()
    return text + "\n" if text else ""


def _bold_projection(text: str) -> tuple:
    """Remove só delimitadores ** pareados, mapeando cada caractere ao original.

    Não interpreta código, escapes, itálico ou underscores. Nenhum caractere
    de conteúdo, espaço, acento, número ou pontuação é normalizado.
    """
    removed, starts, ends = set(), {}, {}
    offset, fence = 0, None
    for line in text.splitlines(keepends=True):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            run = marker.group(1)
            if fence is None:
                fence = run
            elif run[0] == fence[0] and len(run) >= len(fence):
                fence = None
        elif fence is None and "`" not in line and not line.startswith(("    ", "\t")):
            for match in _SIMPLE_BOLD.finditer(line):
                begin, end = offset + match.start(), offset + match.end()
                removed.update((begin, begin + 1, end - 2, end - 1))
                starts[begin + 2] = begin
                ends[end - 3] = end
        offset += len(line)
    projected, positions = [], []
    # Offsets de caractere são convertidos a bytes somente após localizar uma
    # ocorrência única, sem recortar sequências UTF-8 no meio.
    for index, char in enumerate(text):
        if index not in removed:
            projected.append(char)
            positions.append((starts.get(index, index), ends.get(index, index + 1)))
    return "".join(projected), positions


def _unique_bold_excerpt(text: str, quote: str, projection: tuple):
    projected, positions = projection
    needle, _ = _bold_projection(quote)
    # Delimitadores de apresentação não contam para o mínimo de conteúdo.
    if len(needle.strip()) < MIN_QUOTE_CHARS:
        return None
    found = projected.find(needle)
    if found < 0 or projected.find(needle, found + 1) >= 0:
        return None
    start_char, end_char = positions[found][0], positions[found + len(needle) - 1][1]
    original = text[start_char:end_char]
    # Recusa recortes que deixariam delimitadores incompletos ou precisariam
    # de qualquer outra transformação para justificar a passagem.
    if _bold_projection(original)[0] != needle:
        return None
    start = len(text[:start_char].encode("utf-8"))
    return start, start + len(original.encode("utf-8"))


def cite_facts(texto: str, facts) -> tuple:
    """Fatos com passagem original verificável; o resto é descartado.

    Devolve (fatos_citados, descartados). Deslocamentos são em bytes UTF-8 do
    texto exato enviado, e o hash é dos bytes da passagem: é o que o servidor
    valida. Busca byte-exata tem prioridade; só delimitadores ** pareados
    podem ser alinhados no fallback, que exige ocorrência única.
    """
    data = texto.encode("utf-8")
    cited, dropped = [], 0
    projection = None
    for fact in facts or []:
        quote = fact.get("evidencia") if isinstance(fact, dict) else None
        if not is_fato_util(fact) or not isinstance(quote, str) or len(quote.strip()) < MIN_QUOTE_CHARS:
            dropped += 1
            continue
        needle = quote.strip().encode("utf-8")
        start = data.find(needle)
        end = start + len(needle)
        if start < 0:
            if projection is None:
                projection = _bold_projection(texto)
            aligned = _unique_bold_excerpt(texto, quote.strip(), projection)
            if aligned is not None:
                start, end = aligned
        if start < 0 or len(cited) >= MAX_FACTS:
            dropped += 1
            continue
        cited.append({**fato_normalizado(fact),
                      "excerpt": {"start": start, "end": end,
                                  "sha256": hashlib.sha256(data[start:end]).hexdigest()}})
    return cited, dropped


def synthesis_origin(origin_ids) -> str:
    origins = sorted({o for o in (origin_ids or []) if isinstance(o, str) and o.strip()})
    if not origins:
        raise BronzeIngestError("Síntese sem origem verificável; nada enviado")
    return "castanha:" + _sha("silver|" + "|".join(origins))


def build_synthesis_request(slug: str, metadata: dict, silver_markdown: str, gold: dict, *,
                            captured_at: str, workspace: str | None = None,
                            account_id: str | None = None, origin_ids=None) -> dict:
    """Envelope de síntese (Silver) com os fatos Gold citados. Sem rede."""
    if not isinstance(slug, str) or not slug or slug in (".", "..") or "/" in slug or "\\" in slug:
        raise BronzeIngestError("Identidade da reunião inválida")
    if not isinstance(metadata, dict):
        raise BronzeIngestError("Metadados inválidos")
    if not isinstance(workspace, str) or not workspace.strip() or workspace != workspace.strip() or len(workspace) > 256 or "\x00" in workspace:
        raise BronzeIngestError("Workspace de destino explícito obrigatório")
    delivery = metadata.get("zinom")
    if delivery is not None and not isinstance(delivery, dict):
        raise BronzeIngestError("Recibo Zinom inválido")
    if (delivery or {}).get("status") == "tombstoned":
        raise BronzeIngestError("Origem excluída; reingestão proibida")
    if metadata.get("processing_status") == "pending":
        raise BronzeIngestError("Transcrição ainda pendente")
    origin = synthesis_origin(origin_ids)
    texto = synthesis_text(silver_markdown if isinstance(silver_markdown, str) else "")
    if not texto.strip() or "\x00" in texto:
        raise BronzeIngestError("Notas Silver vazias; síntese não enviada")
    if len(texto.encode("utf-8")) > 8 * 1024 * 1024:
        raise BronzeIngestError("Notas excedem limite; nada truncado")
    title = metadata.get("title") or "Reunião"
    if not isinstance(title, str) or len(title) > 1000 or "\x00" in title:
        raise BronzeIngestError("Título inválido")
    facts, _ = cite_facts(texto, (gold or {}).get("facts") if isinstance(gold, dict) else [])
    envelope = {
        "schema": "bruno.wiki.bronze.documento", "versao": 1,
        "produtor": {"nome": "castanha", "versao": "0.1.0"},
        "source_type": "castanha", "source_id": origin, "workspace": workspace,
        "source_url": None, "titulo": title,
        "timestamp": _source_timestamp(metadata.get("recorded_at")),
        "fidelidade": "sintese", "texto": texto,
        "proveniencia": {"capturado_em": _capture_instant(captured_at),
                          "sha256_texto": _sha(texto), "referencia": SYNTHESIS_REFERENCE,
                          "origem_id": origin},
    }
    if account_id is not None:
        if not isinstance(account_id, str) or not account_id.strip() or len(account_id) > 256 or "\x00" in account_id:
            raise BronzeIngestError("Conta explícita inválida")
        envelope["account_id"] = account_id
    payload = {"envelope": envelope, "facts": facts}
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return {"idempotency_key": "castanha:v1:" + _sha(canonical), **payload}


def legacy_origin_ids(bronze: Path) -> list:
    """Origens de uma reunião legada: as transcrições já entregues pela recuperação."""
    uploads = Path(bronze) / ".legacy-recovery" / "uploads"
    if not uploads.is_dir():
        return []
    origins = []
    for path in sorted(uploads.glob("*.json")):
        try:
            saved = json.loads(path.read_bytes())
            origin = saved["request"]["envelope"]["source_id"]
        except (ValueError, KeyError, TypeError) as exc:
            raise BronzeIngestError("Recibo legado ilegível; síntese adiada") from exc
        if saved.get("status") != "ok" or not isinstance(origin, str) or not origin.startswith("castanha:"):
            raise BronzeIngestError("Transcrição legada ainda não entregue; síntese adiada")
        origins.append(origin)
    return origins


def prepare_transcript_upload(directory: Path, slug: str, metadata: dict, transcript: str, *,
                              captured_at: str, account_id: str | None = None,
                              workspace: str | None = None, recording_id: str | None = None) -> Path:
    """Publica checkpoint antes da rede. O chamador mantém meeting_lock.

    O relógio da tentativa não muda a identidade de uma revisão já preparada.
    Cada revisão tem arquivo próprio; uma falha não apaga recibos anteriores.
    """
    def build(instant):
        return build_transcript_request(slug, metadata, transcript, captured_at=instant,
                                        account_id=account_id, workspace=workspace, recording_id=recording_id)
    return prepare_upload(directory, build(captured_at), build)


def prepare_upload(directory: Path, request: dict, rebuild) -> Path:
    """Checkpoint de um pedido já construído; `rebuild(instante)` reconstrói o mesmo pedido."""
    checkpoint = Path(directory) / (revision_fingerprint(request) + ".json")
    if checkpoint.exists():
        try:
            saved = json.loads(checkpoint.read_text(encoding="utf-8"))
            instant = saved["request"]["envelope"]["proveniencia"]["capturado_em"]
            if saved["request"] != rebuild(instant):
                raise BronzeIngestError("Checkpoint diverge do original")
        except (ValueError, KeyError, TypeError) as exc:
            raise BronzeIngestError("Checkpoint inválido; preservado sem reenviar") from exc
        return checkpoint
    write_json(checkpoint, {"request": request, "status": "prepared"})
    return checkpoint


def submit_transcript_upload(checkpoint: Path, client) -> dict:
    """Envia pedido previamente persistido, sem declarar ACK como indexação.

    Cliente é o transporte MCP existente. Falha conserva o pedido e nunca cai
    para remember, porque o legado não garante idempotência de resposta perdida.
    O chamador mantém meeting_lock e faz nova tentativa com o mesmo checkpoint.
    """
    checkpoint = Path(checkpoint)
    saved = _verify_terminal_receipts(checkpoint.parent, {})[checkpoint.name]
    request = saved["request"]
    previous = saved.get("result") or {}
    if saved.get("status") in ("tombstoned", "superseded") and previous.get("status") == saved["status"]:
        return previous
    try:
        client.connect()
        lookup = saved.get("attempted") is True
        # Persistir ANTES do envio também cobre morte após aceitação sem recibo.
        saved = {**saved, "attempted": True}
        write_json(checkpoint, saved)
        try:
            payload = tool_json(client.call_tool("brain_ingest",
                {"idempotency_key": request["idempotency_key"]} if lookup else request))
        except ZinomError as exc:
            if not (lookup and exc.tool == "brain_ingest" and exc.code == "unknown_idempotency_key"):
                raise
            # A fronteira autentica novamente workspace/conta. Nunca mudar destino
            # para contornar uma chave invisível ou uma autorização revogada.
            lookup = False
            payload = tool_json(client.call_tool("brain_ingest", request))
        if (("sourceId" in payload and payload["sourceId"] != request["envelope"]["source_id"]) or
                ("sourceType" in payload and payload["sourceType"] != "castanha")):
            raise BronzeIngestError("Recibo remoto não corresponde à origem")
        if lookup and (payload.get("sourceId") != request["envelope"]["source_id"] or
                       payload.get("sourceType") != request["envelope"]["source_type"] or
                       payload.get("replay") is not True or
                       type(payload.get("attempts")) is not int or payload["attempts"] < 0 or
                       "lastError" not in payload or
                       (payload["lastError"] is not None and not isinstance(payload["lastError"], str))):
            raise BronzeIngestError("Recibo remoto não corresponde à origem")
        state = payload.get("status")
        if (payload.get("ok") is not True or
                type(payload.get("jobId")) is not int or not 0 < payload["jobId"] <= 9007199254740991 or
                type(payload.get("revisionId")) is not int or not 0 < payload["revisionId"] <= 9007199254740991 or
                type(payload.get("checkpoint")) is not int or not 0 <= payload["checkpoint"] <= 2 or
                (state == "completed" and payload["checkpoint"] != 2) or
                type(payload.get("replay")) is not bool or
                state not in ("pending", "processing", "retry", "completed", "failed", "tombstoned", "superseded")):
            raise BronzeIngestError("Recibo remoto inválido; entrega não confirmada")
        identity = saved.get("remote_identity")
        received_identity = {"job_id": payload["jobId"], "revision_id": payload["revisionId"]}
        if identity is not None and identity != received_identity:
            raise BronzeIngestError("Identidade do job mudou para a mesma chave")
        saved["remote_identity"] = received_identity
        result = {"status": "ok" if state == "completed" else
                  "tombstoned" if state == "tombstoned" else
                  "superseded" if state == "superseded" else
                  "error" if state == "failed" else "pending",
                  "ingestion": {"job_id": payload["jobId"], "revision_id": payload["revisionId"],
                                "state": state, "source_id": request["envelope"]["source_id"]}}
    except ZinomError as exc:
        deleted = exc.tool == "brain_ingest" and exc.code == "source_tombstoned"
        result = {"status": "tombstoned" if deleted else "error",
                  "error_type": type(exc).__name__,
                  "reason": "Origem excluída no servidor" if deleted else
                            "Ingestão não confirmada; pedido preservado para retomada"}
        if not deleted:
            # Sem o motivo o erro não tem diagnóstico; a mensagem do transporte não leva payload nem token.
            result["detail"] = {"code": exc.code, "message": str(exc)[:200]}
    except Exception as exc:
        # Nada de payloads, transcrições ou credenciais no relatório de erro.
        result = {"status": "error", "error_type": type(exc).__name__,
                  "reason": "Ingestão não confirmada; pedido preservado para retomada"}
    saved = {**saved, "status": result["status"], "result": result}
    if result["status"] in TERMINAL_STATES:
        # Primeiro o bloqueio independente; um crash nunca perde o terminal.
        _persist_terminal_evidence(checkpoint, saved)
        saved["terminal_evidence"] = True
    write_json(checkpoint, saved)
    return result


def current_recordings(bronze: Path, metadata: dict):
    """Somente texto integral dos jobs nativos; legado sem identidade falha fechado."""
    records = metadata.get("recordings")
    if not isinstance(records, list) or not records:
        raise BronzeIngestError("Gravações nativas ausentes; original preservado")
    memory_ids = metadata.get("memory_recording_ids")
    if memory_ids is not None and (not isinstance(memory_ids, list) or
                                   any(not isinstance(i, str) for i in memory_ids)):
        raise BronzeIngestError("Seleção de gravações inválida")
    selected = []
    seen = set()
    for record in records:
        if not isinstance(record, dict):
            raise BronzeIngestError("Gravação inválida")
        if memory_ids is not None and record.get("id") not in memory_ids:
            continue
        native_id = record.get("job_id")
        if (not isinstance(native_id, str) or not native_id or native_id in (".", "..")
                or "/" in native_id or "\\" in native_id or native_id in seen):
            raise BronzeIngestError("Identidade nativa ausente ou ambígua; original preservado")
        seen.add(native_id)
        job = json.loads((bronze / ".jobs" / (native_id + ".json")).read_bytes())
        if (job.get("id") != native_id or job.get("stage") not in ("done", "transcribed")
                or job.get("provider") in (None, "mock", "failed", "pending")
                or job.get("provider") != record.get("transcription_provider")):
            raise BronzeIngestError("Job não comprova transcrição atual da gravação")
        item_metadata = {**metadata, "recordings": [record],
                         "recorded_at": job.get("recorded_at"),
                         "transcription_provider": job["provider"]}
        if has_origin_receipts(metadata.get("zinom") or {}):
            # A exclusão de cada origem é verificada nos checkpoints, não no
            # estado agregado da reunião que pode conter outros jobs novos.
            item_metadata.pop("zinom", None)
        selected.append((native_id, item_metadata, job.get("transcript")))
    if not selected or (memory_ids is not None and
                        set(memory_ids) != {r.get("id") for r in records if r.get("id") in memory_ids}):
        raise BronzeIngestError("Transcrição sem gravações de origem verificáveis")
    return selected


def current_requests(bronze: Path, slug: str, metadata: dict, *, workspace, account_id=None):
    instant = datetime.now(timezone.utc).isoformat()
    return [(native_id, item_metadata, text, build_transcript_request(
        slug, item_metadata, text, captured_at=instant, recording_id=native_id,
        workspace=workspace, account_id=account_id))
        for native_id, item_metadata, text in current_recordings(bronze, metadata)]


def _synthesis_for(bronze: Path, slug: str, metadata: dict, silver_text, gold, native_ids, *,
                   workspace, account_id=None, tombstoned=False):
    """(construtor, pedido) da síntese, ou None quando não há notas ou origem."""
    # O Silver agrega a reunião inteira; filtrar IDs não remove o conteúdo
    # esquecido das notas. Uma exclusão impede novas sínteses dessa reunião.
    if tombstoned:
        return None
    origins = legacy_origin_ids(bronze) or list(native_ids)
    if not silver_text or not isinstance(gold, dict) or not origins:
        return None
    if has_origin_receipts(metadata.get("zinom") or {}):
        # Como nas gravações: a exclusão de cada origem é verificada nos
        # checkpoints, não no estado agregado da reunião.
        metadata = {k: v for k, v in metadata.items() if k != "zinom"}

    def build(instant):
        return build_synthesis_request(slug, metadata, silver_text, gold, captured_at=instant,
                                       workspace=workspace, account_id=account_id, origin_ids=origins)
    return build, build(datetime.now(timezone.utc).isoformat())


def _nothing_to_send(bronze: Path, metadata: dict, checkpoints: dict) -> bool:
    """Gravação muda ou sem fala, nunca entregue: estado final, senão a fila tenta para sempre."""
    return (metadata.get("memory_recording_ids") == [] and not checkpoints
            and not (bronze / ".brain-ingest" / TERMINAL_EVIDENCE).exists()
            and not legacy_origin_ids(bronze))


def bronze_needs_sync(bronze: Path, slug: str, metadata: dict, *, workspace, account_id=None,
                      endpoint="https://zinom.ai/mcp", token="", silver_text=None, gold=None) -> bool:
    """Um recibo antigo não conclui uma revisão alterada em disco."""
    try:
        directory = bronze / ".brain-ingest"
        checkpoints = _verify_terminal_receipts(directory, metadata)
        if _nothing_to_send(bronze, metadata, checkpoints):
            return False
        if json.loads((directory / "destination.json").read_bytes()) != frozen_destination(
                endpoint=endpoint, token=token, workspace=workspace, account_id=account_id):
            return True
        legacy = bool(legacy_origin_ids(bronze))
        requests = [] if legacy else current_requests(bronze, slug, metadata, workspace=workspace, account_id=account_id)
        pending = [request for _, _, _, request in requests]
        synthesis = _synthesis_for(bronze, slug, metadata, silver_text, gold,
                                   [native_id for native_id, *_ in requests],
                                   workspace=workspace, account_id=account_id,
                                   tombstoned=any(old.get("status") == "tombstoned"
                                                  for old in checkpoints.values()))
        if synthesis:
            pending.append(synthesis[1])
        for request in pending:
            if any(old.get("status") in TERMINAL_STATES and
                   old["request"]["envelope"]["source_id"] == request["envelope"]["source_id"]
                   for old in checkpoints.values()):
                continue
            path = bronze / ".brain-ingest" / (revision_fingerprint(request) + ".json")
            saved = json.loads(path.read_bytes())
            old = saved["request"]
            canonical = json.dumps({"envelope": old["envelope"], "facts": old["facts"]},
                                   sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            if old["idempotency_key"] != "castanha:v1:" + _sha(canonical):
                return True
            if revision_fingerprint(old) != revision_fingerprint(request):
                return True
            if saved.get("status") not in ("ok", "tombstoned", "superseded"):
                return True
            result = saved.get("result", {})
            if result.get("status") != saved["status"]:
                return True
            if saved["status"] == "ok":
                ingestion = result.get("ingestion", {})
                if (ingestion.get("state") != "completed" or
                        ingestion.get("source_id") != request["envelope"]["source_id"] or
                        saved.get("remote_identity") != {"job_id": ingestion.get("job_id"),
                                                        "revision_id": ingestion.get("revision_id")}):
                    return True
        return False
    except (ValueError, TypeError, KeyError, OSError, AttributeError):
        return True


def ingest_current_recordings(bronze: Path, slug: str, metadata: dict, client, *,
                              workspace, account_id=None, silver_text=None, gold=None) -> dict:
    """Chamador mantém meeting_lock; lock adicional serializa a entrega e origem.

    O resultado usa `source`, campo preservado pelo storage e pelo fluxo durável.
    Destino é congelado antes da rede para não redirecionar uma resposta perdida.
    """
    directory = bronze / ".brain-ingest"
    directory.mkdir(exist_ok=True)
    with meeting_lock(directory):
        try:
            checkpoints = _verify_terminal_receipts(directory, metadata)
            # Reunião legada: a transcrição já foi entregue pela recuperação;
            # aqui só a síntese, com aquelas entregas como origem.
            if _nothing_to_send(bronze, metadata, checkpoints):
                return {"status": "skipped", "source": {"transport": "bronze"},
                        "reason": "Gravação sem fala; nada a enviar"}
            legacy = legacy_origin_ids(bronze)
            requests = [] if legacy else current_requests(bronze, slug, metadata, workspace=workspace, account_id=account_id)
            destination = frozen_destination(endpoint=client.endpoint, token=client.token,
                                             workspace=workspace, account_id=account_id)
            destination_path = directory / "destination.json"
            if destination_path.exists():
                if json.loads(destination_path.read_bytes()) != destination:
                    raise BronzeIngestError("Destino mudou; retome com a configuração original")
            else:
                if checkpoints or (directory / TERMINAL_EVIDENCE).exists():
                    raise BronzeIngestError("Destino congelado perdido; recuperação explícita necessária")
                write_json(destination_path, destination)
            # Compatibilidade: só materializar evidência legada após validar tudo.
            for name, saved in checkpoints.items():
                if saved.get("status") in TERMINAL_STATES:
                    _persist_terminal_evidence(directory / name, saved)
            results = []
            for native_id, item_metadata, text, request in requests:
                # Mesmo job copiado/movido para outra reunião não corre em paralelo.
                origin_lock = bronze.parent / ".brain-ingest-locks" / _sha(native_id)
                origin_lock.mkdir(parents=True, exist_ok=True)
                with meeting_lock(origin_lock):
                    terminal = next(((name, old) for name, old in checkpoints.items()
                        if old.get("status") in TERMINAL_STATES and
                        old["request"]["envelope"]["source_id"] == request["envelope"]["source_id"]), None)
                    if terminal:
                        name, old = terminal
                        results.append({"checkpoint": name, **old["result"]})
                        continue
                    path = prepare_transcript_upload(directory, slug, item_metadata, text,
                        captured_at=request["envelope"]["proveniencia"]["capturado_em"],
                        workspace=workspace, account_id=account_id, recording_id=native_id)
                    result = submit_transcript_upload(path, client)
                    results.append({"checkpoint": path.name, **result})
            facts_sent = facts_dropped = 0
            facts_awaiting_confirmation = False
            tombstoned = (any(old.get("status") == "tombstoned" for old in checkpoints.values())
                          or any(result["status"] == "tombstoned" for result in results))
            if tombstoned:
                # Preserve o recibo da síntese excluída, inclusive quando uma
                # gravação nova mudaria a identidade da síntese agregada.
                results.extend({"checkpoint": name, "synthesis": True, **old["result"]}
                               for name, old in checkpoints.items()
                               if old.get("status") == "tombstoned" and
                               old["request"]["envelope"].get("fidelidade") == "sintese")
            synthesis = _synthesis_for(bronze, slug, metadata, silver_text, gold,
                                       [native_id for native_id, *_ in requests],
                                       workspace=workspace, account_id=account_id, tombstoned=tombstoned)
            if legacy and synthesis is None and not tombstoned:
                raise BronzeIngestError("Reunião legada sem notas para sintetizar")
            if synthesis:
                build, request = synthesis
                facts_dropped = cite_facts(request["envelope"]["texto"], gold.get("facts"))[1]
                origin_lock = bronze.parent / ".brain-ingest-locks" / _sha(request["envelope"]["source_id"])
                origin_lock.mkdir(parents=True, exist_ok=True)
                with meeting_lock(origin_lock):
                    terminal = next(((name, old) for name, old in checkpoints.items()
                        if old.get("status") in TERMINAL_STATES and
                        old["request"]["envelope"]["source_id"] == request["envelope"]["source_id"]), None)
                    if terminal:
                        name, old = terminal
                        results.append({"checkpoint": name, "synthesis": True, **old["result"]})
                    else:
                        path = prepare_upload(directory, request, build)
                        result = submit_transcript_upload(path, client)
                        results.append({"checkpoint": path.name, "synthesis": True, **result})
                        if result["status"] == "ok":
                            facts_sent = len(request["facts"])
                        elif result["status"] == "pending":
                            facts_awaiting_confirmation = bool(request["facts"])
            states = {r["status"] for r in results}
            status = ("error" if "error" in states else "pending" if "pending" in states else
                      "tombstoned" if "tombstoned" in states else
                      "superseded" if "superseded" in states else "ok")
            return {"status": status, "source": {"transport": "bronze", "revisions": results},
                    "facts_status": ("pending" if facts_awaiting_confirmation else
                                     "ok" if facts_sent else "none"), "facts_pending": [],
                    "facts_ingested": facts_sent, "facts_descartados": facts_dropped}
        except Exception as exc:
            previous_source = (metadata.get("zinom") or {}).get("source") or {}
            return {"status": "error", "source": {**previous_source, "transport": "bronze"},
                    "reason": "Ingestão não confirmada; originais preservados para retomada",
                    # O motivo já é linguagem de produto quando é da própria ponte;
                    # exceção de rede ou de código fica só com o tipo, sem caminho nem token.
                    "errors": [f"Ponte Bronze: {exc}" if isinstance(exc, BronzeIngestError)
                               else f"Ponte Bronze: {type(exc).__name__}"]}
