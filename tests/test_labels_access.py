"""Testes de labels livres, frontmatter Silver, perfis de acesso e exportação segura."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from castanha.config import save_config
from castanha.labels import (
    AccessError,
    EXPORT_MANIFEST,
    LabelError,
    add_meeting_label,
    check_access_profile,
    create_label,
    delete_access_profile,
    delete_label,
    export_access_profile,
    get_meeting_labels,
    list_access_profiles,
    list_labels,
    meeting_allowed,
    remove_meeting_label,
    rename_label,
    save_access_profile,
    set_meeting_labels,
)
from castanha.library import LibraryError, MeetingLibrary
from castanha.storage import MeetingStorage

REPO = Path(__file__).resolve().parents[1]
CLI = REPO / "bin" / "castanha"


class TestLabelsAndAccess(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="castanha-labels-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.notes_base = self.root / "notes"
        self.env_map = {
            "HOME": str(self.root / "home"),
            "XDG_CONFIG_HOME": str(self.root / "cfg"),
            "XDG_STATE_HOME": str(self.root / "state"),
        }
        (self.root / "home").mkdir(parents=True, exist_ok=True)
        p = patch.dict(os.environ, self.env_map)
        p.start()
        self.addCleanup(p.stop)

        save_config({
            "storage": {
                "base_dir": str(self.notes_base),
                "bronze_dir": str(self.notes_base / "bronze"),
                "silver_dir": str(self.notes_base / "silver"),
                "gold_dir": str(self.notes_base / "gold"),
            },
            "transcription": {"provider": "none"},
            "llm": {"provider": "none"},
            "zinom": {"enabled": False},
        })
        self.storage = MeetingStorage()
        self._seed_meeting("2026-01-10_1000_client-call", "Client Call", "Corpo exato do cliente.\n\n- Item 1\n")
        self._seed_meeting("2026-01-11_1100_private-1on1", "Private 1on1", "Conversa privada.\n")
        self._seed_meeting("2026-01-12_1200_unlabeled-sync", "Unlabeled Sync", "Sem etiquetas.\n")

    def _seed_meeting(self, slug: str, title: str, body: str):
        bdir = self.storage.bronze_dir / slug
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "metadata.json").write_text(
            json.dumps({
                "slug": slug,
                "title": title,
                "recorded_at": "2026-01-10T10:00:00",
                "mode": "dual",
                "audio_status": "ok",
                "recordings": [],
                "zinom": {"status": "disabled"},
            }, indent=2),
            encoding="utf-8",
        )
        silver = (
            f'---\n'
            f'title: {json.dumps(title)}\n'
            f'date: "2026-01-10T10:00:00"\n'
            f'duration_seconds: 60\n'
            f'mode: "dual"\n'
            f'audio_status: "ok"\n'
            f'tags:\n'
            f'  - meeting\n'
            f'  - castanha\n'
            f'  - silver\n'
            f'---\n\n'
            f'# {title}\n\n{body}'
        )
        (self.storage.silver_dir / f"{slug}.md").write_text(silver, encoding="utf-8")

    def _run_cli(self, *args, stdin_data=None):
        env = {**os.environ, **self.env_map}
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            input=stdin_data,
            capture_output=True,
            text=True,
            env=env,
        )

    def test_label_crud_and_silver_frontmatter_byte_preservation(self):
        lbl_client = create_label("Client", color="blue")
        lbl_priv = create_label("Private", color="red")
        self.assertEqual(lbl_client["id"], "client")
        self.assertEqual(len(list_labels()), 2)

        with self.assertRaises(LabelError):
            create_label("client", color="green")
        with self.assertRaises(LabelError):
            create_label("BadColor", color="neon-pink")

        renamed = rename_label("client", name="Clients", color="teal")
        self.assertEqual(renamed["name"], "Clients")
        self.assertEqual(renamed["color"], "teal")

        slug = "2026-01-10_1000_client-call"
        silver_path = self.storage.silver_dir / f"{slug}.md"
        original_body = silver_path.read_text(encoding="utf-8").split("---\n\n", 1)[1]

        assigned = set_meeting_labels(slug, ["client"], self.storage)
        self.assertEqual(assigned, ["client"])
        self.assertEqual(get_meeting_labels(slug, self.storage), ["client"])

        silver_after = silver_path.read_text(encoding="utf-8")
        self.assertIn('labels:\n  - "client"\n', silver_after)
        self.assertEqual(silver_after.split("---\n\n", 1)[1], original_body)

        # Add e remove preservam corpo byte a byte
        add_meeting_label(slug, "private", self.storage)
        self.assertEqual(get_meeting_labels(slug, self.storage), ["client", "private"])
        remove_meeting_label(slug, "private", self.storage)
        self.assertEqual(get_meeting_labels(slug, self.storage), ["client"])
        self.assertEqual(silver_path.read_text(encoding="utf-8").split("---\n\n", 1)[1], original_body)

        # Path traversal recusado
        with self.assertRaises(LabelError):
            set_meeting_labels("../escape", ["client"], self.storage)

        # delete_label limpa catálogo, perfis e reuniões
        save_access_profile({
            "id": "p1",
            "name": "P1",
            "mode": "allow",
            "allowed_labels": ["client"],
            "denied_labels": ["private"],
        })
        res_del = delete_label("client", self.storage)
        self.assertEqual(res_del["updated_meetings"], 1)
        self.assertEqual(get_meeting_labels(slug, self.storage), [])
        self.assertNotIn("labels:", silver_path.read_text(encoding="utf-8"))
        self.assertEqual(list_access_profiles()[0]["allowed_labels"], [])

    def test_meeting_allowed_deterministic_and_deny_first(self):
        allow_prof = {
            "mode": "allow",
            "allowed_labels": ["client", "product"],
            "denied_labels": ["private"],
            "include_unlabeled": False,
        }
        self.assertTrue(meeting_allowed(["client"], allow_prof))
        self.assertFalse(meeting_allowed(["client", "private"], allow_prof))  # deny-first
        self.assertFalse(meeting_allowed([], allow_prof))
        self.assertTrue(meeting_allowed([], {**allow_prof, "include_unlabeled": True}))
        self.assertFalse(meeting_allowed(["other"], allow_prof))

        except_prof = {
            "mode": "all_except",
            "allowed_labels": [],
            "denied_labels": ["private"],
            "include_unlabeled": False,
        }
        self.assertTrue(meeting_allowed(["anything"], except_prof))
        self.assertFalse(meeting_allowed(["private"], except_prof))
        self.assertFalse(meeting_allowed([], except_prof))
        self.assertTrue(meeting_allowed([], {**except_prof, "include_unlabeled": True}))

        # Modo desconhecido é fail-closed
        self.assertFalse(meeting_allowed(["client"], {"mode": "weird"}))

    def test_library_notes_and_cli_access_enforcement(self):
        create_label("Client", color="blue")
        create_label("Private", color="red")
        set_meeting_labels("2026-01-10_1000_client-call", ["client"], self.storage)
        set_meeting_labels("2026-01-11_1100_private-1on1", ["client", "private"], self.storage)

        save_access_profile({
            "id": "partner-bot",
            "name": "Partner Bot",
            "description": "Only non-private client meetings",
            "mode": "allow",
            "allowed_labels": ["client"],
            "denied_labels": ["private"],
            "include_unlabeled": False,
        })

        chk = check_access_profile("partner-bot", self.storage)
        self.assertEqual(chk["total_count"], 3)
        self.assertEqual(chk["allowed_count"], 1)
        self.assertEqual(chk["blocked_count"], 2)
        self.assertEqual(chk["allowed_slugs"], ["2026-01-10_1000_client-call"])

        lib = MeetingLibrary(self.storage)
        listed = lib.list(profile_id="partner-bot")
        self.assertEqual([m["slug"] for m in listed["meetings"]], ["2026-01-10_1000_client-call"])
        self.assertEqual(listed["meetings"][0]["labels"], ["client"])

        # detail autorizado vs bloqueado
        ok_detail = lib.detail("2026-01-10_1000_client-call", profile_id="partner-bot")
        self.assertEqual(ok_detail["meeting"]["labels"], ["client"])
        with self.assertRaises(LibraryError) as ctx:
            lib.detail("2026-01-11_1100_private-1on1", profile_id="partner-bot")
        self.assertIn("Acesso negado", str(ctx.exception))

        # CLI library & notes com --profile e --label
        r_lib = self._run_cli("library", "--profile", "partner-bot", "--json")
        self.assertEqual(r_lib.returncode, 0, r_lib.stderr)
        self.assertEqual([m["slug"] for m in json.loads(r_lib.stdout)["meetings"]], ["2026-01-10_1000_client-call"])

        r_lib_deny = self._run_cli("library", "2026-01-11_1100_private-1on1", "--profile", "partner-bot", "--json")
        self.assertNotEqual(r_lib_deny.returncode, 0)
        self.assertIn("Acesso negado", r_lib_deny.stdout)

        r_notes_list = self._run_cli("notes", "--label", "client", "--profile", "partner-bot", "--json")
        self.assertEqual(r_notes_list.returncode, 0, r_notes_list.stderr)
        self.assertEqual([n["slug"] for n in json.loads(r_notes_list.stdout)["notes"]], ["2026-01-10_1000_client-call"])

        r_notes_deny = self._run_cli("notes", "2026-01-11_1100_private-1on1", "--profile", "partner-bot", "--json")
        self.assertNotEqual(r_notes_deny.returncode, 0)
        self.assertIn("Acesso negado", r_notes_deny.stdout)

        r_notes_ok = self._run_cli("notes", "2026-01-10_1000_client-call", "--profile", "partner-bot", "--json")
        self.assertEqual(r_notes_ok.returncode, 0, r_notes_ok.stderr)
        self.assertEqual(json.loads(r_notes_ok.stdout)["labels"], ["client"])

    def test_safe_export_manifest_revocation_and_symlink_protection(self):
        create_label("Client", color="blue")
        create_label("Private", color="red")
        set_meeting_labels("2026-01-10_1000_client-call", ["client"], self.storage)
        set_meeting_labels("2026-01-11_1100_private-1on1", ["private"], self.storage)

        export_dir = self.root / "shared-out"
        export_dir.mkdir()
        unrelated = export_dir / "keep-me.md"
        unrelated.write_text("# Unrelated user file\n", encoding="utf-8")

        save_access_profile({
            "id": "ext",
            "name": "External",
            "mode": "allow",
            "allowed_labels": ["client"],
            "denied_labels": ["private"],
            "include_unlabeled": False,
            "export_dir": str(export_dir),
        })

        r1 = export_access_profile("ext", storage=self.storage)
        self.assertEqual(r1["exported_count"], 1)
        self.assertEqual(r1["removed_count"], 0)
        self.assertTrue((export_dir / "2026-01-10_1000_client-call.md").is_file())
        self.assertFalse((export_dir / "2026-01-11_1100_private-1on1.md").exists())
        self.assertTrue((export_dir / EXPORT_MANIFEST).is_file())
        self.assertTrue(unrelated.is_file())

        # Revoga acesso adicionando label negada -> arquivo exportado sai, arquivo alheio fica
        add_meeting_label("2026-01-10_1000_client-call", "private", self.storage)
        r2 = export_access_profile("ext", storage=self.storage)
        self.assertEqual(r2["exported_count"], 0)
        self.assertEqual(r2["removed_count"], 1)
        self.assertFalse((export_dir / "2026-01-10_1000_client-call.md").exists())
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "# Unrelated user file\n")

        # Symlink no destino é recusado
        link_dir = self.root / "symlink-out"
        link_dir.symlink_to(export_dir)
        with self.assertRaises(AccessError):
            export_access_profile("ext", target_dir=str(link_dir), storage=self.storage)

        # Exportar sobre o acervo interno é recusado
        with self.assertRaises(AccessError):
            export_access_profile("ext", target_dir=str(self.storage.silver_dir), storage=self.storage)

    def test_cli_labels_and_access_commands(self):
        r1 = self._run_cli("labels", "create", "Engineering", "--color", "teal", "--json")
        self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)
        self.assertEqual(json.loads(r1.stdout)["label"]["id"], "engineering")

        r2 = self._run_cli("labels", "set", "2026-01-10_1000_client-call", "engineering", "--json")
        self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
        self.assertEqual(json.loads(r2.stdout)["labels"], ["engineering"])

        r3 = self._run_cli(
            "access", "save", "--stdin", "--json",
            stdin_data=json.dumps({
                "id": "eng-agent",
                "name": "Engineering Agent",
                "mode": "allow",
                "allowed_labels": ["engineering"],
                "denied_labels": [],
                "include_unlabeled": False,
            }),
        )
        self.assertEqual(r3.returncode, 0, r3.stderr + r3.stdout)
        self.assertEqual(json.loads(r3.stdout)["profile"]["id"], "eng-agent")

        r4 = self._run_cli("access", "check", "eng-agent", "--json")
        self.assertEqual(r4.returncode, 0, r4.stderr + r4.stdout)
        self.assertEqual(json.loads(r4.stdout)["allowed_count"], 1)

        r5 = self._run_cli("access", "list", "--json")
        self.assertEqual(r5.returncode, 0, r5.stderr)
        self.assertEqual(len(json.loads(r5.stdout)["profiles"]), 1)

        r6 = self._run_cli("access", "delete", "eng-agent", "--json")
        self.assertEqual(r6.returncode, 0, r6.stderr)
        self.assertEqual(delete_access_profile.__name__, "delete_access_profile")

    def test_p0_notes_traversal_symlink_and_deny_first_bypass_blocked(self):
        # Reunião com label negada APENAS no bronze/metadata.json (silver sem labels)
        slug = "2026-01-15_1500_secret-deal"
        bronze = self.storage.bronze_dir / slug
        bronze.mkdir(parents=True, exist_ok=True)
        (bronze / "metadata.json").write_text(
            json.dumps({"slug": slug, "title": "Secret Deal", "recorded_at": "2026-01-15T15:00:00", "labels": ["private"]}),
            encoding="utf-8",
        )
        (self.storage.silver_dir / f"{slug}.md").write_text(
            '---\ntitle: "Secret Deal"\n---\n\n# Secret Deal\n\n## 📌 Resumo Executivo\nTop secret numbers.\n',
            encoding="utf-8",
        )

        # Arquivo externo fora do acervo
        outside = self.root / "outside-secret.md"
        outside.write_text("# Outside\n\n## 📌 Resumo Executivo\nExternal secret content.\n", encoding="utf-8")

        create_label("Private", color="red")
        save_access_profile({
            "id": "open-except-private",
            "name": "All except private",
            "mode": "all_except",
            "allowed_labels": [],
            "denied_labels": ["private"],
            "include_unlabeled": True,
        })

        # 1) Path traversal ../silver/<slug> nunca pode pular bronze/metadata.json e vazar a nota negada
        r_trav = self._run_cli("notes", f"../silver/{slug}", "--profile", "open-except-private", "--json")
        self.assertNotEqual(r_trav.returncode, 0)
        self.assertNotIn("Top secret numbers", r_trav.stdout + r_trav.stderr)

        # 2) Caminho absoluto externo é recusado
        outside_no_ext = str(outside.with_suffix(""))
        r_abs = self._run_cli("notes", outside_no_ext, "--profile", "open-except-private", "--json")
        self.assertNotEqual(r_abs.returncode, 0)
        self.assertNotIn("External secret content", r_abs.stdout + r_abs.stderr)

        # 3) storage.get_meeting valida slug estritamente
        with self.assertRaises(ValueError):
            self.storage.get_meeting(f"../silver/{slug}")
        with self.assertRaises(ValueError):
            self.storage.get_meeting(outside_no_ext)

        # 4) Symlink em silver/ ou bronze/metadata.json é recusado sem seguir link
        sym_silver = self.storage.silver_dir / "2026-01-16_1000_link-silver.md"
        sym_silver.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.storage.get_meeting("2026-01-16_1000_link-silver")
        r_sym = self._run_cli("notes", "2026-01-16_1000_link-silver", "--profile", "open-except-private", "--json")
        self.assertNotEqual(r_sym.returncode, 0)
        self.assertNotIn("External secret content", r_sym.stdout + r_sym.stderr)
        recent_slugs = [n["slug"] for n in self.storage.list_recent_meetings(limit=20, profile_id="open-except-private")]
        self.assertNotIn("2026-01-16_1000_link-silver", recent_slugs)
        self.assertNotIn(slug, recent_slugs)

        # 5) metadata.json corrompido com --profile ativo falha fechado em notes e library
        corrupt_slug = "2026-01-17_1000_corrupt-meta"
        (self.storage.bronze_dir / corrupt_slug).mkdir(parents=True, exist_ok=True)
        (self.storage.bronze_dir / corrupt_slug / "metadata.json").write_text("{invalid json", encoding="utf-8")
        (self.storage.silver_dir / f"{corrupt_slug}.md").write_text(
            '---\ntitle: "Corrupt"\n---\n\n# Corrupt\n\n## 📌 Resumo Executivo\nMust stay blocked.\n',
            encoding="utf-8",
        )
        r_corrupt_notes = self._run_cli("notes", corrupt_slug, "--profile", "open-except-private", "--json")
        self.assertNotEqual(r_corrupt_notes.returncode, 0)
        self.assertNotIn("Must stay blocked", r_corrupt_notes.stdout + r_corrupt_notes.stderr)
        r_corrupt_lib = self._run_cli("library", corrupt_slug, "--profile", "open-except-private", "--json")
        self.assertNotEqual(r_corrupt_lib.returncode, 0)
        self.assertNotIn("Must stay blocked", r_corrupt_lib.stdout + r_corrupt_lib.stderr)

    def test_p2_parse_frontmatter_labels_normalizes_case(self):
        from castanha.labels import parse_frontmatter_labels
        # Inline e bloco YAML com maiúsculas normalizam para lowercase e casam com --label
        self.assertEqual(
            parse_frontmatter_labels("---\ntitle: \"A\"\nlabels: [Clientes, VIP]\n---\nBody\n"),
            ["clientes", "vip"],
        )
        self.assertEqual(
            parse_frontmatter_labels('---\ntitle: "B"\nlabels:\n  - "Cliente-Alpha"\n  - "VIP"\n---\nBody\n'),
            ["cliente-alpha", "vip"],
        )

        # Reunião somente com Silver (sem bronze/metadata.json) contendo labels em maiúsculas
        slug = "2026-01-18_0900_mixed-case-silver"
        (self.storage.silver_dir / f"{slug}.md").write_text(
            '---\ntitle: "Mixed Case"\nlabels:\n  - "Clientes"\n---\n\n# Mixed Case\n',
            encoding="utf-8",
        )
        lib = MeetingLibrary(self.storage)
        listed_lib = lib.list(labels=["clientes"])
        self.assertEqual([m["slug"] for m in listed_lib["meetings"]], [slug])
        listed_notes = self.storage.list_recent_meetings(limit=20, labels=["clientes"])
        self.assertEqual([n["slug"] for n in listed_notes], [slug])

    def test_p0_dir_symlink_and_unreadable_corrupt_metadata_fail_closed(self):
        create_label("Private", color="red")
        create_label("Public", color="green")
        set_meeting_labels("2026-01-10_1000_client-call", ["public"], self.storage)

        export_dir = self.root / "fail-closed-export"
        export_dir.mkdir()
        save_access_profile({
            "id": "permissive-except-private",
            "name": "Permissive Except Private",
            "mode": "all_except",
            "allowed_labels": [],
            "denied_labels": ["private"],
            "include_unlabeled": True,
            "export_dir": str(export_dir),
        })

        # (a) Diretório symlink em bronze/<slug> apontando para pasta forjada com label pública
        fake_bronze = self.root / "forged-bronze"
        fake_bronze.mkdir()
        (fake_bronze / "metadata.json").write_text(
            json.dumps({"slug": "2026-01-20_1000_dir-link", "labels": ["public"]}),
            encoding="utf-8",
        )
        slug_dir_link = "2026-01-20_1000_dir-link"
        (self.storage.bronze_dir / slug_dir_link).symlink_to(fake_bronze)
        (self.storage.silver_dir / f"{slug_dir_link}.md").write_text(
            '---\ntitle: "Dir Link"\n---\n\n# Dir Link\n\nSecret body.\n',
            encoding="utf-8",
        )
        with self.assertRaises(LabelError):
            get_meeting_labels(slug_dir_link, self.storage)

        # (b1) metadata.json symlink apontando para JSON forjado com label pública
        slug_meta_link = "2026-01-21_1000_meta-link"
        (self.storage.bronze_dir / slug_meta_link).mkdir(parents=True, exist_ok=True)
        (self.storage.bronze_dir / slug_meta_link / "metadata.json").symlink_to(fake_bronze / "metadata.json")
        (self.storage.silver_dir / f"{slug_meta_link}.md").write_text(
            '---\ntitle: "Meta Link"\n---\n\n# Meta Link\n',
            encoding="utf-8",
        )
        with self.assertRaises(LabelError):
            get_meeting_labels(slug_meta_link, self.storage)

        # (b2) metadata.json corrompido (JSON inválido)
        slug_corrupt = "2026-01-22_1000_corrupt-meta"
        (self.storage.bronze_dir / slug_corrupt).mkdir(parents=True, exist_ok=True)
        (self.storage.bronze_dir / slug_corrupt / "metadata.json").write_text("{broken json", encoding="utf-8")
        (self.storage.silver_dir / f"{slug_corrupt}.md").write_text(
            '---\ntitle: "Corrupt Meta"\n---\n\n# Corrupt Meta\n',
            encoding="utf-8",
        )
        with self.assertRaises(LabelError):
            get_meeting_labels(slug_corrupt, self.storage)

        # (b3) metadata.json ilegível (chmod 000)
        slug_unreadable = "2026-01-23_1000_chmod000-meta"
        (self.storage.bronze_dir / slug_unreadable).mkdir(parents=True, exist_ok=True)
        unreadable_meta = self.storage.bronze_dir / slug_unreadable / "metadata.json"
        unreadable_meta.write_text(json.dumps({"slug": slug_unreadable, "labels": ["private"]}), encoding="utf-8")
        (self.storage.silver_dir / f"{slug_unreadable}.md").write_text(
            '---\ntitle: "Unreadable Meta"\n---\n\n# Unreadable Meta\n',
            encoding="utf-8",
        )
        unreadable_meta.chmod(0o000)
        self.addCleanup(lambda p=unreadable_meta: p.exists() and p.chmod(0o600))
        if os.geteuid() != 0:
            with self.assertRaises(LabelError):
                get_meeting_labels(slug_unreadable, self.storage)

        # (b4) silver/<slug>.md symlink mesmo com metadata.json legítimo
        slug_silver_link = "2026-01-24_1000_silver-link"
        (self.storage.bronze_dir / slug_silver_link).mkdir(parents=True, exist_ok=True)
        (self.storage.bronze_dir / slug_silver_link / "metadata.json").write_text(
            json.dumps({"slug": slug_silver_link, "labels": ["public"]}),
            encoding="utf-8",
        )
        outside = self.root / "outside-silver.md"
        outside.write_text("# Outside\n", encoding="utf-8")
        (self.storage.silver_dir / f"{slug_silver_link}.md").symlink_to(outside)
        with self.assertRaises(LabelError):
            get_meeting_labels(slug_silver_link, self.storage)

        # check_access_profile e export_access_profile devem negar TODOS os 5 casos (nunca cair em labels=[])
        chk = check_access_profile("permissive-except-private", self.storage)
        for blocked in (slug_dir_link, slug_meta_link, slug_corrupt, slug_silver_link):
            self.assertNotIn(blocked, chk["allowed_slugs"])
        if os.geteuid() != 0:
            self.assertNotIn(slug_unreadable, chk["allowed_slugs"])
        self.assertIn("2026-01-10_1000_client-call", chk["allowed_slugs"])

        exp = export_access_profile("permissive-except-private", storage=self.storage)
        for blocked in (slug_dir_link, slug_meta_link, slug_corrupt, slug_silver_link):
            self.assertNotIn(f"{blocked}.md", exp["exported_files"])
            self.assertFalse((export_dir / f"{blocked}.md").exists())
        if os.geteuid() != 0:
            self.assertNotIn(f"{slug_unreadable}.md", exp["exported_files"])
            self.assertFalse((export_dir / f"{slug_unreadable}.md").exists())
        self.assertIn("2026-01-10_1000_client-call.md", exp["exported_files"])

        # (c) MeetingStorage.list_recent_meetings não crasheia com chmod 000 e exclui sob profile
        all_recent = self.storage.list_recent_meetings(limit=50)
        all_slugs = [m["slug"] for m in all_recent]
        self.assertIn("2026-01-10_1000_client-call", all_slugs)

        prof_recent = self.storage.list_recent_meetings(limit=50, profile_id="permissive-except-private")
        prof_slugs = [m["slug"] for m in prof_recent]
        self.assertIn("2026-01-10_1000_client-call", prof_slugs)
        for blocked in (slug_dir_link, slug_meta_link, slug_corrupt, slug_silver_link):
            self.assertNotIn(blocked, prof_slugs)
        if os.geteuid() != 0:
            self.assertNotIn(slug_unreadable, prof_slugs)



if __name__ == "__main__":
    unittest.main()
