"""Retomada real em disco e transporte remoto isolado, sem conta ou áudio pessoal."""

import json
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from castanha.audio import ChannelLevels
from castanha.engine import CastanhaEngine
from castanha.storage import MeetingStorage
from castanha.sync import sync_meeting, sync_pending
from castanha.transcription import TranscriptionPending, TranscriptionResult, VpsSshTranscriber, get_transcriber
from castanha.zinom_adapter import ZinomAdapter, ZinomError


class ProcessDeath(BaseException):
    pass


class TestDurableJobs(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        config = self.root / 'config/castanha'
        config.mkdir(parents=True)
        base = self.root / 'meetings'
        (config / 'config.json').write_text(json.dumps({
            'storage': {'base_dir': str(base), 'bronze_dir': str(base / 'bronze'),
                        'silver_dir': str(base / 'silver'), 'gold_dir': str(base / 'gold')},
            'llm': {'provider': 'groq', 'api_key': ''}, 'zinom': {'enabled': False, 'token': ''},
            'transcription': {'groq_api_key': '', 'vps_ssh_host': ''},
        }))
        for patcher in (
            patch.dict('os.environ', {'XDG_CONFIG_HOME': str(self.root / 'config'),
                                     'XDG_STATE_HOME': str(self.root / 'state'),
                                     'CASTANHA_LANG': 'pt_BR'}),
            patch('castanha.engine.notify'),
            patch('castanha.engine.measure_channel_levels', return_value=[ChannelLevels(0, 'mic', -30, -10, False)]),
            patch('castanha.engine.probe_duration_seconds', return_value=30),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.engine = CastanhaEngine()
        source = self.root / 'volatile.ogg'
        source.write_bytes(b'original unique recording')
        self.engine.state_mgr.write({'status': 'recording', 'pid': None, 'audio_path': str(source),
                                     'current_meeting': {'title': 'Fixture'}, 'mode': 'mic-only'})
        self.source = source

    def transcription(self, text='Decisão preservada', provider='groq'):
        return TranscriptionResult(text, [], provider, {})

    def crash(self):
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.side_effect = ProcessDeath
            with self.assertRaises(ProcessDeath):
                self.engine.stop_recording()
        return self.engine.state_mgr.read()['capture_slug']

    def test_resume_after_process_death_without_original_or_duplicate_recording(self):
        slug = self.crash()
        self.source.unlink()
        # Nova instância, como após reiniciar a máquina; não depende do /tmp.
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.return_value = self.transcription()
            sync_meeting(slug, self.engine.storage)
            sync_meeting(slug, self.engine.storage)
            self.assertEqual(provider.return_value.transcribe.call_count, 1)
        bronze = self.engine.storage.bronze_dir / slug
        self.assertEqual((bronze / 'transcript_raw.txt').read_text(), 'Decisão preservada')
        self.assertEqual(len(self.engine.storage._read_bronze_metadata(slug)['recordings']), 1)
        self.assertEqual(len(list(bronze.glob('*.ogg'))), 1)

    def test_segment_provenance_survives_checkpoint_and_summary_retry(self):
        from castanha.transcription import Utterance
        result = TranscriptionResult(
            '[0.20s] Microfone local: decisão',
            [Utterance('Microfone local', 'decisão', 0.2, 1.3)],
            'fixture', {'channel_provenance': True})
        with patch('castanha.engine.get_transcriber') as provider, \
             patch.object(self.engine.summarizer, 'generate_silver', side_effect=ProcessDeath):
            provider.return_value.transcribe.return_value = result
            with self.assertRaises(ProcessDeath):
                self.engine.stop_recording()
        slug = self.engine.state_mgr.read()['capture_slug']
        bronze = self.engine.storage.bronze_dir / slug
        before = (bronze / 'transcript_segments.json').read_bytes()
        with patch('castanha.engine.get_transcriber') as provider:
            sync_meeting(slug, self.engine.storage)
            provider.assert_not_called()
        self.assertEqual(before, (bronze / 'transcript_segments.json').read_bytes())
        recording = json.loads(before)['recordings'][0]
        self.assertTrue(recording['channel_provenance'])
        self.assertEqual(recording['time_reference'], 'recording_start')
        self.assertEqual(recording['utterances'][0]['speaker'], 'Microfone local')
        self.assertEqual(recording['utterances'][0]['start'], 0.2)
        self.assertTrue(recording['source_sha256'])

    def test_channel_origin_and_hashes_reach_the_bronze_envelope(self):
        from castanha.channel_transcription import ChannelUtterance
        falas = [ChannelUtterance('Microfone local', 'decisão local', 0.2, 1.3,
                                  0, 'microfone_local', 'sha-origem', 'sha-canal-0'),
                 ChannelUtterance('Áudio do sistema', 'resposta remota', 0.4, 1.9,
                                  1, 'audio_sistema', 'sha-origem', 'sha-canal-1')]
        canais = [{'channel': 0, 'origin': 'microfone_local', 'label': 'Microfone local',
                   'provider': 'fixture', 'silent': False, 'channel_sha256': 'sha-canal-0',
                   'utterance_count': 1},
                  {'channel': 1, 'origin': 'audio_sistema', 'label': 'Áudio do sistema',
                   'provider': 'fixture', 'silent': False, 'channel_sha256': 'sha-canal-1',
                   'utterance_count': 1}]
        result = TranscriptionResult(
            '[0.20s] Microfone local: decisão local\n[0.40s] Áudio do sistema: resposta remota',
            falas, 'fixture', {'channel_provenance': True, 'identity_inferred': False,
                               'channels': canais, 'utterance_count': 2})
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.return_value = result
            slug = self.engine.stop_recording()['result']['slug']
        bronze = self.engine.storage.bronze_dir / slug
        gravacao = json.loads((bronze / 'transcript_segments.json').read_text())['recordings'][0]
        metadata = self.engine.storage._read_bronze_metadata(slug)
        self.assertTrue(gravacao['channel_provenance'])
        self.assertEqual(gravacao['utterance_count'], len(gravacao['utterances']))
        self.assertEqual([u['origin'] for u in gravacao['utterances']],
                         ['microfone_local', 'audio_sistema'])
        self.assertEqual([u['channel'] for u in gravacao['utterances']], [0, 1])
        self.assertEqual([u['start'] for u in gravacao['utterances']], [0.2, 0.4])
        self.assertEqual({u['channel_sha256'] for u in gravacao['utterances']},
                         {'sha-canal-0', 'sha-canal-1'})
        self.assertEqual([c['origin'] for c in gravacao['channels']],
                         ['microfone_local', 'audio_sistema'])
        # O hash da gravação vem do job em disco, não do que o provedor afirmou.
        self.assertEqual(gravacao['source_sha256'], metadata['recordings'][0]['sha256'])
        self.assertEqual([o['origin'] for o in metadata['recordings'][0]['origins']],
                         ['microfone_local', 'audio_sistema'])
        # Nenhuma fala recebe nome: só as duas origens técnicas aparecem.
        self.assertEqual({u['speaker'] for u in gravacao['utterances']},
                         {'Microfone local', 'Áudio do sistema'})

    def gravacao_estereo(self):
        """Estéreo real: o módulo por canal roda FFmpeg de verdade sobre ele."""
        caminho = self.root / 'estereo.wav'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                        'aevalsrc=0.2*sin(2*PI*440*t)|0.3*sin(2*PI*880*t):d=1:s=16000',
                        str(caminho)], check=True, capture_output=True)
        return caminho

    def engine_por_canal(self):
        """Liga a flag no arquivo de config: é assim que o daemon a enxerga."""
        arquivo = self.root / 'config/castanha/config.json'
        config = json.loads(arquivo.read_text())
        config['transcription']['por_canal'] = True
        arquivo.write_text(json.dumps(config))
        engine = CastanhaEngine()
        self.assertTrue(engine._por_canal())
        engine.state_mgr.write({'status': 'recording', 'pid': None,
                                'audio_path': str(self.gravacao_estereo()),
                                'current_meeting': {'title': 'Fixture'}, 'mode': 'dual'})
        return engine

    def test_channel_flag_is_off_by_default_and_sends_the_whole_recording(self):
        recebidos = []
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.side_effect = (
                lambda path, mode='dual': recebidos.append(Path(path))
                or self.transcription())
            self.engine.stop_recording()
        self.assertFalse(self.engine._por_canal())
        self.assertEqual([p.suffix for p in recebidos], ['.ogg'])
        self.assertFalse(any(p.name.startswith('channel-') for p in recebidos))

    def test_channel_flag_sends_each_origin_apart_and_resumes_only_the_pending_one(self):
        from castanha.transcription import Utterance
        engine = self.engine_por_canal()
        chamadas, duracoes, falhar = [], [], {1}

        class Provedor:
            def transcribe(_self, path, mode='dual'):
                canal = int(Path(path).stem[-1])
                chamadas.append((canal, Path(path).suffix))
                if canal in falhar:
                    raise RuntimeError('provedor caiu no canal remoto')
                texto = f'fala do canal {canal}'
                return TranscriptionResult(
                    texto, [Utterance('Falante', texto, 0.1 * canal, 1.0)], 'fixture', {})

        def escolher(estimated_duration_sec=60):
            duracoes.append(estimated_duration_sec)
            return Provedor()

        with patch('castanha.engine.get_transcriber', side_effect=escolher):
            resultado = engine.stop_recording()
        # O canal 1 caiu: a reunião fica pendente, com o canal 0 já pago no checkpoint.
        self.assertEqual(resultado['status'], 'partial')
        self.assertEqual(chamadas, [(0, '.flac'), (1, '.flac')])
        slug = resultado['result']['slug']
        bronze = engine.storage.bronze_dir / slug
        checkpoints = sorted(p.name for p in (bronze / '.channels').rglob('*.json'))
        self.assertEqual(checkpoints, ['channel-0.json'])

        falhar.clear()
        with patch('castanha.engine.get_transcriber', side_effect=escolher):
            sync_meeting(slug, engine.storage)
        # Só o canal que faltava é enviado de novo; o canal 0 não é recobrado.
        self.assertEqual(chamadas, [(0, '.flac'), (1, '.flac'), (1, '.flac')])
        # Orçamento por canal: a duração consultada é a do canal, não da reunião.
        for medida in duracoes:
            self.assertAlmostEqual(medida, 1.0, delta=0.2)
        gravacao = json.loads(
            (bronze / 'transcript_segments.json').read_text())['recordings'][0]
        self.assertTrue(gravacao['channel_provenance'])
        self.assertEqual([u['origin'] for u in gravacao['utterances']],
                         ['microfone_local', 'audio_sistema'])
        self.assertEqual([u['speaker'] for u in gravacao['utterances']],
                         ['Microfone local', 'Áudio do sistema'])
        self.assertEqual(gravacao['utterance_count'], 2)
        self.assertEqual([c['origin'] for c in gravacao['channels']],
                         ['microfone_local', 'audio_sistema'])
        texto = (bronze / 'transcript_raw.txt').read_text()
        self.assertIn('Microfone local: fala do canal 0', texto)
        self.assertIn('Áudio do sistema: fala do canal 1', texto)

    def test_channel_path_keeps_the_audio_pending_when_only_the_vps_answers(self):
        from tests.test_vps_channel_transport import TEST_CONTRACT
        engine = self.engine_por_canal()
        real_run = subprocess.run

        def offline(args, **kwargs):
            if args[0] in ('ssh', 'scp'):
                raise subprocess.TimeoutExpired(args[0], kwargs['timeout'])
            return real_run(args, **kwargs)

        with patch('castanha.engine.get_transcriber',
                   side_effect=lambda estimated_duration_sec=60: VpsSshTranscriber('host-de-teste', TEST_CONTRACT)), \
             patch('castanha.transcription.subprocess.run', side_effect=offline):
            resultado = engine.stop_recording()
            slug = resultado['result']['slug']
            retry = engine.reprocess_meeting(slug)
        self.assertEqual(resultado['status'], 'partial')
        self.assertEqual(retry['status'], 'partial')
        bronze = engine.storage.bronze_dir / slug
        # Transporte indisponível mantém original e job recuperáveis, sem checkpoint falso.
        self.assertFalse(list((bronze / '.channels').rglob('*.json')))
        job = json.loads(next((bronze / '.jobs').glob('*.json')).read_text())
        self.assertEqual(job['stage'], 'pending')
        self.assertTrue(Path(job['audio_path']).exists())
        self.assertIsNone(resultado['result']['transcription_error'])
        self.assertTrue(resultado['result']['transcription_pending'])
        self.assertIn('SSH', resultado['result']['transcription_pending_reason'] or '')

    def test_all_summary_stages_receive_channel_identity_guardrail(self):
        from castanha import summarizer
        for name in ('PARTIAL', 'COMBINE', 'SILVER', 'GOLD'):
            prompt = getattr(summarizer, name + '_SYSTEM_PROMPT')
            self.assertIn(summarizer.CHANNEL_GROUNDING, prompt)

    def test_stop_resume_uses_bronze_if_temporary_audio_disappears(self):
        slug = self.crash()
        self.source.unlink()
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.return_value = self.transcription()
            result = self.engine.stop_recording()
        self.assertEqual(result['result']['slug'], slug)
        self.assertEqual(len(self.engine.storage.list_meeting_recordings(slug)), 1)
        self.assertEqual(self.engine.state_mgr.read()['status'], 'idle')

    def test_retry_button_resumes_new_jobs_and_unblocks_recording(self):
        slug = self.crash()
        self.source.unlink()
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.return_value = self.transcription()
            self.engine.reprocess_meeting(slug)
            self.engine.reprocess_meeting(slug)
            self.assertEqual(provider.return_value.transcribe.call_count, 1)
        self.assertEqual(self.engine.state_mgr.read()['status'], 'idle')
        self.assertEqual((self.engine.storage.bronze_dir / slug / 'transcript_raw.txt').read_text(),
                         'Decisão preservada')

    def test_resume_after_transcription_checkpoint_does_not_transcribe_twice(self):
        with patch('castanha.engine.get_transcriber') as provider, \
             patch.object(self.engine.summarizer, 'generate_silver', side_effect=ProcessDeath):
            provider.return_value.transcribe.return_value = self.transcription()
            with self.assertRaises(ProcessDeath):
                self.engine.stop_recording()
        slug = self.engine.state_mgr.read()['capture_slug']
        with patch('castanha.engine.get_transcriber') as provider:
            sync_pending(storage=self.engine.storage)
            provider.assert_not_called()
        self.assertEqual((self.engine.storage.bronze_dir / slug / 'transcript_raw.txt').read_text(), 'Decisão preservada')

    def test_provider_selection_and_vps_fallback_keep_pending_state(self):
        with patch('castanha.engine.get_transcriber', side_effect=TranscriptionPending('seleção aguardando')):
            text, provider, error = self.engine._transcribe_with_fallback(self.source, 'mic_only', 1)
        self.assertEqual((text, provider), ('', 'pending'))
        self.assertIn('seleção aguardando', error)

        primary = Mock()
        primary.transcribe.side_effect = RuntimeError('provedor primário indisponível')
        self.engine.config['transcription']['vps_ssh_host'] = 'host-teste'
        with patch('castanha.engine.get_transcriber', return_value=primary), \
             patch('castanha.transcription.VpsSshTranscriber') as vps:
            vps.return_value.transcribe.side_effect = TranscriptionPending('VPS aguardando')
            text, provider, error = self.engine._transcribe_with_fallback(self.source, 'mic_only', 1)
        self.assertEqual((text, provider), ('', 'pending'))
        self.assertIn('VPS aguardando', error)

    def test_orphan_job_recovers_if_process_dies_before_metadata_publish(self):
        slug = self.crash()
        (self.engine.storage.bronze_dir / slug / 'metadata.json').unlink()
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.return_value = self.transcription()
            self.assertEqual(len(sync_pending(storage=self.engine.storage)), 1)
        self.assertEqual(self.engine.storage._read_bronze_metadata(slug)['title'], 'Fixture')

    def test_remote_pending_returns_promptly_and_is_retried(self):
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.side_effect = [
                TranscriptionPending('Aguardando VPS, primeira consulta'),
                TranscriptionPending('Aguardando VPS, segunda consulta'),
                self.transcription(),
            ]
            first = self.engine.stop_recording()
            self.assertEqual(first['status'], 'partial')
            slug = first['result']['slug']
            metadata = self.engine.storage._read_bronze_metadata(slug)
            self.assertEqual(metadata['processing_status'], 'pending')
            self.assertEqual(metadata['transcription_provider'], 'pending')
            self.assertIsNone(metadata['transcription_error'])
            self.assertTrue(metadata['transcription_pending'])
            self.assertIn('Aguardando VPS', metadata['transcription_pending_reason'])
            self.assertTrue(first['result']['transcription_pending'])
            job_path = next((self.engine.storage.bronze_dir / slug / '.jobs').glob('*.json'))
            first_job = json.loads(job_path.read_text())
            original_path = Path(first_job['audio_path'])
            original_bytes = original_path.read_bytes()

            second = self.engine.process_pending(slug)
            second_job = json.loads(job_path.read_text())
            self.assertEqual(second['result']['transcription_provider'], 'pending')
            self.assertTrue(second['result']['transcription_pending'])
            self.assertEqual(second_job['id'], first_job['id'])
            self.assertEqual(second_job['sha256'], first_job['sha256'])
            self.assertEqual(original_path.read_bytes(), original_bytes)

            third = self.engine.process_pending(slug)
            self.assertEqual(third['result']['transcription_provider'], 'groq')
            self.assertFalse(third['result'].get('transcription_pending', False))
            final_job = json.loads(job_path.read_text())
            self.assertEqual(final_job['id'], first_job['id'])
            self.assertEqual(final_job['sha256'], first_job['sha256'])
            self.assertEqual(original_path.read_bytes(), original_bytes)
            self.assertEqual(provider.return_value.transcribe.call_count, 3)
            self.assertEqual(self.engine.storage._read_bronze_metadata(slug)['processing_status'], 'complete')

    def test_legacy_retry_marks_recording_pending_until_provider_finishes(self):
        slug = '2026-09-08_1200_legacy-pending'
        bronze = self.engine.storage.bronze_dir / slug
        bronze.mkdir(parents=True)
        audio = bronze / 'audio.ogg'
        audio.write_bytes(b'legacy-original')
        self.engine.config['transcription']['por_canal'] = True
        self.engine.storage.write_bronze_metadata(slug, {
            'slug': slug, 'title': 'Legacy', 'mode': 'mic_only',
            'recordings': [{'id': 'audio.ogg', 'filename': 'audio.ogg', 'path': str(audio),
                            'transcribed': False, 'duration_seconds': 1}],
        })
        original = audio.read_bytes()
        with patch.object(self.engine, '_transcrever_por_canal') as transcribe_channels, \
             patch.object(self.engine.summarizer, 'generate_silver', return_value='## Resumo\n\nFala'), \
             patch.object(self.engine.summarizer, 'generate_gold', return_value={'facts': []}):
            transcribe_channels.side_effect = [
                TranscriptionPending('VPS ainda processando, primeira consulta'),
                TranscriptionPending('VPS ainda processando, segunda consulta'),
                self.transcription()
            ]
            first = self.engine.reprocess_meeting(slug)
            meta = self.engine.storage._read_bronze_metadata(slug)
            rec = meta['recordings'][0]
            self.assertEqual(first['result']['transcription_provider'], 'pending')
            self.assertTrue(first['result']['transcription_pending'])
            self.assertEqual(meta['transcription_provider'], 'pending')
            self.assertIsNone(meta['transcription_error'])
            self.assertEqual(rec['transcription_provider'], 'pending')
            self.assertIsNone(rec['transcription_error'])
            self.assertTrue(rec['transcription_pending'])
            self.assertEqual(audio.read_bytes(), original)

            second = self.engine.reprocess_meeting(slug)
            self.assertEqual(second['result']['transcription_provider'], 'pending')
            self.assertTrue(second['result']['transcription_pending'])
            self.assertEqual(audio.read_bytes(), original)

            third = self.engine.reprocess_meeting(slug)
            self.assertEqual(third['result']['transcription_provider'], 'groq')
            self.assertFalse(third['result']['transcription_pending'])
            self.assertEqual(transcribe_channels.call_count, 3)
            self.assertEqual(audio.read_bytes(), original)

    def test_legacy_partial_transcription_does_not_publish_or_replace_existing_receipt(self):
        slug = '2026-09-08_1200_legacy-partial'
        bronze = self.engine.storage.bronze_dir / slug
        bronze.mkdir(parents=True)
        audio_paths = [bronze / 'audio-1.ogg', bronze / 'audio-2.ogg']
        for path in audio_paths:
            path.write_bytes(path.name.encode())
        previous_receipt = {'status': 'ok', 'remember_id': 'conversation:old'}
        self.engine.config['transcription']['por_canal'] = True
        self.engine.storage.write_bronze_metadata(slug, {
            'slug': slug, 'title': 'Legacy', 'mode': 'mic_only', 'zinom': previous_receipt,
            'recordings': [{'id': p.name, 'filename': p.name, 'path': str(p),
                            'transcribed': False, 'duration_seconds': 1} for p in audio_paths],
        })
        silver = self.engine.storage.silver_dir / f'{slug}.md'
        gold = self.engine.storage.gold_dir / f'{slug}.json'
        silver.write_text('Nota entregue anteriormente')
        gold.write_text('{"facts": []}')
        originals = {p: p.read_bytes() for p in [*audio_paths, silver, gold]}
        with patch.object(self.engine, '_transcrever_por_canal', side_effect=[
                self.transcription('Primeira origem'), TranscriptionPending('Segunda origem na VPS')]) as transcribe, \
             patch.object(self.engine.summarizer, 'generate_silver') as summarize, \
             patch.object(self.engine.zinom, 'ingest_meeting') as ingest:
            result = self.engine.reprocess_meeting(slug)
            self.assertEqual(result['result']['zinom']['status'], 'pending')
            self.assertIn('Segunda origem na VPS', result['result']['zinom']['reason'])
            self.assertEqual(transcribe.call_count, 2)
            summarize.assert_not_called()
            ingest.assert_not_called()
        self.assertEqual(self.engine.storage._read_bronze_metadata(slug)['zinom'], previous_receipt)
        self.assertEqual({p: p.read_bytes() for p in originals}, originals)
        self.assertIn('Primeira origem', self.engine.storage.read_transcript(slug))
        # Uma instância nova da fila automática também retoma a origem pendente,
        # em vez de reenviar a nota antiga e zerar o backoff.
        from castanha.retry import drain_queue
        config_path = self.root / 'config/castanha/config.json'
        config = json.loads(config_path.read_text())
        config['transcription']['por_canal'] = True
        config_path.write_text(json.dumps(config))
        with patch('castanha.engine.CastanhaEngine._transcrever_por_canal',
                   side_effect=TranscriptionPending('Segunda origem na VPS')) as transcribe, \
             patch('castanha.summarizer.MeetingSummarizer.generate_silver') as summarize, \
             patch('castanha.zinom_adapter.ZinomAdapter.ingest_meeting') as ingest:
            queued = drain_queue(self.engine.storage, now=1000)
            self.assertEqual([r['status'] for r in queued], ['pending'])
            transcribe.assert_called_once()
            summarize.assert_not_called()
            ingest.assert_not_called()
            self.assertEqual(drain_queue(self.engine.storage, now=1001), [])
        self.assertEqual(self.engine.storage._read_bronze_metadata(slug)['zinom'], previous_receipt)
        self.assertEqual({p: p.read_bytes() for p in originals}, originals)
        with patch.object(self.engine, '_transcrever_por_canal', return_value=self.transcription('Segunda origem')) as transcribe, \
             patch.object(self.engine.summarizer, 'generate_silver', return_value='Resumo integral') as summarize, \
             patch.object(self.engine.summarizer, 'generate_gold', return_value={'facts': []}), \
             patch.object(self.engine.zinom, 'ingest_meeting', return_value=previous_receipt) as ingest:
            resumed = self.engine.reprocess_meeting(slug)
            self.assertFalse(resumed['result']['transcription_pending'])
            self.assertEqual(transcribe.call_count, 1)
            self.assertIn('Primeira origem', summarize.call_args.args[1])
            self.assertIn('Segunda origem', summarize.call_args.args[1])
            ingest.assert_called_once()

    def test_legacy_summary_pending_sync_resumes_summary_without_retranscribing(self):
        from castanha.summarizer import LlmUnavailable
        slug = '2026-09-08_1200_legacy-summary'
        bronze = self.engine.storage.bronze_dir / slug
        bronze.mkdir(parents=True)
        audio = bronze / 'audio.ogg'
        audio.write_bytes(b'legacy-original')
        (bronze / 'transcript_raw.txt').write_text('Texto completo já transcrito')
        previous = {'status': 'ok', 'remember_id': 'conversation:old'}
        self.engine.storage.write_bronze_metadata(slug, {
            'slug': slug, 'title': 'Legacy', 'mode': 'mic_only', 'zinom': previous,
            'summary_status': 'pending', 'transcription_provider': 'groq',
            'recordings': [{'id': audio.name, 'filename': audio.name, 'path': str(audio),
                            'transcribed': True, 'transcription_provider': 'groq', 'duration_seconds': 1}],
        })
        with patch('castanha.engine.get_transcriber') as transcribe, \
             patch('castanha.summarizer.MeetingSummarizer.generate_silver',
                   side_effect=LlmUnavailable('Resumo remoto em andamento')), \
             patch('castanha.zinom_adapter.ZinomAdapter.ingest_meeting') as ingest:
            result = sync_meeting(slug, self.engine.storage)
            self.assertEqual(result['status'], 'pending')
            transcribe.assert_not_called()
            ingest.assert_not_called()
        self.assertEqual(self.engine.storage._read_bronze_metadata(slug)['zinom'], previous)
        with patch('castanha.engine.get_transcriber') as transcribe, \
             patch('castanha.summarizer.MeetingSummarizer.generate_silver', return_value='Resumo completo'), \
             patch('castanha.summarizer.MeetingSummarizer.generate_gold', return_value={'facts': []}), \
             patch('castanha.zinom_adapter.ZinomAdapter.ingest_meeting', return_value=previous) as ingest:
            resumed = sync_meeting(slug, self.engine.storage)
            self.assertEqual(resumed['status'], 'ok')
            transcribe.assert_not_called()
            ingest.assert_called_once()
        self.assertNotIn('summary_status', self.engine.storage._read_bronze_metadata(slug))
        self.assertEqual(audio.read_bytes(), b'legacy-original')

    def test_mock_append_is_excluded_while_preserving_real_recording(self):
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.return_value = self.transcription()
            slug = self.engine.stop_recording()['result']['slug']
        self.engine.state_mgr.write({'status': 'recording', 'audio_path': str(self.source),
                                     'target_meeting_slug': slug, 'current_meeting': {'title': 'Fixture'}})
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.return_value = self.transcription('Simulação', 'mock')
            self.engine.stop_recording()
        metadata = self.engine.storage._read_bronze_metadata(slug)
        adapter = ZinomAdapter()
        adapter.enabled, adapter.token = True, 'fixture-token'
        with patch('castanha.zinom_adapter.ZinomMcpClient') as client:
            result = adapter.ingest_meeting(metadata, 'nota', {'facts': []})
        transcript = (self.engine.storage.bronze_dir / slug / 'transcript_raw.txt').read_text()
        self.assertNotIn('Simulação', transcript)
        self.assertIn('Decisão preservada', transcript)
        self.assertEqual([r['transcription_provider'] for r in metadata['recordings']], ['groq', 'mock'])
        self.assertEqual(metadata['transcription_provider'], 'groq')
        self.assertEqual(len(metadata['memory_recording_ids']), 1)

    def test_silent_append_does_not_erase_earlier_valid_audio(self):
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.return_value = self.transcription()
            slug = self.engine.stop_recording()['result']['slug']
        self.engine.state_mgr.write({'status': 'recording', 'audio_path': str(self.source),
                                     'target_meeting_slug': slug, 'current_meeting': {'title': 'Fixture'}})
        with patch('castanha.engine.measure_channel_levels', return_value=[ChannelLevels(0, 'mic', -99, -99, True)]), \
             patch('castanha.engine.get_transcriber') as provider:
            self.engine.stop_recording()
            provider.assert_not_called()
        metadata = self.engine.storage._read_bronze_metadata(slug)
        self.assertEqual(metadata['audio_status'], 'ok')
        self.assertEqual(metadata['transcription_provider'], 'groq')
        self.assertEqual([r['audio_status'] for r in metadata['recordings']], ['ok', 'sem_audio'])
        self.assertEqual((self.engine.storage.bronze_dir / slug / 'transcript_raw.txt').read_text(), 'Decisão preservada')

    def test_real_append_after_mock_keeps_mock_out_of_real_transcript(self):
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.return_value = self.transcription('SIMULACAO NAO E FATO', 'mock')
            slug = self.engine.stop_recording()['result']['slug']
        self.engine.state_mgr.write({'status': 'recording', 'audio_path': str(self.source),
                                     'target_meeting_slug': slug, 'current_meeting': {'title': 'Fixture'}})
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.return_value = self.transcription()
            self.engine.stop_recording()
        metadata = self.engine.storage._read_bronze_metadata(slug)
        self.assertEqual([r['transcription_provider'] for r in metadata['recordings']], ['mock', 'groq'])
        self.assertEqual(metadata['transcription_provider'], 'groq')
        self.assertEqual(len(metadata['memory_recording_ids']), 1)
        bronze = self.engine.storage.bronze_dir / slug
        self.assertEqual((bronze / 'transcript_raw.txt').read_text(), 'Decisão preservada')
        self.assertTrue(any('SIMULACAO NAO E FATO' in p.read_text() for p in (bronze / '.jobs').glob('*.json')))
        adapter = ZinomAdapter()
        adapter.enabled, adapter.token = True, 'fixture-token'
        silver = (self.engine.storage.silver_dir / f'{slug}.md').read_text()
        with patch('castanha.zinom_adapter.ZinomMcpClient') as client:
            client.return_value.call_tool.return_value = {'content': [{'type': 'text', 'text': '{"source_id":"fixture"}'}]}
            result = adapter.ingest_meeting(metadata, silver, {'facts': []})
            self.assertNotIn('SIMULACAO NAO E FATO', str(client.return_value.call_tool.call_args_list))
        self.assertEqual(result['status'], 'ok')

    def test_pending_facts_keep_original_hash_and_note_receipt_across_sync(self):
        self.engine.zinom.enabled, self.engine.zinom.token = True, 'fixture-token'
        fact = {'subject': 'Projeto', 'predicate': 'usa', 'object': 'Python'}
        with patch('castanha.engine.get_transcriber') as provider, \
             patch('castanha.summarizer.MeetingSummarizer.generate_gold', return_value={'facts': [fact]}), \
             patch('castanha.zinom_adapter.ZinomMcpClient') as client:
            provider.return_value.transcribe.return_value = self.transcription()
            client.return_value.call_tool.return_value = {'content': [{'type': 'text', 'text': '{"source_id":"conversation:fixture"}'}]}
            result = self.engine.stop_recording()
        self.assertEqual(result['status'], 'partial')
        slug = result['result']['slug']
        meta = self.engine.storage._read_bronze_metadata(slug)
        self.assertEqual(meta['zinom']['facts_pending'], [fact])
        self.assertEqual(meta['zinom']['source']['slug'], slug)
        self.assertEqual(meta['zinom']['source']['remember_id'], 'conversation:fixture')
        self.assertEqual(meta['zinom']['source']['recordings'][0]['sha256'], meta['recordings'][0]['sha256'])
        self.assertEqual(len(meta['recordings'][0]['sha256']), 64)
        self.assertEqual(meta['zinom']['facts_status'], 'pending_lineage')
        self.assertEqual(meta['zinom']['status'], 'pending')
        calls = client.return_value.call_tool.call_args_list
        self.assertEqual([call.args[0] for call in calls], ['remember'])
        with patch('castanha.sync.ZinomAdapter', return_value=self.engine.zinom), \
             patch('castanha.zinom_adapter.ZinomMcpClient') as client:
            client.return_value.call_tool.return_value = {'content': [{'type': 'text', 'text': '{"source_id":"conversation:fixture"}'}]}
            sync_meeting(slug, self.engine.storage)
            self.assertEqual([call.args[0] for call in client.return_value.call_tool.call_args_list], ['brain_update'])
        sync_meeting(slug, self.engine.storage)  # Credencial desabilitada: preserva recibo e fatos.
        meta = self.engine.storage._read_bronze_metadata(slug)
        self.assertEqual(meta['zinom']['facts_pending'], [fact])
        self.assertEqual(meta['zinom']['source']['remember_id'], 'conversation:fixture')
        self.assertEqual(meta['zinom']['facts_status'], 'pending_lineage')

    def test_backlog_over_twenty_drains_including_old_items(self):
        storage = self.engine.storage
        for i in range(45):
            bronze = storage.bronze_dir / f'meeting-{i:03}'
            bronze.mkdir()
            (bronze / 'metadata.json').write_text(json.dumps({
                'audio_status': 'ok', 'transcription_provider': 'groq',
                'zinom': {'status': 'ok' if i < 20 else 'pending'},
            }))
            (storage.silver_dir / f'{bronze.name}.md').write_text('Nota')
        with patch('castanha.sync.ZinomAdapter') as adapter:
            adapter.return_value.ingest_meeting.return_value = {'status': 'ok', 'remember': {'id': 'fixture-id'}}
            self.assertEqual(len(sync_pending(limit=20, storage=storage)), 20)
            self.assertEqual(len(sync_pending(limit=20, storage=storage)), 5)
            self.assertEqual(sync_pending(storage=storage), [])

    def test_channel_incomplete_text_never_reaches_silver_or_gold(self):
        from castanha.transcription import Utterance
        engine = self.engine_por_canal()
        with patch('castanha.engine.get_transcriber') as provider, \
             patch.object(engine.summarizer, 'generate_silver') as silver, \
             patch.object(engine.summarizer, 'generate_gold') as gold, \
             patch.object(engine.zinom, 'ingest_meeting') as ingest:
            provider.return_value.transcribe.return_value = TranscriptionResult(
                'fala MARCADOR_PERDIDO', [Utterance('X', 'fala', 0, 0.5)], 'fixture', {})
            result = engine.stop_recording()
        self.assertEqual(result['status'], 'partial')
        self.assertIn('Texto integral', result['result']['transcription_error'])
        silver.assert_not_called()
        gold.assert_not_called()
        ingest.assert_not_called()
        bronze = engine.storage.bronze_dir / result['result']['slug']
        self.assertFalse(list((bronze / '.channels').rglob('*.json')))

    def test_engine_carries_stereo_mic_only_policy_to_bronze(self):
        from castanha.transcription import Utterance
        engine = self.engine_por_canal()
        engine.state_mgr.write({'mode': 'mic_only'})
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.return_value = TranscriptionResult(
                'fala', [Utterance('Nome não comprovado', 'fala', 0, 0.5)], 'fixture', {})
            result = engine.stop_recording()
        bronze = engine.storage.bronze_dir / result['result']['slug']
        record = json.loads((bronze / 'transcript_segments.json').read_text())['recordings'][0]
        self.assertEqual(record['capture_mode'], 'mic_only')
        self.assertEqual({s['origin'] for s in record['utterances']}, {'gravacao_microfone'})
        self.assertNotIn('Áudio do sistema', (bronze / 'transcript_raw.txt').read_text())

    def two_jobs(self, *, first_status='desconhecido', first_stage='done', first_error=None):
        """Dois jobs em disco: fala/pendência antiga e silêncio posterior."""
        slug = self.crash()
        bronze = self.engine.storage.bronze_dir / slug
        first_path = next((bronze / '.jobs').glob('*.json'))
        first = json.loads(first_path.read_text())
        first.update(stage=first_stage, transcript='Fala antiga preservada' if first_stage == 'done' else '',
                     provider='groq' if first_stage == 'done' else 'failed',
                     audio_status=first_status, error=first_error, recorded_at='2026-09-05T10:00:00Z')
        first_path.write_text(json.dumps(first))
        second = {**first, 'id': 'second', 'stage': 'done', 'transcript': '',
                  'provider': 'nenhum (áudio em silêncio)', 'audio_status': 'sem_audio',
                  'error': None, 'recorded_at': '2026-09-05T11:00:00Z'}
        (bronze / '.jobs/second.json').write_text(json.dumps(second))
        return slug, bronze, first_path

    def test_real_speech_with_unknown_measurement_beats_later_silence(self):
        slug, bronze, _ = self.two_jobs()
        result = self.engine.process_pending(slug)
        meta = json.loads((bronze / 'metadata.json').read_text())
        self.assertEqual(meta['transcription_provider'], 'groq')
        self.assertEqual(meta['audio_status'], 'desconhecido')
        self.assertEqual(meta['processing_status'], 'complete')
        self.assertEqual(result['result']['transcription_provider'], 'groq')
        self.assertIn('Fala antiga', (bronze / 'transcript_raw.txt').read_text())

    def test_old_pending_and_error_survive_later_silent_job(self):
        slug, bronze, _ = self.two_jobs(first_stage='pending', first_error='erro antigo')
        with patch('castanha.engine.get_transcriber') as provider:
            provider.return_value.transcribe.side_effect = TranscriptionPending('erro persistente')
            result = self.engine.process_pending(slug)
        meta = json.loads((bronze / 'metadata.json').read_text())
        self.assertEqual(meta['transcription_provider'], 'pending')
        self.assertEqual(meta['audio_status'], 'desconhecido')
        self.assertEqual(meta['processing_status'], 'pending')
        self.assertIsNone(meta['transcription_error'])
        self.assertTrue(meta['transcription_pending'])
        self.assertIn('erro persistente', meta['transcription_pending_reason'])
        self.assertTrue(result['result']['transcription_pending'])
        self.assertIn('erro persistente', result['result']['transcription_pending_reason'])
        self.assertEqual(result['status'], 'partial')

    def test_error_on_previously_completed_job_is_not_cleared_by_next_job(self):
        slug, bronze, _ = self.two_jobs(first_status='ok', first_error='erro persistido')
        result = self.engine.process_pending(slug)
        meta = json.loads((bronze / 'metadata.json').read_text())
        self.assertEqual(meta['transcription_provider'], 'groq')
        self.assertEqual(meta['audio_status'], 'ok')
        self.assertEqual(meta['processing_status'], 'pending')
        self.assertIn('erro persistido', result['result']['transcription_error'])

    def test_invalid_recorded_at_is_refused_without_mutating_jobs(self):
        slug = self.crash()
        bronze = self.engine.storage.bronze_dir / slug
        path = next((bronze / '.jobs').glob('*.json'))
        original = json.loads(path.read_text())
        for value in (None, 1, 'not-a-date', '2026-09-05', '2026-99-05T00:00:00'):
            with self.subTest(recorded_at=value):
                path.write_text(json.dumps({**original, 'recorded_at': value}))
                before = path.read_bytes()
                with patch.object(self.engine.summarizer, 'generate_silver') as silver, \
                     patch('castanha.engine.get_transcriber') as provider:
                    with self.assertRaisesRegex(ValueError, 'recorded_at'):
                        self.engine.process_pending(slug)
                self.assertEqual(path.read_bytes(), before)
                provider.assert_not_called()
                silver.assert_not_called()

    def test_multiple_jobs_order_by_absolute_recorded_at_without_fake_time_offsets(self):
        slug, bronze, path = self.two_jobs()
        first = json.loads(path.read_text())
        first['recorded_at'] = '2026-09-05T10:00:00-03:00'  # 13 UTC, após o segundo
        path.write_text(json.dumps(first))
        self.engine.process_pending(slug)
        records = json.loads((bronze / 'transcript_segments.json').read_text())['recordings']
        self.assertEqual([r['job_id'] for r in records], ['second', first['id']])
        self.assertTrue(all(r['time_reference'] == 'recording_start' for r in records))


    def test_engine_fingerprint_covers_effective_provider_model_language_and_mode(self):
        from castanha.transcription import Utterance
        engine = self.engine_por_canal()
        source = self.gravacao_estereo()
        bronze = self.root / 'fingerprint-bronze'
        class ProviderA:
            model = 'model-a'
            def transcribe(_self, path, mode='dual'):
                return TranscriptionResult('fala', [Utterance('X', 'fala', 0, 0.5)], 'fixture', {})
        class ProviderB(ProviderA):
            pass
        with patch('castanha.engine.get_transcriber', return_value=ProviderA()):
            engine._transcrever_por_canal(source, bronze)
        checkpoints = list((bronze / '.channels').rglob('*.json'))
        before = {p: p.read_bytes() for p in checkpoints}
        config_path = self.root / 'config/castanha/config.json'
        original = json.loads(config_path.read_text())
        for field, value in [('provider', 'mock'), ('language', 'en'), ('groq_model', 'other'),
                             ('deepgram_model', 'other')]:
            with self.subTest(field=field):
                cfg = json.loads(json.dumps(original))
                cfg['transcription'][field] = value
                config_path.write_text(json.dumps(cfg))
                with patch('castanha.engine.get_transcriber', return_value=ProviderA()), \
                     patch.object(ProviderA, 'transcribe') as transcribe:
                    with self.assertRaisesRegex(ValueError, 'incompatível'):
                        engine._transcrever_por_canal(source, bronze)
                transcribe.assert_not_called()
        config_path.write_text(json.dumps(original))
        for provider in (ProviderB(), ProviderA()):
            if type(provider) is ProviderA:
                provider.model = 'model-b'
            with self.subTest(provider=type(provider).__name__), \
                 patch('castanha.engine.get_transcriber', return_value=provider), \
                 patch.object(provider, 'transcribe') as transcribe:
                with self.assertRaisesRegex(ValueError, 'incompatível'):
                    engine._transcrever_por_canal(source, bronze)
                transcribe.assert_not_called()
        with patch('castanha.engine.get_transcriber', return_value=ProviderA()):
            with self.assertRaisesRegex(ValueError, 'incompatível'):
                engine._transcrever_por_canal(source, bronze, capture_mode='mic_only')
        self.assertEqual(before, {p: p.read_bytes() for p in checkpoints})
        cfg = json.loads(json.dumps(original))
        cfg['transcription']['groq_api_key'] = 'fixture-secret-not-to-be-serialized'
        config_path.write_text(json.dumps(cfg))
        with patch('castanha.engine.get_transcriber', return_value=ProviderA()), \
             patch.object(ProviderA, 'transcribe') as transcribe:
            engine._transcrever_por_canal(source, bronze)
        transcribe.assert_not_called()
        self.assertTrue(all(b'fixture-secret' not in p.read_bytes() for p in checkpoints))



    def test_llm_quota_keeps_summary_pending_and_resumes_without_retranscribing(self):
        """Cota da LLM esgotada: transcrição preservada, nada vai ao Zinom, job não vira 'done'.
        A retomada refaz só o resumo, sem chamar o transcritor de novo."""
        import io
        import urllib.error
        from castanha.summarizer import MeetingSummarizer
        self.engine.summarizer.provider = 'groq'
        self.engine.summarizer.api_key = 'synthetic-fixture-only'
        quota = urllib.error.HTTPError('https://api.groq.com', 429, 'rate limit', None, io.BytesIO(b'{"error":"tpm"}'))
        with patch('castanha.engine.get_transcriber') as provider, \
             patch('castanha.summarizer.urllib.request.urlopen', side_effect=quota), \
             patch('castanha.summarizer.time.sleep'), \
             patch.object(self.engine.zinom, 'ingest_meeting') as ingest:
            provider.return_value.transcribe.return_value = self.transcription()
            result = self.engine.stop_recording()
            ingest.assert_not_called()
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['result']['summary_status'], 'pending')
        self.assertTrue(any('Resumo pendente' in p for p in result['result']['problemas']))
        slug = result['result']['slug']
        bronze = self.engine.storage.bronze_dir / slug
        meta = self.engine.storage._read_bronze_metadata(slug)
        self.assertEqual(meta['processing_status'], 'pending')
        self.assertEqual(meta['summary_status'], 'pending')
        self.assertEqual((bronze / 'transcript_raw.txt').read_text(), 'Decisão preservada')
        jobs = [json.loads(p.read_text()) for p in (bronze / '.jobs').glob('*.json')]
        self.assertEqual({job['stage'] for job in jobs}, {'transcribed'})
        self.assertFalse((self.engine.storage.gold_dir / f'{slug}.json').exists())
        note = next(n for n in self.engine.storage.list_recent_meetings() if n['slug'] == slug)
        self.assertEqual(note['summary_status'], 'pending')
        self.assertEqual(note['processing_status'], 'pending')
        # Retomada: LLM voltou. Nenhuma nova transcrição; resumo, Gold e entrega acontecem.
        with patch('castanha.engine.get_transcriber') as provider, \
             patch.object(MeetingSummarizer, '_call_llm', side_effect=lambda *args, **kwargs:
                          '{"facts": []}' if kwargs.get('json_mode') else '# Resumo\n\nDecisão preservada.'):
            sync_meeting(slug, self.engine.storage)
            provider.assert_not_called()
        meta = self.engine.storage._read_bronze_metadata(slug)
        self.assertEqual(meta['processing_status'], 'complete')
        self.assertNotIn('summary_status', meta)
        self.assertNotIn('summary_error', meta)
        jobs = [json.loads(p.read_text()) for p in (bronze / '.jobs').glob('*.json')]
        self.assertEqual({job['stage'] for job in jobs}, {'done'})
        silver = (self.engine.storage.silver_dir / f'{slug}.md').read_text()
        self.assertIn('Decisão preservada.', silver)
        self.assertNotIn('Sem resumo', silver)
        self.assertTrue((self.engine.storage.gold_dir / f'{slug}.json').exists())
        self.assertEqual((bronze / 'transcript_raw.txt').read_text(), 'Decisão preservada')

    def test_quota_on_appended_recording_never_reports_the_old_delivery_as_saved(self):
        """Reunião já entregue + segunda gravação + cota: resultado é pendente, não o recibo antigo,
        e a fila mantém o backoff em vez de zerá-lo."""
        from castanha.retry import drain_queue
        from castanha.summarizer import LlmUnavailable
        delivered = {'status': 'ok', 'remember_id': 'r-1', 'note_status': 'ok', 'facts_status': 'none'}
        with patch('castanha.engine.get_transcriber') as provider, \
             patch.object(self.engine.zinom, 'ingest_meeting', return_value=delivered):
            provider.return_value.transcribe.return_value = self.transcription()
            slug = self.engine.stop_recording()['result']['slug']
        receipt_before = self.engine.storage._read_bronze_metadata(slug)['zinom']
        self.assertEqual(receipt_before['status'], 'ok')
        self.engine.state_mgr.write({'status': 'recording', 'audio_path': str(self.source),
                                     'target_meeting_slug': slug, 'current_meeting': {'title': 'Fixture'}})
        self.engine.summarizer.api_key = 'synthetic-fixture-only'
        with patch('castanha.engine.get_transcriber') as provider, \
             patch.object(self.engine.summarizer, 'generate_silver', side_effect=LlmUnavailable('cota')), \
             patch.object(self.engine.zinom, 'ingest_meeting') as ingest:
            provider.return_value.transcribe.return_value = self.transcription('Segunda parte')
            result = self.engine.stop_recording()
            ingest.assert_not_called()
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['result']['zinom']['status'], 'pending')
        self.assertEqual(self.engine.storage._read_bronze_metadata(slug)['zinom'], receipt_before)
        with patch('castanha.engine.get_transcriber') as provider, \
             patch('castanha.summarizer.MeetingSummarizer.generate_silver', side_effect=LlmUnavailable('cota')):
            first = drain_queue(self.engine.storage, now=1000.0)
            self.assertEqual([r['status'] for r in first], ['pending'])
            provider.assert_not_called()
            receipt = json.loads((self.engine.storage.bronze_dir / slug / '.sync-retry.json').read_text())
            self.assertEqual(receipt['attempts'], 1)
            self.assertGreater(receipt['next_attempt_at'], 1000.0)
            self.assertEqual(drain_queue(self.engine.storage, now=1001.0), [])

    def test_summary_pending_meeting_is_a_retry_candidate(self):
        from castanha.sync import pending_candidates
        self.engine.summarizer.api_key = 'synthetic-fixture-only'
        from castanha.summarizer import LlmUnavailable
        with patch('castanha.engine.get_transcriber') as provider, \
             patch.object(self.engine.summarizer, 'generate_silver', side_effect=LlmUnavailable('cota')):
            provider.return_value.transcribe.return_value = self.transcription()
            slug = self.engine.stop_recording()['result']['slug']
        self.assertIn(slug, [s for _, s in pending_candidates(self.engine.storage)])

    def test_pending_transcription_after_append_preserves_old_receipt_and_retry_backoff(self):
        from castanha.retry import drain_queue
        delivered = {'status': 'ok', 'remember_id': 'r-1', 'note_status': 'ok', 'facts_status': 'none'}
        with patch('castanha.engine.get_transcriber') as provider, \
             patch.object(self.engine.zinom, 'ingest_meeting', return_value=delivered):
            provider.return_value.transcribe.return_value = self.transcription()
            slug = self.engine.stop_recording()['result']['slug']
        receipt_before = self.engine.storage._read_bronze_metadata(slug)['zinom']
        bronze = self.engine.storage.bronze_dir / slug
        originals = {p: p.read_bytes() for p in bronze.glob('*.ogg')}
        self.engine.state_mgr.write({'status': 'recording', 'audio_path': str(self.source),
                                     'target_meeting_slug': slug, 'current_meeting': {'title': 'Fixture'}})
        with patch('castanha.engine.get_transcriber') as provider, \
             patch.object(self.engine.zinom, 'ingest_meeting') as ingest:
            provider.return_value.transcribe.side_effect = TranscriptionPending('VPS em andamento')
            result = self.engine.stop_recording()
            self.assertEqual(result['result']['zinom']['status'], 'pending')
            self.assertIn('VPS em andamento', result['result']['zinom']['reason'])
            self.assertTrue(result['result']['transcription_pending'])
            first = drain_queue(self.engine.storage, now=1000)
            self.assertEqual([r['status'] for r in first], ['pending'])
            retry = json.loads((bronze / '.sync-retry.json').read_text())
            self.assertEqual(retry['attempts'], 1)
            self.assertGreater(retry['next_attempt_at'], 1000)
            self.assertEqual(drain_queue(self.engine.storage, now=1001), [])
            ingest.assert_not_called()
        self.assertEqual(self.engine.storage._read_bronze_metadata(slug)['zinom'], receipt_before)
        self.assertEqual({p: p.read_bytes() for p in originals}, originals)


class TestRemoteJob(unittest.TestCase):
    def setUp(self):
        from tests.test_vps_channel_transport import LocalVps, TEST_CONTRACT
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.audio = self.root / 'audio.flac'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                        'sine=frequency=440:duration=1', '-ar', '16000', '-ac', '1', str(self.audio)],
                       check=True, capture_output=True)
        self.original = self.audio.read_bytes()
        self.contract = TEST_CONTRACT
        self.remote = LocalVps(self.root / 'remote')

    def test_ssh_timeout_is_bounded_and_pending(self):
        self.remote.fail_transport = 'ssh'
        with patch('castanha.transcription.subprocess.run', side_effect=self.remote):
            with self.assertRaises(TranscriptionPending):
                VpsSshTranscriber('fixture', self.contract).transcribe(self.audio, 'mic_only')
        args, kwargs = self.remote.calls[-1]
        self.assertEqual(args[0], 'ssh')
        self.assertEqual(kwargs['timeout'], 15)
        self.assertIn('BatchMode=yes', args)
        self.assertEqual(self.audio.read_bytes(), self.original)

    def test_scp_timeout_is_bounded_and_pending(self):
        self.remote.fail_transport = 'scp'
        with patch('castanha.transcription.subprocess.run', side_effect=self.remote):
            with self.assertRaises(TranscriptionPending):
                VpsSshTranscriber('fixture', self.contract).transcribe(self.audio, 'mic_only')
        scp_call = [c for c in self.remote.calls if c[0][0] == 'scp'][-1]
        args, kwargs = scp_call
        self.assertEqual(args[0], 'scp')
        self.assertEqual(kwargs['timeout'], 30)
        self.assertIn('BatchMode=yes', args)
        self.assertEqual(self.audio.read_bytes(), self.original)
        self.assertEqual(self.remote.calls[-1][0][0], 'ssh')
        self.assertIn('rm -f --', self.remote.calls[-1][0][-1])

    def test_real_detached_job_survives_retry_without_second_transcription(self):
        # Executa os comandos remotos de verdade num diretório temporário local.
        self.remote.settings.write_text(json.dumps({'delay': 2, 'exit_code': 0}))
        self.remote.set_reply({'text': 'Conteúdo completo', 'segments': [
            {'text': 'Conteúdo completo', 'start': 0, 'end': 1}]})
        self.remote.lose_reply = True
        with patch('castanha.transcription.subprocess.run', side_effect=self.remote):
            for _ in range(2):
                with self.assertRaises(TranscriptionPending):
                    VpsSshTranscriber('fixture', self.contract).transcribe(self.audio, 'mic_only')
            deadline = time.monotonic() + 5
            while True:
                try:
                    result = VpsSshTranscriber('fixture', self.contract).transcribe(self.audio, 'mic_only')
                    break
                except TranscriptionPending:
                    if time.monotonic() > deadline:
                        self.fail('Job local não terminou')
                    time.sleep(0.1)
        self.assertEqual(result.text, 'Conteúdo completo')
        commands = self.remote.calls
        self.assertEqual((self.remote.root / 'count').read_text().splitlines(), ['started'])
        self.assertEqual(sum(args[0] == 'scp' for args, _ in commands), 1)
        self.assertTrue(all(kwargs['timeout'] == (30 if args[0] == 'scp' else 15)
                            for args, kwargs in commands))
        launches = [args[-1] for args, _ in commands if '--run-job' in args[-1]]
        self.assertTrue(launches)
        self.assertTrue(all('--timeout-seconds 1800' in command for command in launches))
        self.assertTrue(all('timeout --kill-after' not in command for command in launches))
        self.assertEqual(self.audio.read_bytes(), self.original)

    def test_missing_configuration_never_selects_mock(self):
        with patch('castanha.transcription.load_config', return_value={'transcription': {'vps_ssh_host': ''}}), \
             patch.dict('os.environ', {'GROQ_API_KEY': ''}):
            with self.assertRaises(TranscriptionPending):
                get_transcriber()


class TestMemoryCheckpoints(unittest.TestCase):
    def setUp(self):
        patcher = patch('castanha.zinom_adapter.load_config', return_value={
            'zinom': {'bronze_ingest_enabled': False}})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_tombstone_stops_facts_as_well_as_replacement_note(self):
        adapter = ZinomAdapter()
        adapter.enabled, adapter.token = True, 'fixture'
        with patch('castanha.zinom_adapter.ZinomMcpClient') as client:
            client.return_value.call_tool.side_effect = ZinomError(
                'Source explicitly deleted', code='source_tombstoned', tool='brain_update')
            result = adapter.ingest_meeting({}, 'nota', {'facts': [
                {'subject': 'Projeto', 'predicate': 'usa', 'object': 'Python'},
            ]}, previous_remember_id='conversation:deleted')
        self.assertEqual(result['status'], 'tombstoned')
        self.assertEqual(client.return_value.call_tool.call_count, 1)

    def test_receipt_checkpoint_keeps_pending_facts_without_publishing_them(self):
        adapter = ZinomAdapter()
        adapter.enabled, adapter.token = True, 'fixture'
        receipts = []
        with patch('castanha.zinom_adapter.ZinomMcpClient') as client:
            client.return_value.call_tool.side_effect = [
                {'content': [{'type': 'text', 'text': '{"source_id":"conversation:original"}'}]}, ProcessDeath,
            ]
            result = adapter.ingest_meeting({}, 'nota', {'facts': [
                {'subject': 'Projeto', 'predicate': 'usa', 'object': 'Python'},
            ]}, on_remember=receipts.append)
            self.assertEqual(client.return_value.call_tool.call_count, 1)
            self.assertEqual(result['facts_status'], 'pending_lineage')
            self.assertEqual(result['status'], 'pending')
            self.assertEqual(result['facts_ingested'], 0)
        self.assertEqual(receipts[0]['remember']['id'], 'conversation:original')
        self.assertEqual(receipts[0]['status'], 'pending')


if __name__ == '__main__':
    unittest.main()
