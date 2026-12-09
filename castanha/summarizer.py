"""Processador de notas: transforma transcrição bruta (Bronze) em Silver (Markdown) e Gold (Fatos)."""

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional
from castanha.config import get_state_dir, load_config
from castanha.annotations import MANUAL_GUIDANCE
from castanha.secure_io import (
    MAX_HTTP_ERROR_BYTES,
    RedirectRefusedError,
    ensure_private_dir,
    read_bounded,
    read_json_bounded,
    read_private_json,
    sanitize_secret_text,
    urlopen_no_redirect,
    write_private_json,
)


def _validate_llm_http_url(url: str, label: str = "URL de LLM") -> str:
    if not isinstance(url, str):
        raise LlmUnavailable(f"{label} inválida: use http:// ou https://")
    clean = url.strip()
    if not clean or any(c in clean for c in "\r\n\x00"):
        raise LlmUnavailable(f"{label} inválida: use http:// ou https://")
    parsed = urllib.parse.urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise LlmUnavailable(f"{label} inválida: use http:// ou https://")
    if parsed.username is not None or parsed.password is not None:
        raise LlmUnavailable(f"{label} não pode conter credenciais embutidas na URL")
    return clean.rstrip("/")


def _is_official_openai_url(url: str) -> bool:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower() == "api.openai.com"
    except ValueError:
        return False


def _is_official_anthropic_url(url: str) -> bool:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower() == "api.anthropic.com"
    except ValueError:
        return False

# O plano gratuito da Groq dá 8.000 tokens por MINUTO para o modelo de notas.
# Uma reunião de 2h13 (05/09/2026) tem 23.454 tokens de transcrição: a chamada
# única volta 413 e a nota saía como template vazio. Acima do limite, o texto
# vai em partes, uma por minuto, e uma chamada final consolida.
LLM_DEFAULT_TPM = 8000
# Fração do limite reservada para a entrada; o resto é prompt de sistema e resposta.
LLM_INPUT_SHARE = 0.6
# Português dá mais ou menos 4 caracteres por token; 3,5 é a margem.
CHARS_PER_TOKEN = 3.5
LLM_ATTEMPTS = 4
LLM_MAX_WAIT_SEC = 180.0
# Português pode usar mais tokens por caractere do que a estimativa inicial.
# Espaço conservador para entrada, saída e overhead da janela de 8k TPM.
GROQ_INPUT_CHARS = 12000
GROQ_COMPLETION_TOKENS = 2048
GROQ_GOLD_INPUT_CHARS = 8000
GROQ_GOLD_COMPLETION_TOKENS = 4096

_LIMITE_RE = re.compile(r"Limit\s+(\d+).*?Requested\s+(\d+)", re.S)


def silver_frontmatter(metadata: Dict[str, Any]) -> str:
    """O cabeçalho YAML do Silver, a partir do metadata. Também serve para
    reescrevê-lo quando a reunião é vinculada a outro evento da agenda."""
    title = metadata.get("title", "Reunião")
    date_str = metadata.get("recorded_at", "")
    attendees = (metadata.get("calendar_event") or {}).get("attendees", []) or []
    frontmatter = f"""---
title: {json.dumps(title, ensure_ascii=False)}
date: {json.dumps(date_str, ensure_ascii=False)}
duration_seconds: {metadata.get('duration_seconds', 0)}
mode: "{metadata.get('mode', 'dual')}"
attendees:
"""
    for att in attendees:
        name = att.get("name", "")
        email = att.get("email", "")
        frontmatter += f'  - name: {json.dumps(name, ensure_ascii=False)}\n    email: {json.dumps(email, ensure_ascii=False)}\n'
        # RSVP é resposta ao convite, não comparecimento observado.
        rsvp = att.get("response") or att.get("response_status") or att.get("responseStatus") or "unknown"
        frontmatter += (f'    evidence: "calendar_invitation"\n    rsvp: {json.dumps(rsvp, ensure_ascii=False)}\n'
                        '    presence: "unverified"\n    speech: "unverified"\n')
    if not attendees:
        frontmatter += "  []\n"
    speakers = metadata.get("speaker_attribution") or {}
    if speakers.get("participants"):
        # Presença e voz observadas na própria chamada do Meet, não no convite.
        frontmatter += f'speakers:\n  source: {json.dumps(speakers.get("source"), ensure_ascii=False)}\n  participants:\n'
        for person in speakers["participants"]:
            spoke = person.get("utterances", 0) > 0
            frontmatter += (f'    - name: {json.dumps(person.get("name", ""), ensure_ascii=False)}\n'
                            f'      named: {"false" if person.get("named") is False else "true"}\n'
                            '      presence: "observed"\n'
                            f'      speech: "{"meet_audio_level" if spoke else "not_observed"}"\n'
                            f'      utterances: {int(person.get("utterances", 0))}\n')
    frontmatter += f'audio_status: "{metadata.get("audio_status", "ok")}"\n'
    raw_labels = metadata.get("labels")
    if isinstance(raw_labels, list):
        clean_labels = [str(lbl).strip() for lbl in raw_labels if isinstance(lbl, str) and lbl.strip()]
        if clean_labels:
            frontmatter += "labels:\n"
            for lbl in clean_labels:
                frontmatter += f"  - {json.dumps(lbl, ensure_ascii=False)}\n"
    frontmatter += "tags:\n  - meeting\n  - castanha\n  - silver\n---\n\n"
    return frontmatter


class LlmUnavailable(Exception):
    """LLM configurada, mas indisponível agora (cota, rede, servidor, provedor não suportado).

    Não é "sem resumo": a transcrição já está salva e o resumo fica PENDENTE,
    para a retomada refazer sem transcrever de novo. Antes disso, uma cota
    esgotada virava nota "Sem resumo" e reunião marcada como pronta.
    """


class LlmInvalidResponse(LlmUnavailable):
    """Extração inválida permanece pendente, sem acionar outro provedor."""


class LlmTooLarge(Exception):
    """A Groq recusou a mensagem por tamanho (413). Traz o limite e o pedido, se ela disse."""

    def __init__(self, limit: Optional[int] = None, requested: Optional[int] = None, detail: str = ""):
        super().__init__(detail or f"mensagem grande demais (limite {limit}, pedido {requested})")
        self.limit = limit
        self.requested = requested


def _dividir_texto(texto: str, max_chars: int) -> List[str]:
    """Parte o texto em pedaços de até max_chars, cortando em fim de frase."""
    texto = texto.strip()
    if not texto:
        return []
    if len(texto) <= max_chars:
        return [texto]
    frases = re.split(r"(?<=[.!?])\s+|\n+", texto)
    partes: List[str] = []
    atual = ""
    for frase in frases:
        if not frase:
            continue
        while len(frase) > max_chars:
            # Frase sozinha maior que a parte: corte seco.
            if atual:
                partes.append(atual)
                atual = ""
            partes.append(frase[:max_chars])
            frase = frase[max_chars:]
        if atual and len(atual) + 1 + len(frase) > max_chars:
            partes.append(atual)
            atual = frase
        else:
            atual = f"{atual} {frase}".strip() if atual else frase
    if atual:
        partes.append(atual)
    return partes


def _extrair_json(texto: str) -> Optional[Dict[str, Any]]:
    """O objeto JSON da resposta, mesmo com cerca de código ou prosa em volta."""
    if not isinstance(texto, str) or not texto.strip():
        return None
    candidatos = [texto.strip()]
    cerca = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", texto, re.S)
    if cerca:
        candidatos.append(cerca.group(1))
    inicio, fim = texto.find("{"), texto.rfind("}")
    if inicio != -1 and fim > inicio:
        candidatos.append(texto[inicio:fim + 1])
    for c in candidatos:
        try:
            dados = json.loads(c)
        except Exception:
            continue
        if isinstance(dados, dict):
            return dados
    return None


def _split_exact(text: str, limit: int) -> List[str]:
    """Partes contíguas, sem alterar os bytes das citações nem cortar conteúdo."""
    if limit < 1:
        raise LlmUnavailable("Metadados excedem o orçamento da síntese; revisão necessária")
    parts = []
    while len(text) > limit:
        boundary = max(text.rfind("\n", 0, limit), text.rfind(" ", 0, limit)) + 1
        end = boundary if boundary > 0 and boundary >= limit // 2 else limit
        parts.append(text[:end])
        text = text[end:]
    if text:
        parts.append(text)
    return parts


def _valid_gold(data):
    """Valida o envelope antes dos filtros, que podem legitimamente esvaziá-lo.

    Coleções omitidas e itens textuais legados continuam aceitos. Um objeto
    sem nenhuma coleção, ou tipos incorretos, não comprova extração concluída.
    A conferência das citações continua no adaptador de entrega.
    """
    fields = {
        "facts": ("subject", "predicate", "object", "evidencia"),
        "decisions": ("decision", "evidencia"),
        "action_items": ("task", "assignee", "deadline", "evidencia"),
        "people_notes": ("name", "note"),
    }
    required = {"facts": ("subject", "predicate", "object"), "decisions": ("decision",),
                "action_items": ("task",), "people_notes": ("name", "note")}
    if not isinstance(data, dict) or not any(key in data for key in fields):
        return False
    for key, names in fields.items():
        values = data.get(key, [])
        if not isinstance(values, list):
            return False
        for value in values:
            if isinstance(value, str):
                continue
            if not isinstance(value, dict):
                return False
            if any(name not in value for name in required[key]):
                return False
            for name in names:
                if name not in value:
                    continue
                if value[name] is None and name in ("assignee", "deadline"):
                    continue
                if not isinstance(value[name], str):
                    return False
    return True


PARTIAL_SYSTEM_PROMPT = """Você recebe UMA PARTE de uma transcrição longa de reunião, em ordem.
Escreva em Português do Brasil, direto, sem floreios. Produza notas parciais só desta parte:

## Resumo da parte
(parágrafo curto)

## Discussões
(tópicos, com quem defendeu o quê, quando o nome aparece)

## Decisões
(só o que foi de fato decidido nesta parte; se nada, escreva "Nenhuma nesta parte")

## Tarefas
- [ ] Tarefa (Responsável: Nome / Prazo: quando dito)

Não invente, não complete, não reproduza a transcrição.
"""

COMBINE_SYSTEM_PROMPT = """Você recebe as notas parciais de uma reunião longa, na ordem em que a reunião aconteceu.
Consolide tudo em UMA nota final, em Português do Brasil, direto e objetivo, sem repetir e sem inventar.

Estrutura obrigatória da saída Markdown:
# {Título da Reunião}

## 📌 Resumo Executivo
(Parágrafo conciso com os objetivos centrais e o resultado da reunião)

## 💬 Principais Discussões
(Tópicos discutidos com contexto e posições defendidas pelos participantes)

## 🎯 Decisões Tomadas
(Lista com bullets objetivos do que foi de fato decidido e aprovado)

## ✅ Próximos Passos & Tarefas
- [ ] Tarefa (Responsável: Nome / Prazo: quando aplicável)

Não inclua a transcrição: ela é anexada depois.
"""

SILVER_SYSTEM_PROMPT = """Você é o assistente executivo de notas de reunião do Castanha.
Seu objetivo é transformar transcrições de áudio e metadados de reuniões em notas de alta qualidade ("Silver").
Escreva em Português do Brasil, tom direto, profissional e objetivo. Sem floreios.

Estrutura obrigatória da saída Markdown:
# {Título da Reunião}

## 📌 Resumo Executivo
(Parágrafo conciso com os objetivos centrais e o resultado da reunião)

## 💬 Principais Discussões
(Tópicos discutidos com contexto e posições defendidas pelos participantes)

## 🎯 Decisões Tomadas
(Lista com bullets objetivos do que foi de fato decidido e aprovado)

## ✅ Próximos Passos & Tarefas
- [ ] Tarefa (Responsável: Nome / Prazo: quando aplicável)

## 📝 Transcrição Estruturada
(Transcrição limpa, com pontuação e agrupada por temas ou falantes)
"""

GOLD_SYSTEM_PROMPT = """Você é um extrator de fatos atômicos para o cérebro de memória durável (Zinom / LLM Wiki).

O que você extrai é GRAVADO PARA SEMPRE e supersede o que já estava lá. Fato
errado ou irrelevante estraga a memória. Na dúvida, extraia menos.

REGRAS INEGOCIÁVEIS:
- Só entra o que foi DITO na reunião. Nunca infira, complete ou invente.
- Responsável e prazo só quando a pessoa foi nomeada e o prazo dito. Nunca
  escreva papéis genéricos ("Equipe de TI", "o time") que ninguém citou: use
  null.
- NADA sobre a gravação, o áudio, o microfone, a transcrição ou o teste da
  ferramenta. Isso é ruído de instrumentação, não é memória.
- Sujeito de fato é pessoa, empresa, projeto ou produto real, nomeado.
- Objeto de fato é um valor concreto, nunca "sim", "não", "true" ou "false":
  se o trio só faz sentido com booleano, ele não é um fato, descarte.
- Reunião só de teste, conversa fiada ou sem conteúdo durável devolve todas as
  listas vazias. Lista vazia é resposta certa e frequente.
- Todo fato, decisão e tarefa traz "evidencia": um trecho copiado LITERALMENTE
  das Notas Silver de onde ele saiu (mínimo 20 caracteres), sem parafrasear,
  sem corrigir, sem juntar trechos. Ele é conferido byte a byte: se não bater,
  o item é descartado. Sem trecho literal, não devolva o item.

A partir do transcript e resumo da reunião, extraia:
1. "facts": lista de {"subject": str, "predicate": str, "object": str, "evidencia": str}
   Predicado curto e reutilizável, no infinitivo ou como atributo.
   Exemplos bons:
   - {"subject": "Bruno Moniz", "predicate": "cofundador de", "object": "Nora Finance",
      "evidencia": "Bruno apresentou-se como cofundador da Nora Finance"}
   - {"subject": "Projeto Castanha", "predicate": "usa", "object": "captura PipeWire em dois canais",
      "evidencia": "o Castanha captura o áudio pelo PipeWire em dois canais"}
   Exemplos que você NÃO pode devolver:
   - {"subject": "Microfone", "predicate": "estava mutado", "object": "sim"}
   - {"subject": "Teste de gravação", "predicate": "foi bem-sucedido", "object": "true"}
2. "decisions": lista de {"decision": str, "evidencia": str} com decisões duráveis de fato tomadas
3. "action_items": lista de {"task": str, "assignee": str | null, "deadline": str | null, "evidencia": str}
4. "people_notes": lista de {"name": str, "note": str} com contexto relevante sobre os participantes

Retorne EXCLUSIVAMENTE um objeto JSON válido no formato:
{
  "facts": [...],
  "decisions": [...],
  "action_items": [...],
  "people_notes": [...]
}
"""

CHANNEL_GROUNDING = """
ORIGEM DE ÁUDIO NÃO É IDENTIDADE:
- 'Microfone local' e 'Áudio do sistema' identificam canais, não pessoas.
- Não atribua automaticamente o microfone ao Bruno nem o sistema a um único
  participante. Pode haver outras pessoas na sala, eco e sons de outros aplicativos.
- Convite do calendário não prova presença nem identifica a voz. Nome citado
  na fala também não prova que essa pessoa foi quem falou.
- Preserve a origem e os tempos quando disponíveis. Sem evidência explícita
  de quem falou, mantenha autoria desconhecida e responsável null.
- EXCEÇÃO com evidência: linha rotulada "Nome (Meet)" ou "Nome (Teams)" teve a voz
  atribuída pelo sinal de áudio da própria chamada, que mostrou essa pessoa falando em
  quase todo o trecho. Pode atribuir a ela o conteúdo principal da linha;
  uma interjeição curta de outra pessoa ainda pode estar misturada.
- "Participante 1 (Meet)", "Participante 2 (Meet)" etc. são pessoas reais da chamada
  cujo nome o Meet não informou: cada número é sempre a mesma pessoa nesta reunião.
  Use o rótulo como está. Não troque por um nome do convite nem por um nome citado
  na conversa, e deixe responsável null quando a tarefa for de um Participante.
- "Nome (microfone)" é a pessoa que gravou, falando no microfone desta máquina.
"""

# No caminho Hermes a transcrição não é pedida de volta: reescrever 2 h de fala
# são dezenas de milhares de tokens de saída. Ela é anexada localmente, íntegra.
SILVER_NOTES_SYSTEM_PROMPT = SILVER_SYSTEM_PROMPT.replace(
    "## 📝 Transcrição Estruturada\n(Transcrição limpa, com pontuação e agrupada por temas ou falantes)\n",
    "Não inclua a transcrição: ela é anexada depois.\n")

PARTIAL_SYSTEM_PROMPT += CHANNEL_GROUNDING
COMBINE_SYSTEM_PROMPT += CHANNEL_GROUNDING
SILVER_SYSTEM_PROMPT += CHANNEL_GROUNDING
SILVER_NOTES_SYSTEM_PROMPT += CHANNEL_GROUNDING
GOLD_SYSTEM_PROMPT += CHANNEL_GROUNDING


def _grounding_text(value):
    value = unicodedata.normalize("NFKD", value.casefold())
    return " ".join("".join(c for c in value if not unicodedata.combining(c)).split())


# Termos de presença também cobrem a atribuição coletiva sem nome próprio.
# Vale só para o Gold (fato durável): o Silver não é retido por citar convidado.
# Em 07/09 a retenção do Silver inteiro descartava todo resumo real da Nora
# Weekly, e o Zinom recebia um stub. O frontmatter já marca presença como
# não verificada; o prompt já proíbe atribuir voz pela agenda.
_PRESENCE = re.compile(r"\b(particip\w*|presen\w*|comparec\w*|attend\w*|joined|spoke|falou|falaram|disse|disseram)\b")


def _ground_gold(data):
    """Sem vínculo de voz comprovado, presença ou fala não vira fato durável.

    Filtra cada item inteiro pelo termo de presença, inclusive decisões/tarefas
    com nomes em campos alternativos. O filtro por nome da agenda saiu: cada
    fato agora cita a passagem e pode ser apagado por origem no Zinom, e ele
    descartava fatos legítimos sobre convidados e empresas ("Nora").
    """
    def sem_citacao(value):
        # A passagem citada pode dizer "os participantes decidiram"; o que
        # não pode é o fato em si afirmar presença ou fala.
        return {k: v for k, v in value.items() if k != "evidencia"} if isinstance(value, dict) else value

    result = {}
    for key in ("facts", "decisions", "action_items", "people_notes"):
        values = data.get(key, [])
        result[key] = [value for value in values
                       if isinstance(value, (dict, str))
                       and not _PRESENCE.search(_grounding_text(json.dumps(sem_citacao(value), ensure_ascii=False)))] if isinstance(values, list) else []
    return result


# ---------------------------------------------------------------- Hermes
# Resumo pela Hermes Agent CLI na VPS, com as assinaturas do Bruno (Claude e
# Codex). Mesmo padrão do ASR remoto (VpsSshTranscriber._transcribe_flac): o
# prompt vai como arquivo, o job roda solto (nohup + flock) e é identificado
# pelo hash do pedido, então repetir a chamada encontra o resultado pronto em
# vez de rodar de novo. `--safe-mode -t none` é obrigatório: sem ferramentas,
# memória ou MCP, quem resume nunca escreve na memória do Bruno.
HERMES_SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                   "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=1"]
HERMES_POLL_SEC = 5
HERMES_LOCAL_WAIT_SEC = 20
HERMES_JSON_INSTRUCTION = "Responda SOMENTE com o objeto JSON pedido, sem texto antes ou depois."
# A CLI imprime "session_id: ..." antes OU depois da resposta (varia por versão),
# e avisos como "Warning: Unknown toolsets: none" saem no stdout junto com ela.
_SESSION_LINE = re.compile(r"^\s*(?:session_id:|Warning:)[^\n]*\n?", re.M)
# Caminho ou coisa parecida com chave não entra em mensagem de produto.
_UNSAFE_TOKEN = re.compile(r"\S*/\S*|[A-Za-z0-9_-]{32,}")


class HermesInProgress(LlmUnavailable):
    """O job continua rodando na VPS: a retomada encontra o resultado, sem reserva."""


class _HermesJobFailed(Exception):
    """Um modelo da cadeia falhou de fato; o próximo pode tentar."""


class _HermesInvalidResponse(_HermesJobFailed):
    """Saída persistida exige um reparo com identidade diferente."""


class HermesSshLlm:
    # Identidade do motor: entra no hash do job para que dois motores nunca
    # dividam o mesmo diretório remoto com comandos diferentes.
    engine = "hermes"
    label = "Hermes"

    def __init__(self, host: str, models, reasoning: str = "medium", timeout_sec: int = 900,
                 sleep=time.sleep, clock=time.monotonic):
        self.host = host
        self.models = [m for m in (models or [])
                       if isinstance(m, dict) and m.get("provider") and m.get("model")]
        self.reasoning = str(reasoning or "medium")
        self.timeout_sec = int(timeout_sec or 900)
        self.sleep = sleep
        self.clock = clock
        self.last_model: Optional[str] = None  # "anthropic/claude-opus-5"

    def _ssh(self, command: str, timeout: int = 15) -> str:
        try:
            result = subprocess.run(["ssh", *HERMES_SSH_OPTS, self.host, command],
                                    capture_output=True, text=True, timeout=timeout)
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise LlmUnavailable("SSH da VPS indisponível") from exc
        if result.returncode != 0:
            raise LlmUnavailable("SSH da VPS indisponível")
        return result.stdout.strip()

    def _state(self, remote: str) -> str:
        return self._ssh(f"umask 077; mkdir -p {remote} && if test -f {remote}/result.txt; then echo DONE; "
                         f"elif test -f {remote}/exit.txt; then echo FAILED; "
                         f"elif test -f {remote}/prompt.txt; then echo RUNNING; else echo UPLOAD; fi")

    def _upload(self, prompt: str, remote: str) -> None:
        # O prompt (com a transcrição) só viaja como arquivo, nunca em argv.
        local_dir = get_state_dir() / "llm"
        local_dir.mkdir(parents=True, exist_ok=True)
        fd, local = tempfile.mkstemp(prefix=".hermes-", suffix=".txt", dir=local_dir)
        upload = f"{remote}/upload-{uuid.uuid4().hex}.txt"
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(prompt)
            try:
                result = subprocess.run(["scp", *HERMES_SSH_OPTS, local, f"{self.host}:{upload}"],
                                        capture_output=True, text=True, timeout=30)
            except (subprocess.TimeoutExpired, OSError) as exc:
                raise LlmUnavailable("SSH da VPS indisponível") from exc
            if result.returncode != 0:
                raise LlmUnavailable("SSH da VPS indisponível")
        finally:
            os.unlink(local)
        self._ssh(f"chmod 600 {upload} && mv {upload} {remote}/prompt.txt")

    def _launch(self, remote: str, provider: str, model: str) -> None:
        script = (f"if test -f {remote}/result.txt || test -f {remote}/exit.txt; then exit 0; fi; "
                  f"timeout --kill-after=30s {self.timeout_sec}s hermes chat -Q --oneshot --safe-mode -t none "
                  f"--source tool --query-file {remote}/prompt.txt --provider {shlex.quote(provider)} "
                  f"-m {shlex.quote(model)} --reasoning {shlex.quote(self.reasoning)} "
                  f"> {remote}/result.part 2> {remote}/worker.log; rc=$?; "
                  f"if [ $rc -eq 0 ] && [ -s {remote}/result.part ]; then mv {remote}/result.part {remote}/result.txt; "
                  f"else echo $rc > {remote}/exit.txt; fi")
        self._ssh(f"umask 077; nohup flock -n {remote}/job.lock sh -c {shlex.quote(script)} "
                  ">/dev/null 2>&1 </dev/null &")

    def _failure(self, remote: str) -> str:
        """Motivo curto do worker.log, sem caminho nem segredo."""
        try:
            tail = self._ssh(f"cat {remote}/exit.txt 2>/dev/null; tail -n 3 {remote}/worker.log 2>/dev/null")
        except LlmUnavailable:
            return "falhou na VPS"
        lines = [line.strip() for line in tail.splitlines() if line.strip()]
        rc = lines.pop(0) if lines and lines[0].isdigit() else "?"
        detail = " | ".join(" ".join(_UNSAFE_TOKEN.sub("", line).split()) for line in lines)
        return f"saída {rc}" + (f": {detail[:160]}" if detail else "")

    @staticmethod
    def _answer(text: str) -> str:
        answer = _SESSION_LINE.sub("", text).strip()
        if not answer:
            raise _HermesInvalidResponse("resposta vazia")
        return answer

    def _quota(self, provider: str) -> None:
        """Levanta se o provedor remoto não tem credencial utilizável."""
        from castanha.hermes_quota import remote_command
        try:
            quota = json.loads(self._ssh(remote_command(provider)))
        except (ValueError, TypeError) as exc:
            raise LlmUnavailable("Não foi possível verificar a cota registrada na VPS") from exc
        if not isinstance(quota, dict) or quota.get("unavailable"):
            raise LlmUnavailable("Não foi possível verificar a cota registrada na VPS")
        if quota.get("blocked"):
            raise _HermesJobFailed("credenciais indisponíveis por cota ou autenticação; aguardando renovação")

    def _job_id(self, provider: str, model: str, prompt: str) -> str:
        identity = {"engine": self.engine, "provider": provider, "model": model,
                    "reasoning": self.reasoning, "prompt": prompt}
        if self.engine == "hermes":
            # Jobs já persistidos na VPS continuam sendo encontrados pelo hash
            # original: o motor histórico não entra na identidade dele.
            identity.pop("engine")
        canonical = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _run(self, provider: str, model: str, prompt: str) -> str:
        job_id = self._job_id(provider, model, prompt)
        remote = f".local/state/castanha/llm/{job_id}"
        state = self._state(remote)
        if state != "DONE":
            self._quota(provider)
        if state == "UPLOAD":
            self._upload(prompt, remote)
            state = "RUNNING"
        if state == "RUNNING":
            # O prompt pode ter sobrevivido a uma queda antes do launch ou a
            # um reboot. O flock preserva o worker vivo e retoma o órfão.
            self._launch(remote, provider, model)
        # O worker remoto tem seu próprio timeout; a fila local deve poder
        # atender outra reunião enquanto ele trabalha.
        deadline = self.clock() + min(self.timeout_sec, HERMES_LOCAL_WAIT_SEC)
        while state == "RUNNING":
            if self.clock() >= deadline:
                raise HermesInProgress("Resumo ainda em andamento na VPS; retomada automática")
            self.sleep(HERMES_POLL_SEC)
            state = self._state(remote)
        if state == "DONE":
            return self._answer(self._ssh(f"cat {remote}/result.txt"))
        if state == "FAILED":
            reason = self._failure(remote)
            # Falha transitória (529, timeout) não pode pinar este prompt para
            # sempre: limpa o job, e a próxima retomada sobe de novo.
            try:
                self._ssh(f"rm -f {remote}/exit.txt {remote}/result.part {remote}/prompt.txt")
            except LlmUnavailable:
                pass
            raise _HermesJobFailed(reason)
        raise LlmUnavailable("SSH da VPS indisponível")

    def complete(self, system_prompt: str, user_prompt: str, json_mode: bool = False) -> str:
        if not self.host:
            raise LlmUnavailable(f"{self.label} indisponível na VPS: host SSH não configurado")
        if not self.models:
            raise LlmUnavailable(f"{self.label} indisponível na VPS: nenhum modelo configurado")
        # Sem flag de system prompt na CLI: tudo vai no único arquivo de consulta.
        prompt = f"{system_prompt.rstrip()}\n\n{user_prompt.rstrip()}\n"
        if json_mode:
            prompt += f"\n{HERMES_JSON_INSTRUCTION}\n"
        reasons: List[str] = []
        for entry in self.models:
            provider, model = entry["provider"], entry["model"]
            try:
                for repair in range(2):
                    # Uma identidade fixa de reparo, sem apagar o resultado
                    # original nem criar outro job a cada retomada.
                    candidate = prompt if repair == 0 else prompt + (
                        "\n[castanha-output-repair-v1]\n"
                        "A tentativa anterior não produziu uma resposta válida. "
                        "Refaça integralmente a tarefa usando as fontes acima. "
                        "Não devolva resposta vazia. "
                        + ("Devolva o objeto JSON com as coleções solicitadas em listas."
                           if json_mode else "Devolva as notas solicitadas.") + "\n")
                    try:
                        answer = self._run(provider, model, candidate)
                        if json_mode and not _valid_gold(_extrair_json(answer)):
                            raise _HermesInvalidResponse("estrutura de fatos inválida")
                        break
                    except _HermesInvalidResponse as exc:
                        if repair:
                            raise LlmInvalidResponse(
                                "Resposta da síntese inválida após reparo; revisão necessária, "
                                "transcrição preservada") from exc
            except _HermesJobFailed as exc:
                print(f"[Castanha] {self.label} {provider}/{model} falhou ({exc}); tentando o próximo modelo",
                      file=sys.stderr)
                reasons.append(f"{provider}/{model}: {exc}")
                continue
            self.last_model = f"{provider}/{model}"
            return answer
        raise LlmUnavailable(f"{self.label} indisponível na VPS: " + "; ".join(reasons))


# ---------------------------------------------------------------- OpenClaw
# Mesmo fluxo do Hermes (upload do prompt, job solto com flock, retomada pelo
# hash), trocando a CLI: `openclaw agent` fala com o gateway da VPS, que só
# escuta em loopback e exige o token do gateway.env no ambiente.
OPENCLAW_ENV_PREFIX = "export HOME=/root; set -a; . /root/.openclaw/gateway.env; set +a; "
# Agente dedicado, SEM ferramentas (tools.profile minimal + deny "*" na VPS): a
# transcrição da reunião nunca alcança MCP, canais ou memória do Maestro. É o
# equivalente do `--safe-mode -t none` do Hermes.
OPENCLAW_AGENT = "castanha"
# Na VPS o root chama a CLI pelo wrapper que a roda como o usuário do OpenClaw, num isolamento em que o /root é
# outro: o prompt gravado na casa do root não existe lá ("Message file not found", todo resumo caía na reserva).
# A cópia que a CLI lê fica numa pasta do root fora de /root, legível só pelo grupo do OpenClaw, e some ao fim.
OPENCLAW_STAGE_DIR = "/var/lib/castanha-llm"
# `openclaw models status` é uma CLI Node: 2,7 s de CPU na VPS. Os 15 s do SSH
# comum não deixam folga para a rede.
OPENCLAW_QUOTA_TIMEOUT_SEC = 45
# Folga para a CLI encerrar sozinha dentro do próprio --timeout antes do
# `timeout` externo matar o processo e perder a saída.
OPENCLAW_KILL_MARGIN_SEC = 60


class OpenclawSshLlm(HermesSshLlm):
    engine = "openclaw"
    label = "OpenClaw"

    def __init__(self, *args, agent: str = OPENCLAW_AGENT, **kwargs):
        super().__init__(*args, **kwargs)
        self.agent = agent or OPENCLAW_AGENT

    def _quota(self, provider: str) -> None:
        from castanha.openclaw_quota import remote_command
        try:
            quota = json.loads(self._ssh(remote_command(provider, OPENCLAW_ENV_PREFIX),
                                         timeout=OPENCLAW_QUOTA_TIMEOUT_SEC))
        except (ValueError, TypeError) as exc:
            raise LlmUnavailable("Não foi possível verificar a cota registrada na VPS") from exc
        if not isinstance(quota, dict) or quota.get("unavailable"):
            raise LlmUnavailable("Não foi possível verificar a cota registrada na VPS")
        if quota.get("blocked"):
            raise _HermesJobFailed("credenciais indisponíveis por cota ou autenticação; aguardando renovação")

    def _launch(self, remote: str, provider: str, model: str) -> None:
        # A sessão é própria de cada job: a conversa principal do agente não
        # recebe transcrição de reunião.
        session = "castanha-" + remote.rsplit("/", 1)[-1]
        ref = f"{provider}/{model}"
        stage_dir = shlex.quote(OPENCLAW_STAGE_DIR)
        stage = shlex.quote(f"{OPENCLAW_STAGE_DIR}/{remote.rsplit('/', 1)[-1]}.txt")
        script = (f"if test -f {remote}/result.txt || test -f {remote}/exit.txt; then exit 0; fi; "
                  # Sem o usuário openclaw (gateway rodando como quem chama), o grupo é o de quem chama.
                  f"g=$(id -gn openclaw 2>/dev/null || id -gn); install -d -m 750 -g \"$g\" {stage_dir} && "
                  # Cópia que sobrou de um turno morto no meio não fica no disco.
                  f"find {stage_dir} -maxdepth 1 -type f -mmin +120 -delete; "
                  f"install -m 640 -g \"$g\" {remote}/prompt.txt {stage} || {{ echo 97 > {remote}/exit.txt; exit 0; }}; "
                  + OPENCLAW_ENV_PREFIX
                  + f"timeout --kill-after=30s {self.timeout_sec + OPENCLAW_KILL_MARGIN_SEC}s "
                  f"openclaw agent --agent {shlex.quote(self.agent)} "
                  f"--message-file {stage} --model {shlex.quote(ref)} "
                  f"--thinking {shlex.quote(self.reasoning)} --json "
                  f"--session-id {shlex.quote(session)} --timeout {self.timeout_sec} "
                  f"> {remote}/result.part 2> {remote}/worker.log; rc=$?; rm -f {stage}; "
                  f"if [ $rc -eq 0 ] && [ -s {remote}/result.part ]; then mv {remote}/result.part {remote}/result.txt; "
                  f"else echo $rc > {remote}/exit.txt; fi")
        self._ssh(f"umask 077; nohup flock -n {remote}/job.lock sh -c {shlex.quote(script)} "
                  ">/dev/null 2>&1 </dev/null &")

    @staticmethod
    def _answer(text: str) -> str:
        """O texto da resposta sai do envelope JSON da CLI, não do stdout cru."""
        try:
            envelope = json.loads(text)
        except (ValueError, TypeError) as exc:
            raise _HermesInvalidResponse("envelope JSON inválido") from exc
        if not isinstance(envelope, dict) or envelope.get("status") != "ok":
            raise _HermesInvalidResponse("turno sem sucesso")
        result = envelope.get("result") if isinstance(envelope.get("result"), dict) else {}
        partes = [p.get("text") for p in (result.get("payloads") or [])
                  if isinstance(p, dict) and isinstance(p.get("text"), str)]
        answer = "\n".join(parte for parte in partes if parte.strip()).strip()
        if not answer:
            meta = result.get("meta") if isinstance(result.get("meta"), dict) else {}
            visivel = meta.get("finalAssistantVisibleText")
            answer = visivel.strip() if isinstance(visivel, str) else ""
        if not answer:
            raise _HermesInvalidResponse("resposta vazia")
        return answer


# Provedores que resolvem o resumo por uma CLI de agente na VPS: contexto
# grande, sem partes, e o resultado pode ficar pendente entre execuções.
REMOTE_LLM_PROVIDERS = ("hermes_ssh", "openclaw_ssh")


class MeetingSummarizer:
    def __init__(self):
        cfg = load_config()
        llm_cfg = cfg.get("llm", {})
        self.provider = llm_cfg.get("provider", "groq")
        self.api_key = llm_cfg.get("api_key") or os.environ.get("GROQ_API_KEY", "")
        self.model = llm_cfg.get("model", "openai/gpt-oss-120b")
        self.openai_base_url = str(llm_cfg.get("openai_base_url") or "https://api.openai.com/v1").strip()
        self.openai_api_key = str(llm_cfg.get("openai_api_key") or "")
        if not self.openai_api_key and _is_official_openai_url(self.openai_base_url):
            self.openai_api_key = os.environ.get("OPENAI_API_KEY", "")
        self.openai_model = str(llm_cfg.get("openai_model") or "gpt-4o-mini").strip() or "gpt-4o-mini"
        self.anthropic_base_url = str(llm_cfg.get("anthropic_base_url") or "https://api.anthropic.com").strip()
        self.anthropic_api_key = str(llm_cfg.get("anthropic_api_key") or "")
        if not self.anthropic_api_key and _is_official_anthropic_url(self.anthropic_base_url):
            self.anthropic_api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        self.anthropic_model = str(llm_cfg.get("anthropic_model") or "claude-sonnet-4-20250514").strip() or "claude-sonnet-4-20250514"
        self.fallback_provider = llm_cfg.get("fallback_provider") or ""
        self.hermes = HermesSshLlm(llm_cfg.get("hermes_ssh_host", ""), llm_cfg.get("hermes_models", []),
                                   reasoning=llm_cfg.get("hermes_reasoning", "medium"),
                                   timeout_sec=llm_cfg.get("hermes_timeout_sec", 900))
        self.openclaw = OpenclawSshLlm(llm_cfg.get("openclaw_ssh_host", ""),
                                       llm_cfg.get("openclaw_models", []),
                                       reasoning=llm_cfg.get("openclaw_reasoning", "medium"),
                                       timeout_sec=llm_cfg.get("openclaw_timeout_sec", 900),
                                       agent=llm_cfg.get("openclaw_agent", OPENCLAW_AGENT))
        # Quem produziu o último resumo: "hermes:<p>/<m>", "openclaw:<p>/<m>" ou "groq".
        self.last_provider: Optional[str] = None
        self._effective_provider: Optional[str] = None

    def _provider_in_use(self):
        return self._effective_provider or self.provider

    def _remote_llm(self):
        """O motor de agente remoto do provedor em uso, ou None."""
        return {"hermes_ssh": self.hermes, "openclaw_ssh": self.openclaw}.get(self._provider_in_use())

    def _groq_gold_budget(self, system_prompt):
        # GPT-OSS compartilha a saída entre raciocínio e resposta. O Gold
        # precisa de espaço para concluir o JSON, mesmo com poucos fatos.
        return system_prompt in (GOLD_SYSTEM_PROMPT, GOLD_SYSTEM_PROMPT + "\n" + MANUAL_GUIDANCE) and self.model in (
            "openai/gpt-oss-20b", "openai/gpt-oss-120b")

    def _call_llm(self, system_prompt: str, user_prompt: str, json_mode: bool = False) -> str:
        remoto = self._remote_llm()
        if remoto is not None:
            try:
                answer = remoto.complete(system_prompt, user_prompt, json_mode)
            except HermesInProgress:
                # Job vivo na VPS: a retomada acha o resultado. Trocar por Groq
                # agora jogaria fora o resumo melhor que está quase pronto.
                raise
            except LlmInvalidResponse:
                raise
            except LlmUnavailable as exc:
                if self.fallback_provider != "groq" or not self.api_key:
                    raise
                print(f"[Castanha] {remoto.label} indisponível ({exc}); usando Groq como reserva",
                      file=sys.stderr)
                self._effective_provider = "groq"
                return self._call_groq(system_prompt, user_prompt, json_mode)
            self.last_provider = f"{remoto.engine}:{remoto.last_model}"
            return answer
        prov = self._provider_in_use()
        if prov == "none":
            return ""
        if prov == "openai_compatible":
            return self._call_openai_compatible(system_prompt, user_prompt, json_mode)
        if prov == "anthropic":
            return self._call_anthropic(system_prompt, user_prompt, json_mode)
        if prov != "groq":
            # Outro provedor configurado nunca vai parar na Groq por engano.
            raise LlmUnavailable(f"provedor de LLM '{self.provider}' não suportado; "
                                 "use 'openai_compatible', 'anthropic', 'groq', 'none', 'hermes_ssh' ou 'openclaw_ssh'")
        if not self.api_key:
            return ""
        return self._call_groq(system_prompt, user_prompt, json_mode)

    def _call_openai_compatible(self, system_prompt: str, user_prompt: str, json_mode: bool = False) -> str:
        base_url = _validate_llm_http_url(self.openai_base_url, "URL OpenAI-compatible")
        url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        if not self.openai_api_key and _is_official_openai_url(base_url):
            raise LlmUnavailable("Chave da OpenAI não configurada")

        headers = {
            "Content-Type": "application/json",
            "User-Agent": "Castanha/0.2.0",
        }
        if self.openai_api_key:
            headers["Authorization"] = f"Bearer {self.openai_api_key}"

        def _build_req(use_json_mode: bool) -> urllib.request.Request:
            payload: Dict[str, Any] = {
                "model": self.openai_model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.2,
            }
            if use_json_mode:
                payload["response_format"] = {"type": "json_object"}
            return urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")

        use_json_mode = bool(json_mode)
        retried_without_json_mode = False
        ultimo: Any = None
        for tentativa in range(1, LLM_ATTEMPTS + 1):
            espera = float(2 ** tentativa)
            try:
                with urlopen_no_redirect(_build_req(use_json_mode), timeout=180) as resp:
                    res = read_json_bounded(resp)
                    choice = res["choices"][0]
                    content = choice["message"]["content"]
                    if isinstance(content, list):
                        content = "".join(
                            part.get("text", "") for part in content
                            if isinstance(part, dict) and isinstance(part.get("text"), str)
                        )
                    self.last_provider = f"openai_compatible:{self.openai_model}"
                    return content if isinstance(content, str) else ""
            except RedirectRefusedError as e:
                raise LlmUnavailable("Redirect HTTP recusado por segurança no provedor OpenAI-compatible") from e
            except urllib.error.HTTPError as e:
                corpo = ""
                try:
                    corpo = read_bounded(e, max_bytes=MAX_HTTP_ERROR_BYTES).decode("utf-8", "replace")
                except Exception:
                    pass
                corpo_seguro = sanitize_secret_text(corpo, [self.openai_api_key])
                if e.code == 400 and use_json_mode and not retried_without_json_mode:
                    use_json_mode = False
                    retried_without_json_mode = True
                    continue
                if e.code == 413:
                    raise LlmTooLarge(detail=corpo_seguro[:200])
                if e.code in (401, 403):
                    raise LlmUnavailable(f"chave do provedor OpenAI-compatible recusada (HTTP {e.code})")
                if e.code in (408, 429) or e.code >= 500:
                    ultimo = f"provedor OpenAI-compatible HTTP {e.code}"
                    ra = e.headers.get("Retry-After") if e.headers else None
                    try:
                        espera = float(ra) if ra else espera
                    except ValueError:
                        pass
                else:
                    raise LlmUnavailable(f"erro HTTP {e.code} no provedor OpenAI-compatible")
            except RedirectRefusedError as e:
                raise LlmUnavailable(str(e)) from e
            except OSError as e:
                ultimo = f"sem rede para provedor OpenAI-compatible ({e.__class__.__name__})"
            except (KeyError, IndexError, ValueError, TypeError) as e:
                raise LlmInvalidResponse(f"Resposta inesperada do provedor OpenAI-compatible: {e}") from e
            if tentativa < LLM_ATTEMPTS:
                time.sleep(min(espera, LLM_MAX_WAIT_SEC))
        raise LlmUnavailable(f"{ultimo}, {LLM_ATTEMPTS} tentativas")

    def _call_anthropic(self, system_prompt: str, user_prompt: str, json_mode: bool = False) -> str:
        base_url = _validate_llm_http_url(self.anthropic_base_url, "URL Anthropic")
        if not self.anthropic_api_key:
            raise LlmUnavailable("Chave da Anthropic não configurada")
        url = base_url if base_url.endswith("/v1/messages") else f"{base_url}/v1/messages"
        sys_text = system_prompt
        if json_mode and HERMES_JSON_INSTRUCTION not in sys_text:
            sys_text = f"{sys_text}\n\n{HERMES_JSON_INSTRUCTION}"
        payload = {
            "model": self.anthropic_model,
            "max_tokens": 4096,
            "system": sys_text,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        headers = {
            "x-api-key": self.anthropic_api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
            "User-Agent": "Castanha/0.2.0",
        }
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        ultimo: Any = None
        for tentativa in range(1, LLM_ATTEMPTS + 1):
            espera = float(2 ** tentativa)
            try:
                with urlopen_no_redirect(req, timeout=180) as resp:
                    res = read_json_bounded(resp)
                    blocks = res.get("content")
                    if not isinstance(blocks, list):
                        raise LlmInvalidResponse("Resposta da Anthropic sem blocos de conteúdo")
                    text = "".join(
                        b.get("text", "") for b in blocks
                        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
                    )
                    self.last_provider = f"anthropic:{self.anthropic_model}"
                    return text
            except RedirectRefusedError as e:
                raise LlmUnavailable("Redirect HTTP recusado por segurança na Anthropic") from e
            except urllib.error.HTTPError as e:
                corpo = ""
                try:
                    corpo = read_bounded(e, max_bytes=MAX_HTTP_ERROR_BYTES).decode("utf-8", "replace")
                except Exception:
                    pass
                corpo_seguro = sanitize_secret_text(corpo, [self.anthropic_api_key])
                if e.code == 413:
                    raise LlmTooLarge(detail=corpo_seguro[:200])
                if e.code in (401, 403):
                    raise LlmUnavailable(f"chave da Anthropic recusada (HTTP {e.code})")
                if e.code in (408, 429, 529) or e.code >= 500:
                    ultimo = f"Anthropic HTTP {e.code}"
                    ra = e.headers.get("Retry-After") if e.headers else None
                    try:
                        espera = float(ra) if ra else espera
                    except ValueError:
                        pass
                else:
                    raise LlmUnavailable(f"erro HTTP {e.code} na Anthropic")
            except RedirectRefusedError as e:
                raise LlmUnavailable(str(e)) from e
            except OSError as e:
                ultimo = f"sem rede para Anthropic ({e.__class__.__name__})"
            except (KeyError, IndexError, ValueError, TypeError) as e:
                raise LlmInvalidResponse(f"Resposta inesperada da Anthropic: {e}") from e
            if tentativa < LLM_ATTEMPTS:
                time.sleep(min(espera, LLM_MAX_WAIT_SEC))
        raise LlmUnavailable(f"{ultimo}, {LLM_ATTEMPTS} tentativas")

    def _call_groq(self, system_prompt: str, user_prompt: str, json_mode: bool = False) -> str:
        input_chars = len(system_prompt) + len(user_prompt)
        gold_budget = self._groq_gold_budget(system_prompt)
        input_limit = GROQ_GOLD_INPUT_CHARS if gold_budget else GROQ_INPUT_CHARS
        if input_chars > input_limit:
            # Antes do HTTP: não gastar quota enviando uma reunião inteira que
            # já sabemos exceder o orçamento do provedor efetivo.
            raise LlmTooLarge(LLM_DEFAULT_TPM, int(input_chars / CHARS_PER_TOKEN) + 1,
                              "Entrada excede orçamento da Groq; dividir em partes")
        url = "https://api.groq.com/openai/v1/chat/completions"
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.2,
            "max_completion_tokens": GROQ_GOLD_COMPLETION_TOKENS if gold_budget else GROQ_COMPLETION_TOKENS,
        }
        if gold_budget:
            payload["reasoning_effort"] = "low"
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        # A credencial só entra como digest, nunca como texto em disco/log.
        # Trocar conta/chave não pode reutilizar a resposta de outra sessão.
        identity = hashlib.sha256(json.dumps({"version": 1, "provider": "groq", "url": url,
                                             "credential_scope": hashlib.sha256(self.api_key.encode()).hexdigest(),
                                             "request": payload},
                                             sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        try:
            cache_dir = ensure_private_dir(get_state_dir() / "llm" / "groq")
            cache_file = cache_dir / f"{identity}.json"
            cached = read_private_json(cache_file)
        except (OSError, ValueError, RuntimeError) as exc:
            raise LlmUnavailable("Checkpoint da síntese ilegível; original preservado para revisão") from exc
        def valid(content):
            return (isinstance(content, str) and bool(content.strip())
                    and (system_prompt not in (GOLD_SYSTEM_PROMPT, GOLD_SYSTEM_PROMPT + "\n" + MANUAL_GUIDANCE)
                         or _valid_gold(_extrair_json(content))))
        if cached is not None:
            if not isinstance(cached, dict) or cached.get("identity") != identity or not valid(cached.get("content")):
                raise LlmUnavailable("Checkpoint da síntese inválido; original preservado para revisão")
            self.last_provider = "groq"
            return cached["content"]

        from castanha.groq_quota import blocked_until
        try:
            quota_until = blocked_until(self.api_key)
        except (OSError, ValueError, RuntimeError) as exc:
            raise LlmUnavailable("Checkpoint da cota ilegível; síntese pendente") from exc
        if quota_until is not None:
            raise LlmUnavailable("Cota diária da Groq esgotada; aguardando renovação, partes preservadas")

        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "Castanha-Omarchy/0.1.0",
            },
            method="POST",
        )

        ultimo: Any = None
        for tentativa in range(1, LLM_ATTEMPTS + 1):
            espera = float(2 ** tentativa)
            try:
                with urlopen_no_redirect(req, timeout=120) as resp:
                    # Teto no corpo antes do parse: resposta sem fim da LLM
                    # não pode virar consumo de memória ilimitado.
                    res = read_json_bounded(resp)
                    choice = res["choices"][0]
                    if choice.get("finish_reason") == "length":
                        raise LlmTooLarge(detail="Resposta da Groq truncada; dividir a fonte em partes menores")
                    if choice.get("finish_reason") not in (None, "stop"):
                        raise LlmInvalidResponse("Resposta da Groq interrompida; síntese pendente")
                    content = choice["message"]["content"]
                    self.last_provider = "groq"
                    if valid(content):
                        try:
                            write_private_json(cache_file, {"identity": identity, "content": content})
                        except (OSError, RuntimeError) as exc:
                            raise LlmUnavailable("Não foi possível preservar a parte concluída da síntese") from exc
                    return content
            except urllib.error.HTTPError as e:
                corpo = ""
                try:
                    corpo = read_bounded(e, max_bytes=MAX_HTTP_ERROR_BYTES).decode("utf-8", "replace")
                except Exception:
                    pass
                corpo_seguro = sanitize_secret_text(corpo, [self.api_key])
                if e.code == 413:
                    m = _LIMITE_RE.search(corpo)
                    limite = int(m.group(1)) if m else None
                    pedido = int(m.group(2)) if m else None
                    raise LlmTooLarge(limite, pedido, corpo_seguro[:200])
                if e.code in (401, 403):
                    # Chave recusada: resumo fica pendente até a chave ser corrigida.
                    print(f"[Castanha] Chave da LLM recusada: HTTP {e.code}: {corpo_seguro[:200]}", file=sys.stderr)
                    raise LlmUnavailable(f"chave da Groq recusada (HTTP {e.code})")
                if e.code in (408, 429) or e.code >= 500:
                    if e.code == 429 and re.search(r"tokens per day|requests per day|\b(?:TPD|RPD)\b", corpo, re.I):
                        from castanha.groq_quota import record_daily_quota
                        try:
                            record_daily_quota(self.api_key, e.headers.get("Retry-After") if e.headers else None)
                        except (OSError, ValueError, RuntimeError) as exc:
                            raise LlmUnavailable("Não foi possível preservar o prazo da cota; síntese pendente") from exc
                        raise LlmUnavailable("Cota diária da Groq esgotada; síntese pendente, partes concluídas preservadas")
                    # 429 aqui é quase sempre a janela de um minuto do plano
                    # gratuito: o Retry-After diz quanto falta para ela abrir.
                    # O corpo vai só ao stderr; no painel entra linguagem de produto.
                    print(f"[Castanha] LLM respondeu HTTP {e.code}: {corpo_seguro[:200]}", file=sys.stderr)
                    ultimo = ("cota da Groq esgotada (HTTP 429)" if e.code == 429
                              else f"Groq fora do ar (HTTP {e.code})")
                    ra = e.headers.get("Retry-After") if e.headers else None
                    try:
                        espera = float(ra) if ra else espera
                    except ValueError:
                        pass
                else:
                    print(f"[Castanha] Erro na chamada LLM: HTTP {e.code}: {corpo_seguro[:200]}", file=sys.stderr)
                    return ""
            except RedirectRefusedError as e:
                raise LlmUnavailable(str(e)) from e
            except OSError as e:
                print(f"[Castanha] Sem rede para a LLM: {e}", file=sys.stderr)
                ultimo = "sem rede para a Groq"
            except (KeyError, IndexError, ValueError) as e:
                print(f"[Castanha] Resposta inesperada da LLM: {e}", file=sys.stderr)
                return ""
            if tentativa < LLM_ATTEMPTS:
                time.sleep(min(espera, LLM_MAX_WAIT_SEC))
        print(f"[Castanha] Erro na chamada LLM depois de {LLM_ATTEMPTS} tentativas: {ultimo}", file=sys.stderr)
        raise LlmUnavailable(f"{ultimo}, {LLM_ATTEMPTS} tentativas")

    # ------------------------------------------------------------ partes
    def _requires_summary(self):
        if self.provider == "none":
            return False
        return self.provider != "groq" or bool(self.api_key)

    def _tamanho_da_parte(self, texto: str, erro: LlmTooLarge) -> int:
        """Quantos caracteres cabem numa chamada, pelo que a Groq disse no 413."""
        limite = erro.limit or LLM_DEFAULT_TPM
        chars_por_token = (len(texto) / erro.requested) if erro.requested else CHARS_PER_TOKEN
        chars_por_token = min(chars_por_token, CHARS_PER_TOKEN + 1.0)
        return max(2000, int(limite * LLM_INPUT_SHARE * chars_por_token))

    def _silver_em_partes(self, title: str, cabecalho: str, raw_transcript: str, part_chars: int, tentativa: int = 1) -> str:
        """Mapa e consolidação: notas parciais por parte, depois uma nota final."""
        if self._provider_in_use() == "groq":
            part_chars = min(part_chars, GROQ_INPUT_CHARS - len(PARTIAL_SYSTEM_PROMPT) - len(cabecalho) - 256)
        partes = _split_exact(raw_transcript, part_chars)
        n = len(partes)
        parciais: List[str] = []
        for i, parte in enumerate(partes, 1):
            prompt = f"{cabecalho}\nParte {i} de {n} da transcrição:\n{parte}\n"
            try:
                saida = self._call_llm(PARTIAL_SYSTEM_PROMPT + ("\n" + MANUAL_GUIDANCE if MANUAL_GUIDANCE in cabecalho else ""), prompt)
            except LlmTooLarge:
                if tentativa >= 2:
                    return ""
                return self._silver_em_partes(title, cabecalho, raw_transcript, max(2000, part_chars // 2), tentativa + 1)
            if not isinstance(saida, str) or not saida.strip():
                return ""
            parciais.append(f"### Parte {i} de {n}\n{saida.strip()}")

        juntas = "\n\n".join(parciais)
        try:
            final = self._call_llm(COMBINE_SYSTEM_PROMPT + ("\n" + MANUAL_GUIDANCE if MANUAL_GUIDANCE in cabecalho else ""), f"{cabecalho}\n{juntas}\n")
        except LlmTooLarge:
            final = ""
        if not isinstance(final, str) or not final.strip():
            # A consolidação não coube ou falhou: as parciais já são nota útil.
            final = f"# {title}\n\n## 📌 Resumo Executivo\nReunião longa, resumida em {n} partes abaixo.\n\n{juntas}"
        return final.strip() + f"\n\n## 📝 Transcrição Bruta\n{raw_transcript}\n"

    def generate_silver(self, metadata: Dict[str, Any], raw_transcript: str) -> str:
        title = metadata.get("title", "Reunião")
        date_str = metadata.get("recorded_at", "")
        attendees = metadata.get("calendar_event", {}).get("attendees", [])
        attendees_str = ", ".join([a.get("name") or a.get("email", "") for a in attendees]) or "Não identificados"

        cabecalho = f"""Título: {title}
Data: {date_str}
Convidados (presença não confirmada): {attendees_str}
"""
        manual = metadata.get("manual_annotations") or ""
        if manual.strip():
            cabecalho += "\nContexto manual separado da transcrição:\n" + MANUAL_GUIDANCE + "\n" + manual + "\n"
        prompt = f"""{cabecalho}
Transcrição Bruta:
{raw_transcript}
"""

        audio_status = metadata.get("audio_status", "ok")
        audio_aviso = metadata.get("audio_diagnostico", "")

        # Hermes tem contexto grande: sem partes, e a transcrição íntegra é
        # anexada aqui em vez de pedir ao modelo que a reescreva.
        sem_transcricao = self.provider in REMOTE_LLM_PROVIDERS or bool(manual.strip())
        llm_output = ""
        narrativa = ""  # só o que a LLM escreveu, sem a transcrição anexada
        if raw_transcript.strip() or manual.strip():
            try:
                narrativa = llm_output = self._call_llm(
                    (SILVER_NOTES_SYSTEM_PROMPT if sem_transcricao else SILVER_SYSTEM_PROMPT)
                    + ("\n" + MANUAL_GUIDANCE if manual.strip() else ""), prompt)
                if sem_transcricao and raw_transcript.strip() and isinstance(narrativa, str) and narrativa.strip():
                    llm_output = narrativa.strip() + f"\n\n## 📝 Transcrição Bruta\n{raw_transcript}\n"
            except LlmTooLarge as e:
                print(f"[Castanha] Transcrição grande para uma chamada ({e}); resumindo em partes...", file=sys.stderr)
                if not raw_transcript.strip():
                    raise LlmUnavailable("Anotações excedem o contexto do provedor; síntese pendente") from e
                narrativa = llm_output = self._silver_em_partes(title, cabecalho, raw_transcript, self._tamanho_da_parte(prompt, e))

        # Sem LLM configurada não existe resumo. O template abaixo diz isso em vez
        # de inventar "decisões tomadas" que ninguém tomou.
        if not isinstance(llm_output, str) or not llm_output.strip():
            if (raw_transcript.strip() or manual.strip()) and self._requires_summary():
                raise LlmInvalidResponse("Resumo vazio; síntese pendente, transcrição preservada")
            motivo = (
                "a gravação não tem áudio para resumir"
                if not raw_transcript.strip()
                else "o resumo automático não rodou (LLM não configurada ou indisponível)"
            )
            aviso = f"\n> ⚠️ {audio_aviso}\n" if audio_status not in ("ok", "desconhecido") else ""
            llm_output = f"""# {title}
{aviso}
## 📌 Resumo Executivo
Sem resumo: {motivo}. Gravada em {date_str}. Convidados (presença não confirmada): {attendees_str}.

## 💬 Principais Discussões
_Pendente: depende do resumo automático._

## 🎯 Decisões Tomadas
_Pendente: depende do resumo automático._

## ✅ Próximos Passos & Tarefas
- [ ] Revisar a transcrição bruta abaixo e aprovar os fatos para o Zinom.

## 📝 Transcrição Estruturada
{raw_transcript or "_(nenhum áudio capturado)_"}
"""

        if manual.strip():
            # Texto autoral preservado literalmente, antes da transcrição que o Gold remove.
            section = "\n\n## Anotações manuais do usuário\n> Contexto escrito, não transcrição nem prova de fala.\n\n" + "\n".join("> " + line for line in manual.splitlines()) + "\n"
            marker = "\n## 📝 Transcrição"
            index = llm_output.find(marker)
            llm_output = (llm_output[:index] + section + llm_output[index:] if index >= 0
                          else llm_output + section)
            if not raw_transcript.strip():
                llm_output = "> Resumo das anotações manuais. Não houve gravação ou transcrição.\n\n" + llm_output

        # Frontmatter YAML padrão para Markdown / Obsidian / LLM Wiki
        return silver_frontmatter(metadata) + llm_output

    def _gold_response(self, prompt: str) -> Dict[str, Any]:
        system = GOLD_SYSTEM_PROMPT + ("\n" + MANUAL_GUIDANCE if MANUAL_GUIDANCE in prompt else "")
        output = self._call_llm(system, prompt, json_mode=True)
        if not _valid_gold(_extrair_json(output)):
            # Compatibilidade com modelos que recusam response_format mas
            # produzem o objeto válido sem esse modo. Inválido nunca é cacheado.
            output = self._call_llm(system, prompt, json_mode=False)
        data = _extrair_json(output)
        if _valid_gold(data):
            return _ground_gold(data)
        if self._requires_summary():
            raise LlmInvalidResponse("Extração de fatos inválida; síntese pendente, transcrição preservada")
        return {"facts": [], "decisions": [], "action_items": [], "people_notes": []}

    def _repair_uncitable_gold(self, data, silver_content):
        """Um reparo estável quando todas as citações apontam fora da síntese.

        A transcrição continua disponível na extração inicial como contexto.
        O reparo usa só os bytes publicáveis do Silver; o validador de entrega
        continua descartando qualquer candidato sem passagem verificável.
        """
        from castanha.bronze_ingest import cite_facts, synthesis_text
        from castanha.zinom_adapter import is_fato_util
        facts = data.get("facts", [])
        notes = synthesis_text(silver_content)
        candidates = [fact for fact in facts if is_fato_util(fact)
                      and isinstance(fact.get("evidencia"), str)
                      and len(fact["evidencia"].strip()) >= 20]
        if not candidates or cite_facts(notes, facts)[0]:
            return data
        # Identidade determinística distinta mantém o cache original e limita
        # o reparo a uma chamada lógica, inclusive após reinício do processo.
        return self._gold_response(
            "[castanha-citation-repair-v1]\n"
            "A extração anterior não citou nenhuma passagem verificável das notas. "
            "Reextraia somente fatos sustentados pelas Notas Silver abaixo. "
            "Copie evidencia literalmente delas, preservando espaços, pontuação e Markdown. "
            "Não use a transcrição ou metadados como fonte de citações. "
            "Se nenhum fato for sustentado, devolva as listas vazias.\n\n"
            f"Notas Silver:\n{notes}")

    def _gold_from_notes(self, header: str, notes: str) -> Dict[str, Any]:
        # Evidência do Gold deve existir literalmente nas Notas Silver. Elas
        # são processadas por inteiro; a transcrição já foi coberta no Silver
        # e não precisa consumir novamente a quota limitada da reserva.
        if not notes.strip() and self._requires_summary():
            raise LlmInvalidResponse("Notas vazias para extração de fatos; síntese pendente")
        input_limit = GROQ_GOLD_INPUT_CHARS if self._groq_gold_budget(GOLD_SYSTEM_PROMPT) else GROQ_INPUT_CHARS
        part_chars = input_limit - len(GOLD_SYSTEM_PROMPT) - len(header) - 256
        merged = {"facts": [], "decisions": [], "action_items": [], "people_notes": []}
        seen = {key: set() for key in merged}
        def extract(part, depth=0):
            try:
                return [self._gold_response(f"{header}\nNotas Silver:\n{part}\n")]
            except LlmTooLarge:
                if depth >= 3 or len(part) < 256:
                    raise
                results = []
                for smaller in _split_exact(part, len(part) // 2):
                    results.extend(extract(smaller, depth + 1))
                return results
        for part in _split_exact(notes, part_chars):
            for data in extract(part):
                for key in merged:
                    for item in data[key]:
                        identity = json.dumps(item, sort_keys=True, ensure_ascii=False)
                        if identity not in seen[key]:
                            seen[key].add(identity)
                            merged[key].append(item)
        return merged

    def generate_gold(self, metadata: Dict[str, Any], silver_content: str, raw_transcript: str) -> Dict[str, Any]:
        # O Silver carrega a transcrição inteira no fim; para os fatos bastam as
        # notas, senão uma reunião longa estoura o limite de novo.
        notas = re.split(r"\n## 📝 Transcrição", silver_content, maxsplit=1)[0]
        # Estado de execução não é fonte da reunião. Incluí-lo mudaria o hash
        # do pedido ao marcar pending e criaria novos jobs a cada retomada.
        transient = {"audio_levels", "recordings", "zinom", "processing_status",
                     "summary_status", "summary_error", "summary_provider"}
        meta_enxuta = {k: v for k, v in metadata.items() if k not in transient}
        header = f"""Metadados da Reunião:
{json.dumps(meta_enxuta, indent=2, ensure_ascii=False, sort_keys=True)}
"""
        # IDs, canais e estado de entrega já vivem nos checkpoints e não são
        # fonte de fatos. A reserva precisa só de título/data para contexto.
        groq_meta = {key: metadata[key] for key in ("title", "recorded_at") if key in metadata}
        groq_header = "Metadados da Reunião:\n" + json.dumps(groq_meta, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        manual = metadata.get("manual_annotations") or ""
        if manual.strip():
            header += "\n" + MANUAL_GUIDANCE + "\n"
            groq_header += "\n" + MANUAL_GUIDANCE + "\n"
        if raw_transcript.strip() or manual.strip():
            using_groq = self._provider_in_use() == "groq"
            try:
                if using_groq:
                    return self._gold_from_notes(groq_header, notas)
                data = self._gold_response(f"{header}\nNotas Silver:\n{notas}\n\nTranscrição:\n{raw_transcript}\n")
                return (self._repair_uncitable_gold(data, silver_content)
                        if self._provider_in_use() in REMOTE_LLM_PROVIDERS else data)
            except LlmTooLarge as e:
                # A reserva pode ter sido selecionada durante a primeira
                # chamada. Recalcule o pedido usando seu orçamento real.
                if not using_groq and self._provider_in_use() == "groq":
                    try:
                        return self._gold_from_notes(groq_header, notas)
                    except LlmTooLarge as retry:
                        raise LlmUnavailable("Extração de fatos excede o limite da LLM; síntese pendente") from retry
                raise LlmUnavailable("Extração de fatos excede o limite da LLM; síntese pendente") from e
        # Convite não prova presença. Sem extração, não há fatos duráveis.
        return {"facts": [], "decisions": [], "action_items": [], "people_notes": []}
