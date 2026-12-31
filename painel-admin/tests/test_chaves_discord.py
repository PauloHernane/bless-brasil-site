import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from chaves_discord import (  # noqa: E402
    DiscordKeyCommands, KeyAccessDenied, KeyVault, SLASH_COMMAND)

OWNER = "111111111111111111"


class TestChavesDiscord(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.vault = KeyVault(OWNER, self.tmp / "chaves.db",
                              self.tmp / "audit.jsonl")

    def test_so_dono_e_fechado_sem_dono(self):
        with self.assertRaises(KeyAccessDenied):
            self.vault.create("999", "ia_hub")
        sem_dono = KeyVault("", self.tmp / "x.db", self.tmp / "x.jsonl")
        with self.assertRaises(KeyAccessDenied):
            sem_dono.create(OWNER, "ia_hub")

    def test_segredo_nao_persiste_nem_audita(self):
        created = self.vault.create(OWNER, "ia_hub")
        secret = created["secret"]
        self.assertTrue(secret.startswith("bbr_") and len(secret) >= 60)
        self.assertNotIn(secret.encode(),
                         (self.tmp / "chaves.db").read_bytes())
        self.assertNotIn(secret, (self.tmp / "audit.jsonl").read_text())
        self.assertTrue(self.vault.verify("ia_hub", secret))
        self.assertFalse(self.vault.verify("ia_hub", secret + "x"))

    def test_rotacao_revoga_anterior(self):
        first = self.vault.create(OWNER, "backup")
        second = self.vault.create(OWNER, "backup")
        self.assertNotEqual(first["secret"], second["secret"])
        self.assertFalse(self.vault.verify("backup", first["secret"]))
        self.assertTrue(self.vault.verify("backup", second["secret"]))
        rows = self.vault.status(OWNER)
        self.assertEqual([r["status"] for r in rows[:2]],
                         ["pending", "revoked"])

    def test_externas_nao_geram(self):
        for key_id in ("optiklink", "discord_bot", "github", "stone"):
            with self.assertRaises(ValueError):
                self.vault.create(OWNER, key_id)

    def test_payloads_efemeros_e_apagar_agendado(self):
        commands = DiscordKeyCommands(self.vault)
        denied = commands.handle_command("999", "listar")
        self.assertEqual(denied["flags"], 64)
        confirm = commands.handle_command(OWNER, "criar", "ia_hub")
        self.assertEqual(confirm["flags"], 64)
        self.assertNotIn("bbr_", confirm["content"])
        created = commands.handle_button(OWNER, "bbr_chave:confirm:ia_hub")
        self.assertEqual(created["flags"], 64)
        self.assertEqual(created["delete_after_seconds"], 60)
        self.assertIn("BLESS_IA_HUB_TOKEN", created["content"])

    def test_limite_por_hora_e_comando(self):
        vault = KeyVault(OWNER, self.tmp / "c.db", self.tmp / "a.jsonl",
                         max_per_hour=2)
        vault.create(OWNER, "ia_hub")
        vault.create(OWNER, "webhook")
        with self.assertRaises(Exception):
            vault.create(OWNER, "sessao")
        self.assertEqual(SLASH_COMMAND["name"], "chave")
        self.assertFalse(SLASH_COMMAND["dm_permission"])


if __name__ == "__main__":
    unittest.main()
