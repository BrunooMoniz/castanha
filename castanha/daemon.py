"""Daemon de monitoramento em segundo plano (atualizador de status, relógio e calendário)."""

import datetime
import errno
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Set

from castanha.config import get_state_dir

from castanha.agenda import agenda_data_time, agenda_warning, collect_upcoming, next_timed
from castanha.config import load_config
from castanha.engine import CastanhaEngine, notify
from castanha.audio import read_audio_peak, capture_channel_peaks
from castanha.i18n import t
from castanha.state import StateManager
from castanha.retry import RetryScheduler, retry_work_signature
from castanha.storage import MeetingStorage

def pid_file():
    return get_state_dir() / "daemon.pid"


def running_daemon_pid():
    """PID do daemon vivo, ou None. Serve para não subir dois."""
    arquivo = pid_file()
    try:
        pid = int(arquivo.read_text(encoding="utf-8").strip())
    except Exception:
        return None
    if pid == os.getpid():
        return None
    try:
        os.kill(pid, 0)
    except OSError as e:
        if e.errno == errno.ESRCH:
            return None
        if e.errno == errno.EPERM:
            return pid  # existe, é de outro usuário
        return None
    return pid


def claim_pid_file() -> bool:
    """True se este processo virou O daemon.

    Dois daemons brigam pelo mesmo state.json e o mais velho vence por último:
    em 04/09 um daemon que subiu antes de um deploy ficou sobrescrevendo a
    agenda boa com a versão pobre, e a reunião do Bruno apareceu sem os
    participantes. Uma instância, sempre.
    """
    outro = running_daemon_pid()
    if outro is not None:
        print(t("daemon.already_running", pid=outro))
        return False
    arquivo = pid_file()
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    arquivo.write_text(str(os.getpid()), encoding="utf-8")
    return True


def release_pid_file() -> None:
    arquivo = pid_file()
    try:
        if arquivo.exists() and arquivo.read_text(encoding="utf-8").strip() == str(os.getpid()):
            arquivo.unlink()
    except Exception:
        pass


class CastanhaDaemon:
    def __init__(self):
        self.config = load_config()
        self.state_mgr = StateManager()
        self.engine = CastanhaEngine()
        self.running = True
        self.notified_meeting_uids: Set[str] = set()
        self._agenda_thread = None
        self._agenda_result = None
        self._agenda_lock = threading.Lock()
        storage = MeetingStorage()
        self.retry_scheduler = RetryScheduler(
            enabled=self.config.get("sync", {}).get("auto_retry_enabled", False),
            idle_signature=lambda capture_status="idle", capture_slug=None: retry_work_signature(
                storage, capture_status=capture_status, capture_slug=capture_slug),
            scheduler_file=storage.bronze_dir / ".sync-scheduler.json",
        )
        self._heartbeat_thread = None
        try:
            startup_delay = max(0.0, float((self.config.get("zinom") or {}).get("heartbeat_startup_delay_sec", 45)))
        except (TypeError, ValueError):
            startup_delay = 45.0
        self._next_heartbeat = time.time() + startup_delay

    def stop(self, *args):
        self.running = False

    def _start_agenda_refresh(self):
        """Busca a agenda fora do loop que projeta o áudio e o estado."""
        if self._agenda_thread and self._agenda_thread.is_alive():
            return

        def worker():
            try:
                result = (collect_upcoming(self.config), None)
            except Exception as error:
                result = ([], error)
            with self._agenda_lock:
                self._agenda_result = result

        self._agenda_thread = threading.Thread(target=worker, name="castanha-agenda", daemon=True)
        self._agenda_thread.start()

    def _take_agenda_result(self):
        with self._agenda_lock:
            result = self._agenda_result
            self._agenda_result = None
            return result

    def _apply_agenda_result(self, result):
        if result is None:
            return
        proximas, error = result
        if error is not None:
            # Uma falha de atualização não invalida a última agenda conhecida.
            # Preserva os eventos no painel e troca somente o aviso de saúde.
            print(t("daemon.calendar_error", error=error))
            self.state_mgr.write({"agenda_error": agenda_warning(self.config, error)})
            return
        try:
            proxima = next_timed(proximas)
            self.state_mgr.write({
                "next_meeting": proxima.to_dict() if proxima else None,
                "upcoming_meetings": [m.to_dict() for m in proximas],
                # Hora em que a agenda foi COLETADA (o snapshot compartilhado
                # pode ter minutos), não a hora em que o daemon a leu.
                "agenda_updated_at": agenda_data_time(self.config) or time.time(),
                "agenda_error": agenda_warning(self.config, error),
            })
            # O aviso é de cada reunião prestes a começar, não só da primeira
            # da lista: a primeira pode ser uma em andamento (ela fica até
            # acabar), e a emenda das 11:30 não pode ficar sem aviso por isso.
            now_utc = datetime.datetime.now(datetime.timezone.utc)
            notify_before_min = self.config.get("calendar", {}).get("notify_minutes_before", 2)
            for reuniao in proximas:
                if reuniao.all_day or reuniao.uid in self.notified_meeting_uids:
                    continue
                inicio = reuniao.start if reuniao.start.tzinfo else reuniao.start.replace(
                    tzinfo=datetime.timezone.utc)
                time_until = (inicio - now_utc).total_seconds()
                if 0 <= time_until <= (notify_before_min * 60):
                    self.notified_meeting_uids.add(reuniao.uid)
                    threading.Thread(
                        target=self._trigger_meeting_alert,
                        args=(reuniao,), daemon=True,
                        name=f"alert-{reuniao.uid}",
                    ).start()
        except Exception as error:
            print(t("daemon.calendar_error", error=error))
            self.state_mgr.write({"agenda_error": agenda_warning(self.config, error)})

    def _heartbeat_due(self, now: float) -> bool:
        z = self.config.get("zinom", {}) or {}
        try:
            intervalo = int(z.get("heartbeat_sec") or 0)
        except (TypeError, ValueError):
            intervalo = 0
        if intervalo <= 0 or not z.get("enabled") or not z.get("token"):
            return False
        if self._heartbeat_thread and self._heartbeat_thread.is_alive():
            return False
        return now >= self._next_heartbeat

    def _start_heartbeat(self, now: float) -> None:
        """Uma chamada leve (brain_status) para provar conexão e credencial.

        Sem isto, com a agenda lida do disco, o Castanha só fala com o Zinom
        quando há reunião para entregar: um token revogado ou um daemon parado
        só apareceriam na próxima reunião. Roda fora do laço, como a agenda.
        """
        z = self.config.get("zinom", {}) or {}
        intervalo = int(z.get("heartbeat_sec") or 0)
        # Falha tenta de novo em até 15 min; sucesso espera o intervalo inteiro.
        self._next_heartbeat = now + min(intervalo, 900)

        def worker():
            from castanha.zinom_adapter import ZinomMcpClient
            from castanha.zinom_calendar import motivo_curto
            try:
                client = ZinomMcpClient(z.get("endpoint", "https://zinom.ai/mcp"), z["token"])
                client.connect()
                client.call_tool("brain_status", {})
                self._next_heartbeat = time.time() + intervalo
            except Exception as error:  # noqa: BLE001 - o daemon segue
                print(f"[Castanha] Conferência com o Zinom falhou: {motivo_curto(error)}", file=sys.stderr)

        self._heartbeat_thread = threading.Thread(target=worker, name="castanha-heartbeat", daemon=True)
        self._heartbeat_thread.start()

    def run(self):
        signal.signal(signal.SIGINT, self.stop)
        signal.signal(signal.SIGTERM, self.stop)

        last_calendar_check = 0.0
        cal_cfg = self.config.get("calendar", {})
        poll_interval = cal_cfg.get("poll_interval_sec", 60)
        notify_before_min = cal_cfg.get("notify_minutes_before", 2)
        feeds = cal_cfg.get("feeds", [])
        zinom_cfg = cal_cfg.get("zinom", {}) or {}
        agenda_ligada = bool(cal_cfg.get("enabled", True)) and (
            bool(feeds) or bool(zinom_cfg.get("enabled", True))
        )

        while self.running:
            now = time.time()
            state = self.state_mgr.read()
            self._apply_agenda_result(self._take_agenda_result())
            self.retry_scheduler.tick(capture_status=state.get("status", "idle"),
                                      processing_pid=state.get("processing_pid"),
                                      capture_slug=state.get("capture_slug"))

            # 1. Atualizador de cronômetro durante gravação
            if state.get("status") == "recording":
                started_iso = state.get("started_at")
                if started_iso:
                    try:
                        started_dt = datetime.datetime.fromisoformat(started_iso)
                        now_dt = datetime.datetime.now(started_dt.tzinfo) if started_dt.tzinfo else datetime.datetime.now()
                        elapsed = int((now_dt - started_dt).total_seconds())
                        if elapsed != state.get("elapsed_seconds"):
                            self.state_mgr.write({"elapsed_seconds": max(0, elapsed)})
                    except Exception:
                        pass
                peak_path = state.get("audio_peak_path")
                peak = read_audio_peak(Path(peak_path)) if peak_path else None
                self.state_mgr.write({
                    "audio_peak": peak if peak is not None else 0.0,
                    "audio_peak_updated_at": now if peak is not None else 0.0,
                    **capture_channel_peaks(state),
                })
            elif any(state.get(field) for field in ("audio_peak", "mic_peak", "call_peak",
                     "audio_peak_updated_at", "mic_peak_updated_at", "call_peak_updated_at")):
                # Pause, processing e idle nunca deixam a última barra presa.
                self.state_mgr.write({"audio_peak": 0.0, "audio_peak_updated_at": 0.0,
                                      **capture_channel_peaks(state)})

            # Conferência com o Zinom (desligada por padrão).
            if self._heartbeat_due(now):
                self._start_heartbeat(now)

            # 2. Verificação periódica de calendário (iCal + contas Google do Zinom)
            if agenda_ligada and (now - last_calendar_check > poll_interval):
                last_calendar_check = now
                self._start_agenda_refresh()
                # Mantém a semântica do ciclo imediato quando a fonte retorna
                # rápido, mas nunca espera uma consulta bloqueada.
                if self._agenda_thread:
                    self._agenda_thread.join(timeout=0.02)
                    self._apply_agenda_result(self._take_agenda_result())

            time.sleep(0.25 if state.get("status") == "recording" else 1)

    def _trigger_meeting_alert(self, meeting):
        title = meeting.title
        conf_url = meeting.conference_url
        attendees = ", ".join([a.name for a in meeting.attendees[:3]]) or t("daemon.no_attendees")

        actions = [("record", t("daemon.action_record"))]
        if conf_url:
            actions.insert(0, ("join", t("daemon.action_join")))

        chosen = notify(
            t("daemon.meeting_soon_title", title=title),
            t("daemon.meeting_soon_body", attendees=attendees),
            actions=actions,
            timeout=15000,
        )

        if chosen == "join" and conf_url:
            subprocess.Popen(["xdg-open", conf_url])
            # Se configurado auto_record, inicia
            if self.config.get("calendar", {}).get("auto_record", False):
                self.engine.start_recording(meeting_event=meeting)
        elif chosen == "record":
            self.engine.start_recording(meeting_event=meeting)
            if conf_url:
                subprocess.Popen(["xdg-open", conf_url])

def run_daemon():
    if not claim_pid_file():
        return
    try:
        CastanhaDaemon().run()
    finally:
        release_pid_file()

if __name__ == "__main__":
    run_daemon()
