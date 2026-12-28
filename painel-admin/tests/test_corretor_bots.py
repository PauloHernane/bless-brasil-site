#!/usr/bin/env python3
import os
import sys
import tempfile
import unittest
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="corretor-bots-")
os.environ["PAINEL_STATE_DIR"] = TMP
os.environ.pop("DISCORD_BOT_TOKEN", None)
os.environ["DISCORD_PUBLIC_KEY"] = "teste"
os.environ["DISCORD_GUILD_ID"] = "1585410202503741553"
os.environ["DISCORD_APP_ID"] = "1586886677857837300"
os.environ["DISCORD_OWNER_ID"] = "1571870753819730053"
os.environ["OPTIKLINK_API_KEY"] = "teste"
os.environ["LOJA_PIX_CHAVE"] = "teste"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import corretor_bots as cb
import discord_painel
import ia_hub
import lari
import manutencao_unificada


class TestCorretorBots(unittest.TestCase):
    def setUp(self):
        cb.DISCORD_REST = None
        cb.GUILD_ID = "1585410202503741553"
        cb.APP_ID = "1586886677857837300"
        cb.OWNER_ID = "1571870753819730053"
        cb.FILAS = lambda: {"avisos_admin": 2}
        cb.PROCESSAR_FILAS = {}
        cb.RELIGAR_WORKERS = {}
        cb.REPARAR_PERMISSOES = None
        cb.GUARDIA = None

    def test_sanitiza_segredo_e_ip(self):
        texto = cb.limpar(
            "token=abc123 senha: xyz 144.217.64.5:6797 "
            "Authorization: Bot abc.def.ghi")
        self.assertNotIn("abc123", texto)
        self.assertNotIn("xyz", texto)
        self.assertNotIn("144.217", texto)
        self.assertNotIn("abc.def", texto)
        self.assertIn("[oculto]", texto)

    def test_dedupe_resolver_e_reabrir(self):
        e1 = cb.registrar_erro(
            "principal", "Bot não responde no teste",
            "DISCORD_BOT_TOKEN ausente", "alta", ator="teste")
        e2 = cb.registrar_erro(
            "principal", "Bot não responde no teste",
            "DISCORD_BOT_TOKEN ausente", "alta", ator="teste")
        self.assertEqual(e1["codigo"], e2["codigo"])
        self.assertEqual(e2["ocorrencias"], 2)
        resolvido = cb.resolver_erro(e1["codigo"], "ok", "teste")
        self.assertEqual(resolvido["status"], "resolvido")
        reaberto = cb.registrar_erro(
            "principal", "Bot não responde no teste",
            "DISCORD_BOT_TOKEN ausente", "alta", ator="teste")
        self.assertEqual(reaberto["status"], "aberto")

    def test_classifica_causas(self):
        casos = {
            "Missing Permissions 50013": "permissao",
            "rate limit 429": "limite",
            "database is locked": "banco",
            "comando duplicado": "comandos",
            "fila pendente aguardando": "fila",
        }
        for texto, esperado in casos.items():
            self.assertEqual(cb.classificar(texto)[0], esperado)
        tipo, causa, _ = cb.classificar(
            "MESSAGE CONTENT INTENT desligada")
        self.assertEqual(tipo, "configuracao")
        self.assertIn("INTENT", causa)

    def test_diagnostico_sem_token(self):
        cb.FILAS = lambda: {"avisos_admin": 60}
        diag = cb.diagnosticar(ator="teste")
        titulos = " ".join(a["titulo"] for a in diag["achados"])
        self.assertIn("Token do bot ausente", titulos)
        self.assertIn("Fila grande: avisos_admin", titulos)
        texto = cb.texto_diagnostico("teste")
        self.assertIn("CORRETOR DOS BOTS", texto)
        self.assertIn("DISCORD_BOT_TOKEN", texto)
        self.assertNotIn("144.217", texto)

    def test_diagnostico_rest_falso(self):
        def rest(metodo, caminho, corpo=None, motivo=""):
            if caminho == "/users/@me":
                return {"id": "10", "username": "Bless Brasil"}
            if caminho == "/guilds/1585410202503741553":
                return {"id": "1585410202503741553", "owner_id": "1571870753819730053"}
            if caminho == "/guilds/1585410202503741553/channels":
                return [{"id": "40", "name": "geral", "type": 0}]
            if caminho == "/guilds/1585410202503741553/roles":
                return [
                    {"id": "1585410202503741553", "name": "@everyone",
                     "position": 0, "permissions": "0"},
                    {"id": "20", "name": "BOT BLESS BRASIL",
                     "position": 5, "permissions": "8",
                     "tags": {"bot_id": "10"}},
                    {"id": "30", "name": "ADMIN ANTIGO",
                     "position": 9, "permissions": "8"},
                ]
            if caminho == "/applications/1586886677857837300/guilds/1585410202503741553/commands":
                return [{"name": "menu"}, {"name": "menu"},
                        {"name": "ajuda"}, {"name": "conecte"}]
            raise AssertionError(caminho)

        cb.DISCORD_REST = rest
        os.environ["DISCORD_BOT_TOKEN"] = "teste"
        try:
            diag = cb.diagnosticar(ator="teste")
        finally:
            os.environ.pop("DISCORD_BOT_TOKEN", None)
        titulos = " ".join(a["titulo"] for a in diag["achados"])
        self.assertIn("Comandos duplicados", titulos)
        self.assertIn("Comandos essenciais ausentes", titulos)
        self.assertIn("cargos acima do bot", titulos)
        self.assertIn("Administrador", titulos)

    def test_autocorrecao_segura_e_aprovacao(self):
        chamadas = {"filas": 0, "workers": 0, "permissoes": 0}
        cb.PROCESSAR_FILAS = {"avisos_admin": lambda:
                              chamadas.__setitem__(
                                  "filas", chamadas["filas"] + 1)
                              or {"ok": True}}
        cb.RELIGAR_WORKERS = {"guardia": lambda:
                              chamadas.__setitem__(
                                  "workers", chamadas["workers"] + 1)
                              or True}
        cb.REPARAR_PERMISSOES = lambda: chamadas.__setitem__(
            "permissoes", chamadas["permissoes"] + 1) or "3 canais"

        texto = cb.autocorrigir("teste")
        self.assertEqual(chamadas["filas"], 1)
        self.assertEqual(chamadas["workers"], 1)
        self.assertEqual(chamadas["permissoes"], 0)
        self.assertIn("AUTOCORREÇÃO SEGURA", texto)
        self.assertIn("nada de código/token/cargo sozinho", texto)

        cb.autocorrigir("teste", confirmar=True)
        self.assertEqual(chamadas["permissoes"], 1)

        with cb.db() as con:
            abertas = [dict(r) for r in con.execute(
                "SELECT * FROM bot_correcoes WHERE status NOT IN "
                "('aplicada','cancelada')")]
        self.assertTrue(abertas)
        aprovada = cb.aprovar_correcao(abertas[0]["codigo"], "teste")
        self.assertEqual(aprovada["status"],
                         "aprovada_aguardando_execucao")

    def test_botoes_e_admin_so_paulo(self):
        for acao in ("bots-status", "bots-diagnosticar",
                     "bots-autocorrigir", "bots-erros",
                     "bots-registrar-erro", "bots-resolver-erro",
                     "bots-aprovar-correcao", "bots-logs",
                     "bots-historico"):
            self.assertIn(acao, discord_painel.ACOES_ADMIN)
            self.assertTrue(discord_painel.ACOES_ADMIN[acao][3])
        cats = [c[0] for c in discord_painel.CATEGORIAS_ADMIN]
        self.assertIn("corretor_bots", cats)

        outro = {"member": {"user": {"id": "999"}, "roles": []},
                 "data": {"custom_id": "corretor:status"}}
        r = discord_painel.tratar_componente(outro)
        self.assertIn("SOMENTE DO PAULO", r["data"]["content"])

        paulo = {"member": {"user": {"id": "1571870753819730053"}, "roles": []},
                 "data": {"custom_id": "corretor:status"}}
        r = discord_painel.tratar_componente(paulo)
        self.assertIn("CORRETOR DOS BOTS", r["data"]["content"])
        ids = [c["custom_id"] for row in r["data"]["components"]
               for c in row["components"]]
        self.assertIn("corretor:diagnosticar", ids)
        self.assertIn("corretor:autocorrigir", ids)

    def test_lari_e_unificada_e_hub(self):
        lari.CORRETOR_BOTS = cb
        lari.OWNER_ID = "1571870753819730053"
        texto = lari.executar_ordem(
            "Lari, por que o bot não responde",
            origem="discord", identidade="1571870753819730053", ator="teste")
        self.assertIn("CORRETOR DOS BOTS", texto)
        bloqueado = lari.executar_ordem(
            "Lari, corrige os bots",
            origem="discord", identidade="999", ator="teste")
        self.assertIn("só obedeço ao Paulo", bloqueado)
        self.assertIn("corretor_bots", manutencao_unificada.SERVICOS)
        ids = [c["custom_id"]
               for row in manutencao_unificada.componentes()
               for c in row["components"]]
        self.assertIn("corretor:status", ids)
        self.assertIn("corretor_bots", ia_hub.descoberta()["sistemas"])


if __name__ == "__main__":
    unittest.main()
