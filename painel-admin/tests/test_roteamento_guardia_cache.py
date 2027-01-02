#!/usr/bin/env python3
"""Regressao 2027-01-02: acao da Guardia executava e respondia
'Acao de administracao nao reconhecida'; AudioCast 404 na raiz
virava bug falso; erro da cache nao estava na fila de correcoes."""
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

os.environ["PAINEL_STATE_DIR"] = tempfile.mkdtemp()
os.environ["APROVACOES_DB"] = os.path.join(
    os.environ["PAINEL_STATE_DIR"], "aprovacoes.db")
os.environ["MANUTENCAO_DB"] = os.path.join(
    os.environ["PAINEL_STATE_DIR"], "manutencao.db")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import aprovacoes  # noqa: E402
import discord_painel as d  # noqa: E402
import manutencao_ia  # noqa: E402


def interacao_paulo():
    return {"type": 5, "guild_id": d.GUILD_ID,
            "member": {"user": {"id": d.OWNER_ID, "username": "Paulo"},
                       "roles": [], "permissions": "8"},
            "data": {}}


class T(unittest.TestCase):
    def test_guardia_atualizar_nao_cai_em_nao_reconhecida(self):
        with mock.patch.object(manutencao_ia, "enfileirar_atualizacao",
                               return_value="ATT-TESTE"), \
                mock.patch.object(d, "_log_admin"), \
                mock.patch.object(d, "auditar"):
            r = d._executar_admin(
                "guardia-atualizar", {"descricao": "teste"},
                interacao_paulo())
        self.assertIn("ATT-TESTE", r["data"]["content"])
        self.assertNotIn("não reconhecida", r["data"]["content"])

    def test_guardia_cancelar_e_resolver_bug(self):
        with mock.patch.object(manutencao_ia, "cancelar_atualizacao",
                               return_value=True), \
                mock.patch.object(manutencao_ia, "resolver_bug",
                                  return_value=True), \
                mock.patch.object(d, "_log_admin"), \
                mock.patch.object(d, "auditar"):
            r = d._executar_admin("guardia-cancelar",
                                  {"codigo": "ATT-X"},
                                  interacao_paulo())
            self.assertIn("cancelada", r["data"]["content"])
            r = d._executar_admin("guardia-resolver-bug",
                                  {"codigo": "BUG-X"},
                                  interacao_paulo())
            self.assertIn("resolvido", r["data"]["content"])

    def test_audiocast_404_e_resposta_nao_bug(self):
        erro = urllib.error.HTTPError(
            "http://x/", 404, "Not Found", {}, None)
        with mock.patch.object(manutencao_ia.urllib.request,
                               "urlopen", side_effect=erro):
            status, _tipo, _corpo = manutencao_ia._http_ok(
                "http://x/", timeout=1)
        self.assertEqual(status, 404)

    def test_cache_registrada_uma_vez_e_aprovavel_so_paulo(self):
        cor, nova = manutencao_ia.garantir_correcao_cache_cidade()
        self.assertTrue(nova)
        self.assertEqual(cor["status"],
                         "aguardando_aprovacao_fundador")
        cor2, nova2 = manutencao_ia.garantir_correcao_cache_cidade()
        self.assertFalse(nova2)
        self.assertEqual(cor["codigo"], cor2["codigo"])
        pendentes = manutencao_ia.correcoes_aguardando_aprovacao()
        self.assertIn(cor["codigo"], [c["codigo"] for c in pendentes])

        chamadas = []

        def rest(metodo, caminho, corpo=None):
            chamadas.append((metodo, caminho, corpo))
            return [] if metodo == "GET" else {"id": "999"}

        assunto, novo = aprovacoes.garantir_correcao_cache_cidade(
            rest=rest)
        self.assertTrue(novo)
        self.assertEqual(assunto["efeito_ref"], cor["codigo"])
        post = next(c for c in chamadas if c[0] == "POST")
        botoes = [b["custom_id"]
                  for linha in post[2]["components"]
                  for b in linha["components"]]
        self.assertTrue(any(b.startswith("bbr_aprovacao_aprovar:")
                            for b in botoes))
        self.assertTrue(any(b.startswith("bbr_aprovacao_reprovar:")
                            for b in botoes))
        # nao duplica
        assunto2, novo2 = aprovacoes.garantir_correcao_cache_cidade(
            rest=rest)
        self.assertFalse(novo2)
        self.assertEqual(assunto["codigo"], assunto2["codigo"])
        # outro usuario nao decide
        r = aprovacoes.tratar_interacao(
            {"type": 3,
             "data": {"custom_id":
                      f"bbr_aprovacao_aprovar:{assunto['codigo']}"},
             "member": {"roles": [],
                        "user": {"id": "222", "username": "Outro"}}},
            rest=rest)
        self.assertIn("Só quem tem o cargo", r["data"]["content"])
        # Paulo aprova: COR sai de aguardando para build de teste
        r = aprovacoes.tratar_interacao(
            {"type": 3,
             "data": {"custom_id":
                      f"bbr_aprovacao_aprovar:{assunto['codigo']}"},
             "member": {"roles": [],
                        "user": {"id": aprovacoes.OWNER_ID,
                                 "username": "Paulo"}}},
            rest=rest)
        self.assertIn("Aprovado", r["data"]["content"])
        self.assertEqual(
            manutencao_ia.buscar_correcao(cor["codigo"])["status"],
            "aprovada_aguardando_build")


if __name__ == "__main__":
    unittest.main()
