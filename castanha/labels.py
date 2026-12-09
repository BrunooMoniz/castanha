"""Labels livres por reunião e perfis determinísticos de controle de acesso."""

from __future__ import annotations

import copy
import json
import os
import re
import stat
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

from castanha.config import get_config_file, save_config
from castanha.durability import atomic_write, meeting_lock, write_json
from castanha.library import LibraryError, _component
from castanha.secure_io import open_regular_under, read_private_json, read_regular_under
from castanha.storage import MeetingStorage

LABEL_COLORS = (
    "accent",
    "blue",
    "teal",
    "green",
    "amber",
    "orange",
    "red",
    "purple",
    "muted",
)

VALID_ACCESS_MODES = ("allow", "all_except")
EXPORT_MANIFEST = ".castanha-export.json"
MAX_SILVER_BYTES = 16 * 1024 * 1024

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_FM_RE = re.compile(r"\A(---\r?\n)(.*?)(\r?\n---\r?\n)", re.S)


class LabelError(ValueError):
    """Erro de validação ou operação de labels."""


class AccessError(ValueError):
    """Erro de validação, acesso negado ou exportação de perfis."""


def _slugify_id(text: str, prefix: str = "item") -> str:
    norm = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", norm.lower()).strip("-")
    slug = slug[:48].strip("-")
    return slug or prefix


def _read_raw_config() -> Dict[str, Any]:
    cfg_file = get_config_file()
    if not cfg_file.exists():
        return {}
    raw = read_private_json(cfg_file)
    return copy.deepcopy(raw) if isinstance(raw, dict) else {}


def _clean_name(value: Any, label: str = "Nome", max_len: int = 64) -> str:
    if not isinstance(value, str):
        raise LabelError(f"{label} deve ser texto.")
    clean = value.strip()
    if not clean or len(clean) > max_len or any(ord(c) < 32 for c in clean):
        raise LabelError(f"{label} inválido: informe texto de 1 a {max_len} caracteres em uma linha.")
    return clean


def _normalize_label_list(raw: Any) -> List[Dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, str]] = []
    seen: Set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        lid = str(item.get("id") or "").strip().lower()
        name = str(item.get("name") or "").strip()
        color = str(item.get("color") or "accent").strip().lower()
        if not lid or not name or not _ID_RE.match(lid) or lid in seen:
            continue
        if color not in LABEL_COLORS:
            color = "accent"
        seen.add(lid)
        out.append({"id": lid, "name": name, "color": color})
    return out


def list_labels() -> List[Dict[str, str]]:
    raw = _read_raw_config()
    return _normalize_label_list(raw.get("labels"))


def create_label(name: str, color: str = "accent") -> Dict[str, str]:
    clean_name = _clean_name(name, "Nome da label")
    clean_color = str(color or "accent").strip().lower()
    if clean_color not in LABEL_COLORS:
        raise LabelError(f"Cor inválida: escolha entre {', '.join(LABEL_COLORS)}.")

    raw = _read_raw_config()
    labels = _normalize_label_list(raw.get("labels"))
    if any(item["name"].casefold() == clean_name.casefold() for item in labels):
        raise LabelError(f"Já existe uma label com o nome '{clean_name}'.")

    existing_ids = {item["id"] for item in labels}
    base_id = _slugify_id(clean_name, prefix="label")
    candidate = base_id
    suffix = 2
    while candidate in existing_ids:
        candidate = f"{base_id}-{suffix}"
        suffix += 1

    entry = {"id": candidate, "name": clean_name, "color": clean_color}
    labels.append(entry)
    raw["labels"] = labels
    save_config(raw)
    return entry


def rename_label(label_id: str, name: Optional[str] = None, color: Optional[str] = None) -> Dict[str, str]:
    lid = str(label_id or "").strip().lower()
    if not lid:
        raise LabelError("Informe o identificador da label.")
    if name is None and color is None:
        raise LabelError("Informe novo nome ou nova cor para atualizar a label.")

    raw = _read_raw_config()
    labels = _normalize_label_list(raw.get("labels"))
    target = next((item for item in labels if item["id"] == lid), None)
    if target is None:
        raise LabelError(f"Label não encontrada: {lid}")

    if name is not None:
        clean_name = _clean_name(name, "Nome da label")
        if any(item["id"] != lid and item["name"].casefold() == clean_name.casefold() for item in labels):
            raise LabelError(f"Já existe uma label com o nome '{clean_name}'.")
        target["name"] = clean_name

    if color is not None:
        clean_color = str(color).strip().lower()
        if clean_color not in LABEL_COLORS:
            raise LabelError(f"Cor inválida: escolha entre {', '.join(LABEL_COLORS)}.")
        target["color"] = clean_color

    raw["labels"] = labels
    save_config(raw)
    return dict(target)


def _read_regular_under(
    root: Path,
    *parts: str,
    max_bytes: int = MAX_SILVER_BYTES,
    allow_hidden_leaf: bool = False,
) -> Optional[str]:
    """Lê texto UTF-8 validando cada componente com dir_fd + O_NOFOLLOW|O_DIRECTORY."""
    try:
        return read_regular_under(
            root,
            *parts,
            max_bytes=max_bytes,
            truncate=False,
            allow_hidden_leaf=allow_hidden_leaf,
            decode_errors="strict",
        )
    except (ValueError, OSError, UnicodeError) as exc:
        raise LabelError(f"Arquivo local recusado por segurança ou ilegível: {'/'.join(parts)}") from exc


def _assert_regular_or_missing(root: Path, *parts: str) -> None:
    """Garante que o arquivo alvo sob `root` ou não existe ou é regular sem symlinks no caminho."""
    try:
        fd = open_regular_under(root, *parts)
    except FileNotFoundError:
        return
    except (ValueError, OSError) as exc:
        raise LabelError(f"Arquivo local recusado por segurança ou ilegível: {'/'.join(parts)}") from exc
    os.close(fd)


def parse_frontmatter_labels(silver_text: str) -> List[str]:
    """Extrai lista ordenada de labels do frontmatter YAML de um arquivo Silver."""
    if not isinstance(silver_text, str):
        return []
    match = _FM_RE.match(silver_text)
    if not match:
        return []
    lines = match.group(2).splitlines()
    labels: List[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if re.match(r"^labels:\s*(.*)$", line):
            rest = line.split(":", 1)[1].strip()
            if rest.startswith("[") and rest.endswith("]"):
                inner = rest[1:-1].strip()
                if inner:
                    for part in inner.split(","):
                        val = part.strip().strip('"').strip("'").strip()
                        if val:
                            labels.append(val)
            else:
                i += 1
                while i < len(lines):
                    item_match = re.match(r"^\s+-\s+(.+?)\s*$", lines[i])
                    if not item_match:
                        break
                    raw_val = item_match.group(1).strip()
                    try:
                        parsed = json.loads(raw_val) if raw_val.startswith('"') else raw_val.strip("'")
                    except ValueError:
                        parsed = raw_val.strip('"').strip("'")
                    if isinstance(parsed, str) and parsed.strip():
                        labels.append(parsed.strip())
                    i += 1
                continue
        i += 1
    return sorted({lbl.strip().lower() for lbl in labels if isinstance(lbl, str) and lbl.strip()})


def _update_silver_frontmatter_labels(silver_dir: Path, slug: str, labels: List[str]) -> None:
    """Atualiza/insere `labels:` no frontmatter preservando o resto do arquivo byte a byte."""
    text = _read_regular_under(silver_dir, f"{slug}.md")
    if text is None:
        return
    silver_path = silver_dir / f"{slug}.md"
    match = _FM_RE.match(text)
    if not match:
        return
    open_delim, head, close_delim = match.group(1), match.group(2), match.group(3)
    body = text[match.end():]
    eol = "\r\n" if "\r\n" in open_delim else "\n"

    # Remove bloco `labels:` existente dentro do frontmatter sem alterar outras chaves.
    old_lines = head.splitlines()
    new_lines: List[str] = []
    i = 0
    while i < len(old_lines):
        if re.match(r"^labels:\s*.*$", old_lines[i]):
            i += 1
            while i < len(old_lines) and re.match(r"^\s+-\s+", old_lines[i]):
                i += 1
            continue
        new_lines.append(old_lines[i])
        i += 1

    if labels:
        block = ["labels:"] + [f"  - {json.dumps(lbl, ensure_ascii=False)}" for lbl in labels]
        tags_idx = next((idx for idx, line in enumerate(new_lines) if re.match(r"^tags:\s*.*$", line)), None)
        if tags_idx is not None:
            new_lines[tags_idx:tags_idx] = block
        else:
            new_lines.extend(block)

    rebuilt = open_delim + eol.join(new_lines) + close_delim + body
    if rebuilt != text:
        atomic_write(silver_path, rebuilt)


def _all_meeting_slugs(storage: MeetingStorage) -> List[str]:
    slugs: Set[str] = set()
    if storage.bronze_dir.exists():
        with os.scandir(storage.bronze_dir) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    try:
                        slugs.add(_component(entry.name))
                    except LibraryError:
                        pass
    if storage.silver_dir.exists():
        with os.scandir(storage.silver_dir) as entries:
            for entry in entries:
                if entry.name.startswith(".") or not entry.name.endswith(".md"):
                    continue
                if entry.is_file(follow_symlinks=False):
                    try:
                        slugs.add(_component(Path(entry.name).stem))
                    except LibraryError:
                        pass
    return sorted(slugs, reverse=True)


def _normalize_meeting_label_ids(raw: Any) -> List[str]:
    if not isinstance(raw, list):
        return []
    return sorted({str(x).strip().lower() for x in raw if isinstance(x, str) and x.strip()})


def get_meeting_labels(slug: str, storage: Optional[MeetingStorage] = None) -> List[str]:
    try:
        slug = _component(slug)
    except LibraryError as exc:
        raise LabelError(str(exc)) from exc
    storage = storage or MeetingStorage()
    meta_text = _read_regular_under(storage.bronze_dir, slug, "metadata.json")
    meta: Optional[Dict[str, Any]] = None
    if meta_text is not None:
        try:
            parsed = json.loads(meta_text)
        except ValueError as exc:
            raise LabelError(f"Metadados da reunião corrompidos: {slug}") from exc
        if not isinstance(parsed, dict):
            raise LabelError(f"Metadados da reunião inválidos: {slug}")
        meta = parsed
    if meta is not None and "labels" in meta:
        raw_labels = meta.get("labels")
        if raw_labels is not None and not isinstance(raw_labels, list):
            raise LabelError(f"Campo labels inválido em metadata.json: {slug}")
        _assert_regular_or_missing(storage.silver_dir, f"{slug}.md")
        return _normalize_meeting_label_ids(raw_labels)
    silver_text = _read_regular_under(storage.silver_dir, f"{slug}.md")
    if silver_text is not None:
        return parse_frontmatter_labels(silver_text)
    return []


def _write_meeting_labels(slug: str, clean_ids: List[str], storage: MeetingStorage) -> List[str]:
    bronze_dir = storage.bronze_dir / slug
    silver_path = storage.silver_dir / f"{slug}.md"

    if bronze_dir.is_symlink() or silver_path.is_symlink():
        raise LabelError(f"Caminho de reunião recusado por segurança: {slug}")

    bronze_exists = bronze_dir.exists() and bronze_dir.is_dir()
    silver_exists = silver_path.exists() and silver_path.is_file()
    if not bronze_exists and not silver_exists:
        raise LabelError(f"Reunião não encontrada: {slug}")

    if bronze_exists:
        with meeting_lock(bronze_dir):
            meta_path = bronze_dir / "metadata.json"
            meta_text = _read_regular_under(storage.bronze_dir, slug, "metadata.json")
            meta: Dict[str, Any] = {}
            if meta_text is not None:
                try:
                    parsed = json.loads(meta_text)
                except ValueError as exc:
                    raise LabelError("metadata.json corrompido.") from exc
                if not isinstance(parsed, dict):
                    raise LabelError("metadata.json inválido.")
                meta = parsed
            meta["labels"] = list(clean_ids)
            write_json(meta_path, meta)

    if silver_exists:
        _update_silver_frontmatter_labels(storage.silver_dir, slug, clean_ids)

    return list(clean_ids)


def set_meeting_labels(slug: str, label_ids: Iterable[str], storage: Optional[MeetingStorage] = None) -> List[str]:
    try:
        slug = _component(slug)
    except LibraryError as exc:
        raise LabelError(str(exc)) from exc
    storage = storage or MeetingStorage()

    catalog = {item["id"] for item in list_labels()}
    clean_ids: List[str] = []
    seen: Set[str] = set()
    for raw_id in label_ids:
        if not isinstance(raw_id, str) or not raw_id.strip():
            continue
        lid = raw_id.strip().lower()
        if lid not in catalog:
            raise LabelError(f"Label não cadastrada: {lid}")
        if lid not in seen:
            seen.add(lid)
            clean_ids.append(lid)
    clean_ids.sort()
    return _write_meeting_labels(slug, clean_ids, storage)


def add_meeting_label(slug: str, label_id: str, storage: Optional[MeetingStorage] = None) -> List[str]:
    storage = storage or MeetingStorage()
    lid = str(label_id or "").strip().lower()
    if not lid:
        raise LabelError("Informe a label a adicionar.")
    catalog = {item["id"] for item in list_labels()}
    if lid not in catalog:
        raise LabelError(f"Label não cadastrada: {lid}")
    current = get_meeting_labels(slug, storage)
    updated = sorted(set(current) | {lid})
    return _write_meeting_labels(_component(slug), updated, storage)


def remove_meeting_label(slug: str, label_id: str, storage: Optional[MeetingStorage] = None) -> List[str]:
    storage = storage or MeetingStorage()
    try:
        slug = _component(slug)
    except LibraryError as exc:
        raise LabelError(str(exc)) from exc
    lid = str(label_id or "").strip().lower()
    if not lid:
        raise LabelError("Informe a label a remover.")
    current = get_meeting_labels(slug, storage)
    updated = sorted(x for x in current if x != lid)
    return _write_meeting_labels(slug, updated, storage)


def delete_label(label_id: str, storage: Optional[MeetingStorage] = None) -> Dict[str, Any]:
    lid = str(label_id or "").strip().lower()
    if not lid:
        raise LabelError("Informe o identificador da label.")
    raw = _read_raw_config()
    labels = _normalize_label_list(raw.get("labels"))
    if not any(item["id"] == lid for item in labels):
        raise LabelError(f"Label não encontrada: {lid}")

    raw["labels"] = [item for item in labels if item["id"] != lid]

    profiles = _normalize_access_profiles(raw.get("access_profiles"))
    for profile in profiles:
        profile["allowed_labels"] = [x for x in profile["allowed_labels"] if x != lid]
        profile["denied_labels"] = [x for x in profile["denied_labels"] if x != lid]
    if "access_profiles" in raw or profiles:
        raw["access_profiles"] = profiles

    save_config(raw)

    storage = storage or MeetingStorage()
    updated_meetings = 0
    for slug in _all_meeting_slugs(storage):
        try:
            current = get_meeting_labels(slug, storage)
        except LabelError:
            continue
        if lid in current:
            _write_meeting_labels(slug, [x for x in current if x != lid], storage)
            updated_meetings += 1

    return {"status": "ok", "deleted": lid, "updated_meetings": updated_meetings}


# ------------------------------------------------------------------ Perfis de acesso

def _normalize_profile(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    pid = str(raw.get("id") or "").strip().lower()
    name = str(raw.get("name") or "").strip()
    mode = str(raw.get("mode") or "").strip().lower()
    if not pid or not name or not _ID_RE.match(pid) or mode not in VALID_ACCESS_MODES:
        return None
    return {
        "id": pid,
        "name": name,
        "description": str(raw.get("description") or "").strip(),
        "mode": mode,
        "allowed_labels": _normalize_meeting_label_ids(raw.get("allowed_labels")),
        "denied_labels": _normalize_meeting_label_ids(raw.get("denied_labels")),
        "include_unlabeled": bool(raw.get("include_unlabeled", False)),
        "export_dir": str(raw.get("export_dir") or "").strip(),
    }


def _normalize_access_profiles(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for item in raw:
        norm = _normalize_profile(item)
        if norm is not None and norm["id"] not in seen:
            seen.add(norm["id"])
            out.append(norm)
    return out


def meeting_allowed(meeting_labels: Iterable[str], profile: Dict[str, Any]) -> bool:
    """Regra determinística e fail-closed de autorização baseada em labels."""
    if not isinstance(profile, dict):
        return False
    mode = str(profile.get("mode") or "").strip().lower()
    if mode not in VALID_ACCESS_MODES:
        return False

    mset = {str(x).strip().lower() for x in (meeting_labels or []) if isinstance(x, str) and x.strip()}
    denied = {str(x).strip().lower() for x in (profile.get("denied_labels") or []) if isinstance(x, str) and x.strip()}
    allowed = {str(x).strip().lower() for x in (profile.get("allowed_labels") or []) if isinstance(x, str) and x.strip()}
    include_unlabeled = bool(profile.get("include_unlabeled", False))

    # Deny-first: label bloqueada sempre vence.
    if mset & denied:
        return False

    if mode == "allow":
        if not mset:
            return include_unlabeled
        return bool(mset & allowed)

    if mode == "all_except":
        if not mset:
            return include_unlabeled
        return True

    return False


def list_access_profiles() -> List[Dict[str, Any]]:
    raw = _read_raw_config()
    return _normalize_access_profiles(raw.get("access_profiles"))


def get_access_profile(profile_id: str) -> Dict[str, Any]:
    pid = str(profile_id or "").strip().lower()
    if not pid:
        raise AccessError("Informe o identificador do perfil de acesso.")
    for profile in list_access_profiles():
        if profile["id"] == pid:
            return profile
    raise AccessError(f"Perfil de acesso não encontrado: {pid}")


def save_access_profile(data: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise AccessError("Dados do perfil devem ser um objeto JSON.")

    try:
        name = _clean_name(data.get("name"), "Nome do perfil", max_len=80)
    except LabelError as exc:
        raise AccessError(str(exc)) from exc

    raw_id = data.get("id")
    if raw_id is not None and str(raw_id).strip():
        pid = str(raw_id).strip().lower()
        if not _ID_RE.match(pid):
            raise AccessError("Identificador de perfil inválido (use letras minúsculas, números, _ ou -).")
    else:
        pid = _slugify_id(name, prefix="profile")

    mode = str(data.get("mode") or "").strip().lower()
    if mode not in VALID_ACCESS_MODES:
        raise AccessError(f"Modo inválido: use {', '.join(VALID_ACCESS_MODES)}.")

    description = str(data.get("description") or "").strip()
    if len(description) > 280 or any(ord(c) < 32 for c in description):
        raise AccessError("Descrição inválida (máximo 280 caracteres em uma linha).")

    export_dir = str(data.get("export_dir") or "").strip()
    if export_dir:
        if "\x00" in export_dir or ".." in Path(export_dir).parts:
            raise AccessError("Diretório de exportação inválido.")

    catalog = {item["id"] for item in list_labels()}

    def _validate_label_ids(field: str) -> List[str]:
        val = data.get(field, [])
        if val is None:
            return []
        if not isinstance(val, list):
            raise AccessError(f"Campo {field} deve ser uma lista de labels.")
        result: List[str] = []
        seen: Set[str] = set()
        for entry in val:
            if not isinstance(entry, str) or not entry.strip():
                raise AccessError(f"Label inválida em {field}.")
            lid = entry.strip().lower()
            if lid not in catalog:
                raise AccessError(f"Label não cadastrada em {field}: {lid}")
            if lid not in seen:
                seen.add(lid)
                result.append(lid)
        return sorted(result)

    allowed_labels = _validate_label_ids("allowed_labels")
    denied_labels = _validate_label_ids("denied_labels")
    include_unlabeled = bool(data.get("include_unlabeled", False))

    profile = {
        "id": pid,
        "name": name,
        "description": description,
        "mode": mode,
        "allowed_labels": allowed_labels,
        "denied_labels": denied_labels,
        "include_unlabeled": include_unlabeled,
        "export_dir": export_dir,
    }

    raw = _read_raw_config()
    profiles = _normalize_access_profiles(raw.get("access_profiles"))
    replaced = False
    for idx, existing in enumerate(profiles):
        if existing["id"] == pid:
            profiles[idx] = profile
            replaced = True
            break
    if not replaced:
        profiles.append(profile)
    raw["access_profiles"] = profiles
    save_config(raw)
    return dict(profile)


def delete_access_profile(profile_id: str) -> Dict[str, Any]:
    pid = str(profile_id or "").strip().lower()
    if not pid:
        raise AccessError("Informe o identificador do perfil.")
    raw = _read_raw_config()
    profiles = _normalize_access_profiles(raw.get("access_profiles"))
    if not any(p["id"] == pid for p in profiles):
        raise AccessError(f"Perfil de acesso não encontrado: {pid}")
    raw["access_profiles"] = [p for p in profiles if p["id"] != pid]
    save_config(raw)
    return {"status": "ok", "deleted": pid}


def check_access_profile(profile_id: str, storage: Optional[MeetingStorage] = None) -> Dict[str, Any]:
    profile = get_access_profile(profile_id)
    storage = storage or MeetingStorage()
    slugs = _all_meeting_slugs(storage)
    allowed_slugs: List[str] = []
    for slug in slugs:
        try:
            labels = get_meeting_labels(slug, storage)
        except (LabelError, ValueError, OSError):
            continue
        if meeting_allowed(labels, profile):
            allowed_slugs.append(slug)
    total = len(slugs)
    allowed_count = len(allowed_slugs)
    return {
        "status": "ok",
        "profile": profile,
        "total_count": total,
        "allowed_count": allowed_count,
        "blocked_count": total - allowed_count,
        "allowed_slugs": allowed_slugs,
    }


def _validate_export_dir(target: str, storage: MeetingStorage) -> Path:
    if not isinstance(target, str) or not target.strip():
        raise AccessError("Informe o diretório de exportação (--dir ou export_dir no perfil).")
    if "\x00" in target:
        raise AccessError("Caminho de exportação inválido.")
    raw_path = Path(target.strip()).expanduser()
    if ".." in raw_path.parts:
        raise AccessError("Caminho de exportação não pode conter '..'.")
    if not raw_path.is_absolute():
        raise AccessError("Caminho de exportação deve ser absoluto.")
    if raw_path == Path("/"):
        raise AccessError("Caminho de exportação inválido.")

    # Nenhum componente existente no caminho pode ser symlink.
    for ancestor in reversed((raw_path, *raw_path.parents)):
        if ancestor == Path("/"):
            continue
        try:
            info = ancestor.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode):
            raise AccessError(f"Caminho de exportação contém symlink recusado: {ancestor}")
        if not stat.S_ISDIR(info.st_mode):
            raise AccessError(f"Caminho de exportação não é diretório: {ancestor}")

    resolved = raw_path.resolve()
    forbidden = {
        storage.base_dir.resolve(),
        storage.bronze_dir.resolve(),
        storage.silver_dir.resolve(),
        storage.gold_dir.resolve(),
    }
    for bad in forbidden:
        if resolved == bad or bad in resolved.parents:
            raise AccessError("O diretório de exportação não pode apontar para o acervo interno do Castanha.")

    raw_path.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = raw_path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise AccessError("Destino de exportação inválido.")
    return raw_path


def _read_export_manifest(dest: Path) -> Set[str]:
    try:
        text = _read_regular_under(dest, EXPORT_MANIFEST, max_bytes=1024 * 1024, allow_hidden_leaf=True)
    except LabelError as exc:
        raise AccessError(str(exc)) from exc
    if text is None:
        return set()
    try:
        data = json.loads(text)
    except ValueError:
        return set()
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, list):
        return set()
    out: Set[str] = set()
    for name in files:
        if isinstance(name, str) and name.endswith(".md"):
            try:
                _component(name)
                out.add(name)
            except LibraryError:
                pass
    return out


def export_access_profile(
    profile_id: str,
    target_dir: Optional[str] = None,
    storage: Optional[MeetingStorage] = None,
) -> Dict[str, Any]:
    storage = storage or MeetingStorage()
    check = check_access_profile(profile_id, storage)
    profile = check["profile"]
    dest_str = target_dir if target_dir is not None and str(target_dir).strip() else profile.get("export_dir", "")
    dest = _validate_export_dir(dest_str, storage)

    previously_exported = _read_export_manifest(dest)
    exported_files: List[str] = []

    for slug in check["allowed_slugs"]:
        try:
            content = _read_regular_under(storage.silver_dir, f"{slug}.md")
        except (LabelError, ValueError, OSError):
            continue
        if content is None:
            continue
        filename = f"{slug}.md"
        dst_file = dest / filename
        try:
            st = dst_file.lstat()
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise AccessError(f"Destino de exportação recusado por segurança: {filename}")
        except FileNotFoundError:
            pass
        atomic_write(dst_file, content)
        exported_files.append(filename)

    exported_set = set(exported_files)
    removed_files: List[str] = []
    for stale in sorted(previously_exported - exported_set):
        stale_path = dest / stale
        try:
            st = stale_path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode):
            stale_path.unlink()
            removed_files.append(stale)

    manifest_path = dest / EXPORT_MANIFEST
    try:
        st = manifest_path.lstat()
        if stat.S_ISLNK(st.st_mode):
            raise AccessError("Manifesto de exportação é symlink; recusado.")
    except FileNotFoundError:
        pass
    write_json(
        manifest_path,
        {
            "version": 1,
            "profile_id": profile["id"],
            "files": sorted(exported_set),
        },
    )

    return {
        "status": "ok",
        "profile_id": profile["id"],
        "export_dir": str(dest),
        "exported_count": len(exported_set),
        "removed_count": len(removed_files),
        "exported_files": sorted(exported_set),
        "removed_files": removed_files,
    }
