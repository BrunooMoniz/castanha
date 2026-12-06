"""Fila automática com checkpoint em disco; calendário não espera a transcrição."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from castanha.config import get_config_file
from castanha.durability import write_json
from castanha.bronze_ingest import has_origin_receipts
from castanha.state import StateManager
from castanha.storage import MeetingStorage
from castanha.sync import pending_candidates, sync_meeting

IDLE_SAFETY_SWEEP_SEC = 1800


def retry_work_signature(storage=None, capture_status="idle", capture_slug=None):
    """Assinatura leve de mtime/tamanho para evitar subprocesso a cada 30s quando ocioso."""
    storage = storage or MeetingStorage()
    items = [capture_status, capture_slug]
    for path in (get_config_file(), storage.silver_dir, storage.gold_dir):
        try:
            st = path.stat()
            items.append((str(path), st.st_mtime_ns, st.st_size))
        except OSError:
            items.append((str(path), 0, 0))
    for folder in (storage.silver_dir, storage.gold_dir):
        try:
            with os.scandir(folder) as it:
                for entry in sorted(it, key=lambda e: e.name):
                    try:
                        st = entry.stat(follow_symlinks=False)
                        items.append((folder.name, entry.name, st.st_mtime_ns, st.st_size))
                    except OSError:
                        pass
        except OSError:
            pass
    try:
        with os.scandir(storage.bronze_dir) as it:
            for entry in sorted(it, key=lambda e: e.name):
                if not entry.is_dir(follow_symlinks=False):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                    items.append((entry.name, st.st_mtime_ns))
                except OSError:
                    continue
                for sub in ("metadata.json", ".sync-retry.json", ".jobs", ".brain-ingest",
                            ".annotations", ".exclusion", ".legacy-recovery"):
                    try:
                        sst = os.stat(os.path.join(entry.path, sub))
                        items.append((entry.name, sub, sst.st_mtime_ns, sst.st_size))
                    except OSError:
                        pass
    except OSError:
        pass
    return tuple(items)


def _refresh_last_result(storage, slug, state_mgr=None):
    """Atualiza last_result no state.json quando a retomada conclui a mesma reuniao."""
    mgr = state_mgr or StateManager()
    state = mgr.read()
    last = state.get("last_result")
    if not isinstance(last, dict) or last.get("slug") != slug:
        return
    bronze_dir = str(storage.bronze_dir / slug)
    if last.get("bronze_dir") and str(last.get("bronze_dir")) != bronze_dir:
        return
    projected = storage.status_projection(state)
    new_last = projected.get("last_result")
    if isinstance(new_last, dict):
        if new_last.get("zinom", {}).get("status") in ("ok", "tombstoned", "skipped"):
            new_last = dict(new_last)
            new_last["problemas"] = []
        if new_last != last:
            mgr.write({"last_result": new_last})


def _object(path):
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Checkpoint não é um objeto")
    return value


# Gravação recém-terminada: a transcrição roda na VPS (dois canais em série, perto da duração do áudio) e a nota só
# sai quando esta fila confere de novo. Com a espera dobrando, uma reunião de 30 min ficava mais 15 min parada com
# a transcrição já pronta. Dentro da janela (30 min + a duração da gravação) a conferência é de minuto em minuto.
FRESH_POLL_SEC = 60
FRESH_BASE_SEC = 30 * 60


def _fresh(bronze, now):
    for path in (bronze / ".jobs").glob("*.json"):
        try:
            job = _object(path)
            if 0 <= now - float(job["stopped_at"]) < FRESH_BASE_SEC + float(job.get("duration_seconds") or 0):
                return True
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return False


def drain_queue(storage=None, now=None, limit=5, state_mgr=None):
    """Uma rodada limitada. Lock global cobre inclusive reinício do daemon.

    O prazo é persistido ANTES da tentativa, portanto um processo morto também
    respeita o backoff. Recibos corrompidos são preservados para recuperação.
    """
    storage = storage or MeetingStorage()
    now = time.time() if now is None else now
    results = []
    earliest_due = None
    with (storage.bronze_dir / ".sync-run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return []
        attempted = 0
        for _, slug in pending_candidates(storage):
            if attempted >= limit:
                earliest_due = now
                break
            bronze = storage.bronze_dir / slug
            receipt_path = bronze / ".sync-retry.json"
            try:
                metadata_path = bronze / "metadata.json"
                metadata = _object(metadata_path) if metadata_path.exists() else {}
                delivery = metadata.get("zinom")
                if delivery is not None and not isinstance(delivery, dict):
                    raise ValueError("Recibo Zinom inválido")
                delivery = delivery or {}
                if delivery.get("status") == "tombstoned" and not has_origin_receipts(delivery):
                    continue
                if (delivery.get("status") == "pending"
                        and delivery.get("facts_status") == "pending_lineage" and delivery.get("remember_id")
                        and delivery.get("note_status") in (None, "ok")
                        and not any(reason in str(delivery.get("reason") or "").lower()
                                    for reason in ("token", "credencia", "desligada"))
                        and (not delivery.get("local_content_sha256") or
                             delivery["local_content_sha256"] == storage.delivery_content_sha256(slug))
                        and metadata.get("processing_status") != "pending"):
                    # Repetir remember não cria a capacidade ausente no servidor.
                    continue
                receipt = _object(receipt_path) if receipt_path.exists() else {}
                next_at = float(receipt.get("next_attempt_at", 0))
                if next_at > now:
                    earliest_due = next_at if earliest_due is None else min(earliest_due, next_at)
                    continue
                previous = max(int(receipt.get("attempts", 0)), 0)
                # Erro segue o backoff mesmo em gravação recente; a espera curta não conta tentativa, para o
                # backoff começar do início (e não do teto) quando a janela acabar.
                fresh = receipt.get("status") != "error" and _fresh(bronze, now)
                attempts = previous if fresh else min(previous + 1, 20)
                # Teto de 1 h: pendência que não avança não pode custar uma
                # passada completa a cada 15 min para sempre.
                delay = FRESH_POLL_SEC if fresh else min(60 * 2 ** (attempts - 1), 3600)
                receipt = {"attempts": attempts, "last_attempt_at": now,
                           "next_attempt_at": now + delay, "status": "running"}
                write_json(receipt_path, receipt)
                attempted += 1
                try:
                    result = sync_meeting(slug, storage)
                except Exception as exc:
                    result = {"slug": slug, "status": "error", "error_type": type(exc).__name__}
                receipt["status"] = result.get("status", "error")
                if fresh and receipt["status"] == "error":
                    receipt["attempts"] = min(previous + 1, 20)
                if receipt["status"] in ("ok", "tombstoned", "skipped"):
                    receipt.update(attempts=0, next_attempt_at=0)
                else:
                    due = float(receipt.get("next_attempt_at", now + delay))
                    earliest_due = due if earliest_due is None else min(earliest_due, due)
                write_json(receipt_path, receipt)
                if receipt["status"] in ("ok", "tombstoned", "skipped"):
                    try:
                        _refresh_last_result(storage, slug, state_mgr=state_mgr)
                    except Exception:
                        pass
                results.append(result)
            except (OSError, ValueError, TypeError) as exc:
                from castanha.i18n import t
                results.append({"slug": slug, "status": "error", "error_type": type(exc).__name__,
                                "reason": t("retry.reason_checkpoint_unavailable")})
        try:
            write_json(storage.bronze_dir / ".sync-scheduler.json",
                       {"next_due_at": earliest_due, "updated_at": now})
        except OSError:
            pass
    return results


class RetryScheduler:
    """Polling de processo filho, sem thread escrevendo state.json em paralelo."""
    def __init__(self, enabled=True, idle_signature=None, scheduler_file=None,
                 idle_sweep_sec=IDLE_SAFETY_SWEEP_SEC):
        self.enabled = enabled
        self.child = None
        self.next_check = 0
        self.idle_signature = idle_signature
        self.scheduler_file = Path(scheduler_file) if scheduler_file else None
        self.idle_sweep_sec = idle_sweep_sec
        self._launched_sig = None
        self._last_clean_sig = None
        self._next_safety_sweep = 0.0

    def _read_next_due_at(self):
        if self.scheduler_file is None or not self.scheduler_file.exists():
            return None
        try:
            data = _object(self.scheduler_file)
            val = data.get("next_due_at")
            return float(val) if val is not None else None
        except (OSError, ValueError, TypeError):
            return 0.0

    def tick(self, now=None, capture_status="idle", processing_pid=None, capture_slug=None, wall_now=None):
        now = time.monotonic() if now is None else now
        wall_now = time.time() if wall_now is None else wall_now
        if not self.enabled:
            return
        if self.child is not None:
            code = self.child.poll()
            if code is None:
                return
            if code:
                print(f"[Castanha] Rodada automática retornou {code}; pendências preservadas")
                self._last_clean_sig = None
            elif self.idle_signature is not None:
                try:
                    self._last_clean_sig = self.idle_signature(capture_status, capture_slug)
                except Exception:
                    self._last_clean_sig = self._launched_sig
                self._next_safety_sweep = now + self.idle_sweep_sec
            self.child = None
        # Gravação em curso não segura a fila: a nota de uma reunião anterior pronta na VPS saía só
        # depois da próxima reunião acabar (18/11: Daily pronta às 11h52, nota às 13h30).
        if now < self.next_check:
            return
        if capture_status == "processing":
            # Só recuperar automaticamente um finalizador comprovadamente morto.
            # Estado legado sem PID não distingue processo vivo de interrompido.
            if not isinstance(processing_pid, int) or processing_pid <= 0:
                return
            try:
                os.kill(processing_pid, 0)
                return
            except ProcessLookupError:
                pass
            except OSError:
                return
        cur_sig = None
        if self.idle_signature is not None:
            cur_sig = self.idle_signature(capture_status=capture_status, capture_slug=capture_slug)
            if self._last_clean_sig is not None and cur_sig == self._last_clean_sig and now < self._next_safety_sweep:
                next_due = self._read_next_due_at()
                if next_due is None or wall_now < next_due:
                    self.next_check = now + 30
                    return
        self.next_check = now + 30
        self._launched_sig = cur_sig
        try:
            self.child = subprocess.Popen(
                [sys.executable, "-B", "-m", "castanha.retry"],
                cwd=Path(__file__).resolve().parent.parent,
                stdin=subprocess.DEVNULL, start_new_session=True,
            )
        except OSError as exc:
            self._launched_sig = None
            print(f"[Castanha] Falha ao iniciar retomada ({type(exc).__name__}); nova tentativa em 30s")


def main():
    try:
        results = drain_queue()
        errors = sum(r.get("status") == "error" for r in results)
        if results:
            print(f"[Castanha] Retomada automática: {len(results)} itens, {errors} erros")
        return 1 if errors else 0
    except Exception as exc:
        print(f"[Castanha] Fila indisponível ({type(exc).__name__}); arquivos preservados")
        return 1


if __name__ == "__main__":
    sys.exit(main())
